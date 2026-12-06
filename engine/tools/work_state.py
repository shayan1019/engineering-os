#!/usr/bin/env python3
"""Persistent work state and session continuity.

A conversation is not a durable record. This tool keeps, per project:

  state.json     the current task, status, active decision, files, tests,
                 open errors, owner, next safe action, map version, git state
  events.jsonl   an append-only hash-chained log; every event carries the state
                 snapshot it produced, so a corrupt state file can be recovered

Concurrent sessions are explicit: a different session may not update or close a
task owned by another session without `--takeover` and a reason.

A multi-step request additionally has a durable objective:

  objective.json the request, its items, what is done, and the next action

One approved file write is a step of it, never its completion. The objective is
progress, not an ownership lease: it blocks no other session's write, and any
later session may continue it. Only `objective done` (every item done) or
`objective abandon --reason` ends it.

Commands:
  objective open|show|checkpoint|done|abandon|block|unblock|reopen|claim --project <id> --session <id>
            [--done N]... [--next <text>] [--add <item>]... [--reason <text>]
            block --reason <text>   a real blocker (person's approval, security boundary, quota, external
                                    dependency); the Stop gate then lets the turn end. unblock clears it.
  start   --project <id> --task <text> --session <id> [--owner <name>] [--new]
  update  --project <id> --session <id> [--status ...] [--decision ...] ...
  close   --project <id> --session <id>
  resume  --project <id> [--json]
  status  --project <id> [--json]
  recover --project <id> [--apply]
  selftest
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _eos_paths as ep  # noqa: E402

SCHEMA = 1
KIND = "work_state"
STATUSES = ("planned", "in_progress", "blocked", "verified", "closed")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def digest(value) -> str:
    return hashlib.sha256(canonical(value)).hexdigest().upper()


def root(workspace: str, project: str) -> str:
    if not project or any(part in ("..", "/", "\\") for part in [project]):
        raise SystemExit(f"BLOCKED: invalid project id: {project!r}")
    return os.path.join(workspace, ".agents", "evidence", "work", project)


def state_path(workspace: str, project: str) -> str:
    return os.path.join(root(workspace, project), "state.json")


def events_path(workspace: str, project: str) -> str:
    return os.path.join(root(workspace, project), "events.jsonl")


def lock_path(workspace: str, project: str) -> str:
    return os.path.join(root(workspace, project), ".lock")


def acquire_lock(workspace: str, project: str, session: str, owner: str,
                 timeout: float | None = None):
    """An exclusive writer lease backed by an OS file lock.

    The lock is exclusive across processes even when two calls carry the same
    session id: a session is not a process, and a host can run concurrent tool
    calls inside one session. The OS releases it when the holder exits, so
    there is no TTL to steal and no lock file to delete.
    """
    path = lock_path(workspace, project)
    if timeout is None:
        timeout = float(os.environ.get("EOS_LOCK_TIMEOUT", "15"))
    try:
        handle = ep.acquire_file_lock(path, timeout)
    except TimeoutError:
        raise SystemExit(
            f"BLOCKED: work state is locked by another process (waited {timeout:.0f}s)")
    token = uuid.uuid4().hex
    os.lseek(handle, 0, os.SEEK_SET)
    os.ftruncate(handle, 0)
    os.write(handle, json.dumps({
        "pid": os.getpid(), "session": session, "owner": owner,
        "token": token, "ts": time.time()}).encode("utf-8"))
    os.fsync(handle)
    return handle, path, token


def release_lock(handle, path: str, token: str) -> None:
    """Release only when this handle still owns the metadata it wrote. The lock
    file is kept: deleting it would race a process that already opened it."""
    try:
        os.lseek(handle, 0, os.SEEK_SET)
        data = json.loads(os.read(handle, 8192).decode("utf-8") or "{}")
    except (OSError, ValueError):
        data = {}
    if data.get("token") == token:
        ep.unlock_handle(handle)
    try:
        os.close(handle)
    except OSError:
        pass


def read_json(path: str):
    with ep.open_text(path, "utf-8-sig") as handle:
        return json.load(handle)


def write_json(path: str, value) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = ep.temp_name(path)
    with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, indent=2, ensure_ascii=True)
        handle.write("\n")
    ep.replace(tmp, path)


def state_hash(value: dict) -> str:
    return digest({k: v for k, v in value.items() if k != "state_sha256"})


def load_state(workspace: str, project: str) -> dict | None:
    path = state_path(workspace, project)
    if not os.path.isfile(path):
        return None
    value = read_json(path)
    if value.get("kind") != KIND:
        raise SystemExit("BLOCKED: work state has the wrong kind")
    if state_hash(value) != value.get("state_sha256"):
        raise SystemExit("BLOCKED: work state hash mismatch")
    return value


def last_event(workspace: str, project: str) -> dict:
    path = events_path(workspace, project)
    if not os.path.isfile(path):
        return {}
    last = {}
    with open(path, encoding="utf-8", errors="replace") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                last = json.loads(line)
            except json.JSONDecodeError:
                continue
    return last


def append_event(workspace: str, project: str, action: str, state: dict, extra: dict) -> None:
    previous = last_event(workspace, project)
    event = {
        "ts": utc_now(), "action": action, "project": project,
        "session": state.get("session_id"), "state": state,
        "prev_sha256": previous.get("event_sha256", ""),
        **extra,
    }
    event["event_sha256"] = digest(event)
    path = events_path(workspace, project)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(event, ensure_ascii=True) + "\n")


def save_state(workspace: str, project: str, state: dict, action: str, extra: dict | None = None) -> None:
    state["updated_at"] = utc_now()
    state["state_sha256"] = state_hash(state)
    write_json(state_path(workspace, project), state)
    append_event(workspace, project, action, state, extra or {})


def new_state(project: str, task: str, session: str, owner: str) -> dict:
    return {
        "schema": SCHEMA, "kind": KIND, "project": project, "task": task,
        "status": "planned", "session_id": session, "owner": owner or session,
        "created_at": utc_now(), "updated_at": utc_now(),
        "decision": "", "challenge": "", "files": [], "tests": [],
        "open_errors": [], "next_action": "preflight, then prepare the EDR",
        "map_sha256": "", "git": {}, "state_sha256": "",
    }


def same_session(state: dict, session: str) -> bool:
    return str(state.get("session_id") or "") == str(session or "")


def stale_hours() -> float:
    try:
        return max(0.1, float(os.environ.get("EOS_LEDGER_STALE_HOURS", "4")))
    except ValueError:
        return 4.0


def is_stale(state: dict, now: float | None = None) -> bool:
    """An owner that has not touched the record for hours has left the work.

    A session is not a lease (the lock is released when the tool exits), so an
    abandoned record would otherwise stay owned by a dead session forever."""
    try:
        written = datetime.strptime(str(state.get("updated_at") or ""), "%Y-%m-%dT%H:%M:%SZ")             .replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return False
    return ((now if now is not None else time.time()) - written) >= stale_hours() * 3600


def adopt_stale(state: dict, session: str) -> None:
    """Hand a stale record to the calling session, keeping an auditable trail."""
    trail = list(state.get("adopted_from") or [])[-20:]
    trail.append({"session": state.get("session_id"), "owner": state.get("owner"),
                  "last_update": state.get("updated_at"), "adopted_at": utc_now(), "by": session})
    state["adopted_from"] = trail
    state["session_id"] = session
    state["owner"] = session


def guard_owner(state: dict, session: str, takeover: bool, reason: str) -> bool:
    if same_session(state, session) or state.get("status") == "closed":
        return True
    if not takeover and is_stale(state):
        adopt_stale(state, session)
        return True
    if takeover:
        if not (reason or "").strip():
            raise SystemExit("BLOCKED: takeover requires a reason")
        return True
    return False


# ------------------------------------------------------------- durable objective
ITEM_RE = re.compile(r"^\s{0,6}\d{1,2}[.)]\s+(\S.*)$", re.M)
# A stage heading (P1, Phase 2, Faz 3) starts a unit of work the same way a number does.
STAGE_RE = re.compile(r"^\s{0,6}#{0,4}[ \t]*((?:P|Phase|Stage|Faz|A[sş]ama)[ ]?\d{1,2}(?!\d)[ \t]*[-:.)—]?[ \t]*\S.*)$",
                      re.M | re.I)
MAX_ITEMS = 40
MAX_ITEM_CHARS = 240


def objective_path(workspace: str, project: str) -> str:
    return os.path.join(root(workspace, project), "objective.json")


def task_items(task: str) -> list:
    """The numbered lines of a request, verbatim and bounded. Bullets are not
    items: in practice they are pasted status, not work."""
    found = [(m.start(), m.group(1)) for m in ITEM_RE.finditer(task or "")]
    found += [(m.start(), m.group(1)) for m in STAGE_RE.finditer(task or "")]
    return [item.strip()[:MAX_ITEM_CHARS] for _, item in sorted(found)][:MAX_ITEMS]


def is_multi_step(task: str) -> bool:
    return len(task_items(task)) >= 2


def load_objective(workspace: str, project: str) -> dict | None:
    path = objective_path(workspace, project)
    if not os.path.isfile(path):
        return None
    try:
        value = read_json(path)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"BLOCKED: objective is unreadable: {exc}")
    if value.get("kind") != "objective" or state_hash(value) != value.get("state_sha256"):
        raise SystemExit("BLOCKED: objective hash mismatch")
    return value


def open_objective(workspace: str, project: str) -> dict | None:
    value = load_objective(workspace, project)
    return value if value and value.get("status") == "open" else None


def pending_items(value: dict) -> list:
    return [(n, item["text"]) for n, item in enumerate(value.get("items") or [], 1)
            if not item.get("done")]


LOG_TAIL_BYTES = 262144


def recent_closed(workspace: str, project: str, limit: int = 3) -> list:
    """The latest finished or abandoned objectives, newest first: the project's memory of what is
    already delivered, so a later request neither repeats it nor forgets it. Bounded tail read."""
    path = os.path.join(root(workspace, project), "objective.log.jsonl")
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - LOG_TAIL_BYTES))
            rows = handle.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    found, seen = [], set()
    for row in reversed(rows):
        try:
            entry = json.loads(row)
        except ValueError:
            continue
        if not isinstance(entry, dict) or not isinstance(entry.get("objective"), dict):
            continue
        value = entry["objective"]
        if entry.get("action") not in ("done", "abandon") or value.get("status") not in ("done", "abandoned"):
            continue
        key = (value.get("created_at"), value.get("task"))
        if key in seen:
            continue
        seen.add(key)
        found.append({"task": str(value.get("task", ""))[:200], "status": value["status"],
                      "at": str(entry.get("ts", "")), "evidence": str(value.get("evidence") or value.get("reason") or "")[:160]})
        if len(found) >= limit:
            break
    return found


def derived_next(value: dict) -> str:
    """Never empty while work is open: a resume must always have a next step."""
    if value.get("next_action"):
        return value["next_action"]
    pending = pending_items(value)
    if pending:
        return f"item {pending[0][0]}: {pending[0][1]}"
    return "verify the result against the request, then: objective done"


def save_objective(workspace: str, project: str, value: dict, action: str) -> None:
    value["updated_at"] = utc_now()
    value["state_sha256"] = state_hash(value)
    write_json(objective_path(workspace, project), value)
    path = os.path.join(root(workspace, project), "objective.log.jsonl")
    with open(path, "a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps({"ts": utc_now(), "action": action, "objective": value},
                                ensure_ascii=True) + "\n")


def note_objective(workspace: str, project: str, task: str, session: str,
                   files: list | None = None, decision: str = "",
                   explicit: bool = False, authority: bool = False) -> dict | None:
    """Create or advance the objective. Caller holds the work-state lock.

    A multi-step request opens one. A short follow-up ("continue") keeps the open
    one. A different multi-step request becomes current; unfinished items of the
    previous one are kept, because being interrupted is not being done.
    """
    current = open_objective(workspace, project)
    task = (task or "").strip()
    if (explicit or is_multi_step(task)) and (not current or current.get("task") != task):
        if (current and not authority and authorised(current) and not is_stale(current)
                and session and current.get("session_id") != session):
            # Text an agent wrote (a subagent's brief, a tool's `open`) must not replace the user's live request
            # that another session owns: the user's items and their authority stay.
            return current
        closed = load_objective(workspace, project)
        if not current and closed and closed.get("task") == task:
            # A late write of a request that was already finished or abandoned.
            return None
        carried = list((current or {}).get("carried") or [])
        if current:
            carried += [text for _, text in pending_items(current)]
        new_items = task_items(task) if is_multi_step(task) else [task[:MAX_ITEM_CHARS]]
        carried = [text for text in dict.fromkeys(carried) if text not in new_items][-MAX_ITEMS:]
        current = {
            "schema": SCHEMA, "kind": "objective", "project": project, "status": "open",
            "task": task, "session_id": session, "created_at": utc_now(),
            "items": [{"text": text, "done": False} for text in new_items],
            "carried": carried, "files": [], "decisions": [], "next_action": "",
        }
        if authority:
            # The user's own request is the authority for this scope. It lives in the ledger, so it survives a new
            # session, a compaction and a resume; an agent-made objective never carries it.
            current["authority"] = grant_authority(project, task)
        previous = recent_closed(workspace, project, 1)
        if previous:
            # A later request links to what it follows instead of starting from nothing.
            current["follows"] = previous[0]
    if not current:
        return None
    if authority and not current.get("authority") and current.get("task") == task:
        current["authority"] = grant_authority(project, task)  # the user's own message repeats this request
    current["session_id"] = session or current.get("session_id", "")
    current["files"] = sorted(set(current.get("files") or []) | set(files or []))
    if decision:
        current["decisions"] = (current.get("decisions") or [])[-200:] + [decision]
    save_objective(workspace, project, current, "step" if files else "open")
    return current


def _authority_mac(project: str, task: str, at: str) -> str:
    """Signed with the product's gate key, which sits in the EOS home that the shell guard keeps agents out of: an
    agent that rewrites objective.json cannot forge a grant, because it cannot sign one."""
    import hmac  # noqa: PLC0415
    import quality_gate  # noqa: PLC0415
    data = "|".join([project, hashlib.sha256((task or "").encode("utf-8")).hexdigest(), at]).encode("utf-8")
    return hmac.new(quality_gate.gate_key(), data, hashlib.sha256).hexdigest()


def grant_authority(project: str, task: str) -> dict:
    at = utc_now()
    try:
        return {"by": "user_prompt", "at": at, "mac": _authority_mac(project, task, at)}
    except Exception:  # noqa: BLE001 - no key means no grant, never an unsigned one
        return {}


def authorised(value: dict | None) -> bool:
    """The open objective was created from the user's own message."""
    value = value or {}
    authority = value.get("authority")
    if not (value.get("status") == "open" and isinstance(authority, dict) and authority.get("by") == "user_prompt"):
        return False
    try:
        import hmac  # noqa: PLC0415
        return hmac.compare_digest(str(authority.get("mac") or ""),
                                   _authority_mac(str(value.get("project") or ""), str(value.get("task") or ""),
                                                  str(authority.get("at") or "")))
    except Exception:  # noqa: BLE001
        return False


AUTHORITY_LINE = ("  authorised by the user for this objective: edits, implementation, tests, debugging and DEMO checks inside its "
                  "scope proceed without asking again, in any session; ask only for out-of-scope, irreversible or new "
                  "financial obligations. A risk class or the REAL/DEMO split is not a blocker.")


PROMPT_AUTHORITY_HOURS = 6.0


def prompt_authority_path(workspace: str, project: str) -> str:
    return os.path.join(os.path.dirname(objective_path(workspace, project)), "authority.json")


def record_prompt_authority(workspace: str, project: str, task: str, session: str) -> bool:
    """A short engineering instruction from the user ("fix the TTL bug") opens no objective, so nothing holds the
    turn, but it is still the user's own request. The grant is signed like an objective's and lasts hours, not
    sessions: the next short instruction renews it."""
    try:
        at = utc_now()
        record = {"by": "user_prompt", "at": at, "session": session, "task_sha256": hashlib.sha256(
            (task or "").encode("utf-8")).hexdigest(), "mac": _authority_mac(project, task, at)}
        path = prompt_authority_path(workspace, project)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(record, handle)
        os.replace(tmp, path)
        return True
    except Exception:  # noqa: BLE001 - no key or no disk means no grant
        return False


def revoke_prompt_authority(workspace: str, project: str) -> None:
    try:
        os.remove(prompt_authority_path(workspace, project))
    except OSError:
        pass


def prompt_authority_valid(workspace: str, project: str) -> bool:
    try:
        import hmac  # noqa: PLC0415
        with open(prompt_authority_path(workspace, project), encoding="utf-8") as handle:
            record = json.load(handle)
        # the MAC covers the task text, which is stored only as a hash: recompute it from the recorded hash
        at = str(record.get("at") or "")
        import quality_gate  # noqa: PLC0415
        data = "|".join([project, str(record.get("task_sha256") or ""), at]).encode("utf-8")
        good = hmac.new(quality_gate.gate_key(), data, hashlib.sha256).hexdigest()
        if not (record.get("by") == "user_prompt" and hmac.compare_digest(str(record.get("mac") or ""), good)):
            return False
        started = datetime.fromisoformat(at.replace("Z", "+00:00"))
        return (datetime.now(timezone.utc) - started).total_seconds() < PROMPT_AUTHORITY_HOURS * 3600
    except Exception:  # noqa: BLE001
        return False


def objective_lines(value: dict, limit: int = 12) -> list:
    items = value.get("items") or []
    pending = pending_items(value)
    lines = [f"OPEN OBJECTIVE: {len(items) - len(pending)}/{len(items)} items done; "
             f"next: {derived_next(value)}"]
    if value.get("blocked"):
        lines.append(f"  BLOCKED: {value['blocked'].get('reason', '')}")
    if authorised(value):
        lines.append(AUTHORITY_LINE)
    lines += [f"  [ ] {n}. {text}" for n, text in pending[:limit]]
    if len(pending) > limit:
        lines.append(f"  ... {len(pending) - limit} more")
    if value.get("carried"):
        lines.append(f"  carried from an interrupted request: {len(value['carried'])} item(s)")
    return lines


CLASSIFICATION_REASON = re.compile(
    r"(risk (?:class|level|tier)|high.risk|critical|classif|sınıflandır|siniflandir|real account|gerçek hesap|gercek hesap|"
    r"\breal\b|\bdemo\b|trading|finans|production|approval|onay|permission|izin|policy|politika)", re.I)
CONCRETE_EVIDENCE = re.compile(
    r"(denied|refused|forbidden|unauthori[sz]ed|not found|no such|timed? ?out|quota|rate.?limit|exit code [1-9]|"
    r"\b(?:401|403|404|429|500)\b|traceback|error|failed|cannot|can't|unavailable|missing|does not exist|"
    r"reddedildi|bulunamad|zaman aşımı|kota|hata|eksik|yok)", re.I)


def block_problem(reason: str, evidence: str) -> str:
    """A blocker is a concrete obstacle with output that shows it. A risk class, the project's domain, the
    REAL/DEMO split or a wish for approval is not one: the user's authority already covers the objective."""
    reason, evidence = (reason or "").strip(), (evidence or "").strip()
    if len(evidence.split()) < 3:
        return ("block requires --evidence: the command, error or limit that actually stops the work. A risk class, "
                "the REAL/DEMO split or a request for approval is not a blocker; do the authorised work and keep "
                "the other items going")
    if CLASSIFICATION_REASON.search(reason) and not CONCRETE_EVIDENCE.search(evidence):
        return ("the reason names a classification or an approval, and the evidence shows no concrete failure. The "
                "user's request authorises this objective; continue with the applicable items")
    return ""


def cmd_objective(args) -> int:
    workspace = ep.resolve_workspace(args.workspace)
    if args.action == "show":
        try:
            value = load_objective(workspace, args.project)
        except SystemExit as exc:
            print(exc)
            return 1
        if args.json:
            print(json.dumps(value or {}, ensure_ascii=True))
        elif not value:
            print("NONE: no objective")
        else:
            print(f"{value['status']}: {value['task'][:200]}")
            print("\n".join(objective_lines(value, 40)))
        return 0
    if args.action == "merge":
        return _merge(args, workspace)
    handle, path, token = acquire_lock(workspace, args.project, args.session, args.session)
    try:
        return _objective(args, workspace)
    finally:
        release_lock(handle, path, token)


def _merge(args, workspace: str) -> int:
    """Fold a second open objective of the same workspace into this project's one. Nothing is erased: the source's
    unfinished items become `carried`, its task, owner session and signed authority stay in `merged_from`, and its own
    ledger is closed as abandoned with a pointer back (its append-only log is untouched)."""
    source_project = (getattr(args, "from_project", "") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", source_project) or source_project.lower() == str(args.project).lower():
        print("BLOCKED: merge needs --from-project (a different, plain project id)")
        return 1
    if not (args.reason or "").strip():
        print("BLOCKED: merge requires --reason (why both ledgers describe the same work)")
        return 1
    first, second = sorted((args.project, source_project))
    handles = []
    try:
        for name in (first, second):
            handles.append(acquire_lock(workspace, name, args.session, args.session))
        target = open_objective(workspace, args.project)
        source = open_objective(workspace, source_project)
        if not target or not source:
            print("BLOCKED: both projects need an open objective")
            return 1
        for held in (target, source):
            if owner_mismatch(held, args.session):
                print("BLOCKED: another live session owns an objective being merged; it takes that work over with "
                      "`objective claim --reason` first, or waits until the owner is stale")
                return 1
        pending = [text for _, text in pending_items(source)]
        carried = list(target.get("carried") or [])
        known = {item["text"] for item in target["items"]}
        carried = [text for text in dict.fromkeys(carried + pending) if text not in known][-MAX_ITEMS:]
        target["carried"] = carried
        merged = list(target.get("merged_from") or [])[-50:]
        merged = [row for row in merged if not (row.get("project") == source_project
                                                 and row.get("created_at") == source.get("created_at"))]
        merged.append({"project": source_project, "task": str(source.get("task", ""))[:600],
                       "task_sha256": hashlib.sha256(str(source.get("task", "")).encode("utf-8")).hexdigest(),
                       "session_id": source.get("session_id"), "created_at": source.get("created_at"),
                       "authority": source.get("authority"), "items": [dict(item) for item in source["items"]],
                       "at": utc_now(), "by": args.session, "reason": args.reason.strip()[:300]})
        target["merged_from"] = merged
        save_objective(workspace, args.project, target, "merge")
        source["status"] = "abandoned"
        source["reason"] = f"merged into {args.project}: {args.reason.strip()[:200]}"
        source.pop("authority", None)
        save_objective(workspace, source_project, source, "abandon")
        print(f"MERGE: {len(pending)} unfinished item(s) of {source_project} carried into {args.project}; "
              "the source ledger is closed with a pointer, its history is kept")
        return 0
    except SystemExit as exc:
        print(exc)
        return 1
    finally:
        for handle, path, token in reversed(handles):
            release_lock(handle, path, token)


STOP_TOKENS = frozenset((
    "that", "this", "with", "from", "have", "been", "were", "will", "then", "than", "into", "also", "only", "when",
    "which", "while", "after", "before", "tests", "test", "passed", "pass", "done", "ran", "run", "ok", "evidence",
    "verified", "completed", "complete", "result", "output", "item", "task", "work", "bir", "ve", "ile", "icin",
    "için", "olan", "gibi", "daha", "the", "and", "for", "are", "not", "but", "you", "can", "all", "any", "its",
    "our", "was", "has", "had", "use", "now", "new", "see", "one", "two", "yes", "via", "per", "how", "why"))
PRODUCT_SELF = re.compile(r"(?:PRODUCT[ _]READY|eos[ _-]?doctor|selftest|\.eos[\\/]versions|installed? .{0,30}eos|"
                          r"engine manifest|eos[ _-]?install|doctor: ok)", re.I)
PRODUCT_TOPIC = re.compile(r"\b(?:eos|engineering os|nexus|installer|work_state|completion gate)\b", re.I)


def scope_tokens(text: str) -> set:
    """Specific words, identifiers and numbers (any script): what ties evidence to a piece of work."""
    found = set()
    text = str(text or "").replace("İ", "i")  # İ lowercases to i plus a combining dot, which would never match
    for token in re.findall(r"\w[\w.\-]{2,}", text, re.UNICODE):
        token = token.casefold().strip(".-_")
        if len(token) >= 3 and token not in STOP_TOKENS:
            found.add(token)
            found.update(part for part in re.split(r"[._\-]", token) if len(part) >= 4 and part not in STOP_TOKENS)
    return found


UNFINISHED_EVIDENCE = re.compile(
    r"(pending|incomplete|not (?:yet )?(?:implemented|done|finished|complete|completed|started)|unfinished|"
    r"to ?do|in progress|(?:just |only )?started|requires? (?:more|further)|still (?:needs|missing|open)|"
    r"bekliyor|bekleniyor|eksik|tamamlanmad|yap[ıi]lmad|hen[üu]z|devam ediyor|ba[şs]lat[ıi]ld[ıi])", re.I)
FINISHED_NEGATION = re.compile(
    r"((?<![a-z0-9])(?:no|zero|0|none|not any|hi[çc]|yok)[ -]+(?:pending|incomplete|todo|unfinished|eksik|bekleyen)|"
    r"(?:pending|incomplete|todo|unfinished|eksik|bekleyen)[ =:]+(?:0|none|no|yok)(?![a-z0-9]))", re.I)


def evidence_covers(subject: str, evidence: str, context: str = "") -> str:
    """"" when the evidence plausibly proves the subject; otherwise the reason it does not.

    It has to share specific words with what it claims to prove and say something the item text does not already
    say; evidence about the EOS product itself never proves work that is not about EOS."""
    evidence = str(evidence or "").strip()
    if not evidence:
        return "no evidence given"
    if UNFINISHED_EVIDENCE.search(evidence) and not FINISHED_NEGATION.search(evidence):
        return ("the evidence itself says the work is pending, incomplete or only started; evidence proves "
                "finished work. Finish it, or if one obstacle stops this item record it with `objective block "
                "--done N --reason <text> --evidence <output>` and continue the other items")
    if PRODUCT_SELF.search(evidence) and not PRODUCT_TOPIC.search(f"{subject} {context}"):
        return "evidence about the EOS product itself does not prove work that is not about EOS"
    wanted = scope_tokens(subject)  # an item of filler words only has nothing specific to match against
    if not wanted:
        return "" if len(evidence) >= 20 else "evidence is too short to prove anything"
    seen = scope_tokens(evidence)
    if len(wanted & seen) < (2 if len(wanted) >= 8 else 1):
        return "evidence shares no specific term with the item it claims to prove"
    if not (seen - scope_tokens(subject)):
        return "evidence only repeats the item's own words; show the output that proves it"
    return ""


def owner_mismatch(value: dict, session: str) -> bool:
    owner = str(value.get("session_id") or "")
    return bool(owner) and str(session or "") != owner and not is_stale(value)


def scope_error(value: dict, args, numbers, closing: bool) -> str:
    """Why this tick, close or state change is outside the objective's scope, or ""."""
    guarded = bool(numbers) or closing or args.action in ("abandon", "block", "unblock")
    if guarded and owner_mismatch(value, args.session):
        return ("session mismatch: this objective belongs to another live session; only its owner ticks, closes, "
                "blocks or abandons it (a resumed session takes it over with `objective claim --reason`)")
    items = value.get("items") or []
    evidence = str(getattr(args, "evidence", "") or "")
    for number in numbers:
        reason = evidence_covers(items[number - 1].get("text", ""), evidence, value.get("task", ""))
        if reason:
            return f"item {number}: {reason}"
    if closing:
        reason = evidence_covers(value.get("task", ""), evidence, "")
        if reason and not (reason.startswith("evidence only repeats") and any(i.get("evidence") for i in items)):
            return f"objective: {reason}"
    return ""


def _claim(args, workspace: str) -> int:
    """A resumed or replacement session takes over a live objective, with a reason; the previous owner is kept."""
    value = open_objective(workspace, args.project)
    if not value:
        print("BLOCKED: no open objective")
        return 1
    if not (args.reason or "").strip():
        print("BLOCKED: claim requires --reason (why the previous session no longer owns the work)")
        return 1
    history = list(value.get("reopened") or [])[-100:]
    history.append({"item": 0, "at": utc_now(), "by": args.session, "reason": "claim: " + args.reason.strip()[:280],
                    "was": {"owner": value.get("session_id")}})
    value["reopened"] = history
    value["session_id"] = args.session
    save_objective(workspace, args.project, value, "claim")
    print("CLAIM: this session now owns the objective; the previous owner is recorded")
    return 0


def _reopen(args, workspace: str) -> int:
    """Undo a wrong tick or a wrong closure without erasing it: the item returns to open, and who ticked it, when,
    and on what evidence stays in `reopened` (and in the append-only log) with the reason for the correction."""
    value = load_objective(workspace, args.project)
    if not value:
        print("BLOCKED: no objective to reopen")
        return 1
    if not (args.reason or "").strip():
        print("BLOCKED: reopen requires --reason (what was wrong with the closure)")
        return 1
    items = value["items"]
    numbers = args.done or []
    for number in numbers:
        if not 1 <= number <= len(items):
            print(f"BLOCKED: there is no item {number}")
            return 1
    history = list(value.get("reopened") or [])[-100:]
    for number in numbers:
        item = items[number - 1]
        if item.get("done"):
            history.append({"item": number, "at": utc_now(), "by": args.session, "reason": args.reason.strip()[:300],
                            "was": {key: item.get(key) for key in ("done_at", "done_by", "evidence", "scope")}})
        for key in ("done", "done_at", "done_by", "evidence", "scope"):
            item.pop(key, None)
        item["done"] = False
    if not numbers:
        history.append({"item": 0, "at": utc_now(), "by": args.session, "reason": args.reason.strip()[:300],
                        "was": {"status": value.get("status"), "evidence": value.get("evidence"),
                                "owner": value.get("session_id")}})
    value["reopened"] = history
    if value.get("status") != "open":
        value.pop("authority", None)  # a spent or revoked grant returns only through the user's own prompt
    value["status"] = "open"
    value.pop("evidence", None)
    value.pop("blocked", None)
    save_objective(workspace, args.project, value, "reopen")
    print(f"REOPEN: {len(items) - len(pending_items(value))}/{len(items)} items done; the earlier record is kept")
    return 0


def _objective(args, workspace: str) -> int:
    try:
        value = open_objective(workspace, args.project)
        if args.action == "open":
            if not (args.task or "").strip():
                print("BLOCKED: --task is required")
                return 2
            value = note_objective(workspace, args.project, args.task, args.session, explicit=True)
            print("OPEN" if value else "SKIPPED: this request was already finished or abandoned")
            return 0
        if args.action == "step":
            # The guard's record of a completed write outside the ATOMIC path.
            value = note_objective(workspace, args.project, args.task, args.session,
                                   [os.path.normpath(item) for item in args.file], args.decision)
            print(json.dumps({"ok": True, "status": "open" if value else "none"}))
            return 0
    except SystemExit as exc:
        print(exc)
        return 1
    if args.action == "reopen":
        return _reopen(args, workspace)
    if args.action == "claim":
        return _claim(args, workspace)
    if not value:
        print("BLOCKED: no open objective")
        return 1
    items = value["items"]
    for number in args.done or []:
        if not 1 <= number <= len(items):
            print(f"BLOCKED: there is no item {number}")
            return 1
    if args.action in ("checkpoint", "done", "abandon", "block", "unblock"):
        problem = scope_error(value, args, args.done or [], args.action == "done")
        if problem:
            print(f"BLOCKED: {problem}. Evidence must belong to this project, this session and the item it ticks; "
                  "tick an item only with the output that proves that item.")
            return 1
    for number in args.done or []:
        items[number - 1].update(done=True, done_at=utc_now(), done_by=args.session,
                                 evidence=str(getattr(args, "evidence", "") or "").strip()[:300],
                                 scope={"project": args.project, "session": args.session})
    for text in args.add or []:
        items.append({"text": text.strip()[:MAX_ITEM_CHARS], "done": False})
    # A next action described work that may now be done; keep it only if restated.
    if args.next or args.done:
        value["next_action"] = args.next or ""
    if getattr(args, "decision", ""):
        value["decisions"] = (value.get("decisions") or [])[-200:] + [str(args.decision).strip()[:240]]
    if not value.get("session_id") or is_stale(value):
        value["session_id"] = args.session  # a live owner is never replaced by someone else's write
    if args.action == "done":
        pending = pending_items(value)
        if pending:
            print(f"BLOCKED: {len(pending)} item(s) are not done")
            for number, text in pending[:12]:
                print(f"  [ ] {number}. {text}")
            return 1
        evidence = (getattr(args, "evidence", "") or "").strip()
        if not evidence:
            print("BLOCKED: done requires --evidence (a verified gate artifact path, a closed decision id, "
                  "or the test output that proves the result); saying done is not completion")
            return 1
        value["status"] = "done"
        value["evidence"] = evidence[:600]
        value.pop("authority", None)
    elif args.action == "abandon":
        if not (args.reason or "").strip():
            print("BLOCKED: abandon requires --reason")
            return 1
        value["status"] = "abandoned"
        value["reason"] = args.reason
        value.pop("authority", None)
    elif args.action == "block":
        if not (args.reason or "").strip():
            print("BLOCKED: block requires --reason (the real blocker: a person's approval, a security boundary, "
                  "a quota or an external dependency); other independent items stay open for work")
            return 1
        problem = block_problem(args.reason, args.evidence)
        if problem:
            print("BLOCKED: " + problem)
            return 1
        named = sorted(set(args.done or []))
        others = [n for n, _ in pending_items(value) if n not in named]
        if not named and len(pending_items(value)) > 1:
            print("BLOCKED: name the blocked item(s) with --done N. One obstacle stops its own item, not the "
                  "objective; the other pending items stay open and the work on them continues "
                  f"(pending: {', '.join(str(n) for n, _ in pending_items(value))})")
            return 1
        value["blocked"] = {"items": named, "unblocked_pending": others,"reason": args.reason.strip()[:300], "evidence": (args.evidence or "").strip()[:300],
                            "at": utc_now(), "by": args.session}
    elif args.action == "unblock":
        value.pop("blocked", None)
    save_objective(workspace, args.project, value, args.action)
    print(f"{args.action.upper()}: {len(items) - len(pending_items(value))}/{len(items)} items done; "
          f"next: {derived_next(value) if value['status'] == 'open' else '-'}")
    return 0


def cmd_start(args) -> int:
    workspace = ep.resolve_workspace(args.workspace)
    handle, path, token = acquire_lock(workspace, args.project, args.session,
                                       args.owner or args.session)
    try:
        return _start(args, workspace)
    finally:
        release_lock(handle, path, token)


def _start(args, workspace: str) -> int:
    existing = None
    try:
        existing = load_state(workspace, args.project)
    except SystemExit as exc:
        print(exc)
        return 1
    if existing and existing.get("status") != "closed" and not args.new:
        print(f"RESUME: {existing.get('task')} [{existing.get('status')}] "
              f"owned by {existing.get('owner')}")
        print(f"  next: {existing.get('next_action') or 'UNKNOWN'}")
        print(f"  state: {state_path(workspace, args.project)}")
        return 0
    if existing and existing.get("status") != "closed" and args.new:
        if not guard_owner(existing, args.session, args.takeover, args.reason):
            print(f"BLOCKED: active task is owned by session {existing.get('session_id')}; "
                  f"use --takeover with a reason")
            return 1
        append_event(workspace, args.project, "supersede", existing,
                     {"reason": args.reason or "new task", "by": args.session})
    state = new_state(args.project, args.task, args.session, args.owner or args.session)
    save_state(workspace, args.project, state, "start")
    print(f"START: {args.project} {state['status']} ({state['session_id']})")
    return 0


def cmd_update(args) -> int:
    workspace = ep.resolve_workspace(args.workspace)
    handle, path, token = acquire_lock(workspace, args.project, args.session,
                                       args.owner or args.session)
    try:
        return _update(args, workspace)
    finally:
        release_lock(handle, path, token)


def _update(args, workspace: str) -> int:
    try:
        state = load_state(workspace, args.project)
    except SystemExit as exc:
        print(exc)
        return 1
    if not state:
        print("BLOCKED: no work state; run start first")
        return 1
    if not guard_owner(state, args.session, args.takeover, args.reason):
        print(f"BLOCKED: task is owned by session {state.get('session_id')}; "
              f"use --takeover with a reason")
        return 1
    if args.takeover:
        state["session_id"] = args.session
        state["owner"] = args.owner or args.session
    if args.status:
        if args.status not in STATUSES:
            print(f"BLOCKED: status must be one of {', '.join(STATUSES)}")
            return 2
        state["status"] = args.status
    if args.decision:
        state["decision"] = args.decision
    if args.challenge:
        state["challenge"] = args.challenge
    if args.file:
        state["files"] = sorted(set(state.get("files") or []) | set(args.file))
    if args.error:
        state["open_errors"] = sorted(set(state.get("open_errors") or []) | set(args.error))
    if args.clear_error:
        state["open_errors"] = [item for item in state.get("open_errors") or []
                                if item not in set(args.clear_error)]
    if args.test:
        state["tests"] = (state.get("tests") or []) + [{"cmd": args.test, "at": utc_now()}]
    if args.next:
        state["next_action"] = args.next
    if args.map_sha:
        state["map_sha256"] = args.map_sha
    if args.git_head:
        state["git"] = {"head": args.git_head, "branch": args.git_branch or ""}
    save_state(workspace, args.project, state, "update")
    print(f"UPDATE: {args.project} {state['status']} ({state['session_id']})")
    return 0


def cmd_close(args) -> int:
    workspace = ep.resolve_workspace(args.workspace)
    handle, path, token = acquire_lock(workspace, args.project, args.session,
                                       args.owner or args.session)
    try:
        return _close(args, workspace)
    finally:
        release_lock(handle, path, token)


def _close(args, workspace: str) -> int:
    try:
        state = load_state(workspace, args.project)
    except SystemExit as exc:
        print(exc)
        return 1
    if not state:
        print("BLOCKED: no work state")
        return 1
    if not guard_owner(state, args.session, args.takeover, args.reason):
        print(f"BLOCKED: task is owned by session {state.get('session_id')}")
        return 1
    decision_id = str(state.get("decision") or "")
    if decision_id:
        try:
            import decision as edr  # noqa: PLC0415
            record = edr.load(workspace, args.project, decision_id)
        except Exception:  # noqa: BLE001 - an unreadable link cannot prove completion
            print(f"BLOCKED: linked decision {decision_id} is not readable; completion is unproven")
            return 1
        problems = edr.integrity(record)
        if problems:
            print(f"BLOCKED: linked decision {decision_id} is not trustworthy")
            for problem in problems:
                print(f"  - {problem}")
            return 1
        try:
            import review_contract as review  # noqa: PLC0415
        except ImportError:
            if record.get("risk") in ("STANDARD", "CRITICAL"):
                print("BLOCKED: review_contract.py is required for this decision but is not installed")
                return 1
            state["completion"] = "decision_only"
        else:
            if review.applies(record, workspace):
                if record.get("state") != "CLOSED":
                    print(f"BLOCKED: linked decision {decision_id} is {record.get('state')}, not CLOSED; "
                          "work-state cannot claim completion")
                    return 1
                verdict = review.validate(workspace, record)
                if not verdict["ok"]:
                    print("BLOCKED: engineering review evidence is incomplete")
                    for problem in verdict["problems"]:
                        print(f"  - {problem}")
                    return 1
                state["completion"] = "review_contract"
            else:
                state["completion"] = "decision_only"
    else:
        state["completion"] = "untracked"
        print("WARN: no linked decision; this close is a work-state cleanup, not an EOS completion claim")
    state["status"] = "closed"
    state["next_action"] = ""
    save_state(workspace, args.project, state, "close")
    print(f"CLOSED: {args.project}")
    return 0


def cmd_record_atomic(args) -> int:
    """Record a completed ATOMIC post-write as closed history.

    This is intentionally not a task start: it never creates an open ownership
    lease, so a second session can still write. The record is written under the
    same OS lock as every other work-state transition and is idempotent by
    decision + session + files.
    """
    workspace = ep.resolve_workspace(args.workspace)
    handle, path, token = acquire_lock(workspace, args.project, args.session,
                                       args.owner or "eos.atomic")
    try:
        result = _record_atomic(args, workspace)
    finally:
        release_lock(handle, path, token)
    if args.json:
        print(json.dumps(result, ensure_ascii=True))
    else:
        print(f"{str(result.get('status', 'blocked')).upper()}: {args.project} "
              f"{result.get('record_id', '')}".rstrip())
    return 0 if result.get("ok") else 1


def _record_atomic(args, workspace: str) -> dict:
    try:
        existing = load_state(workspace, args.project)
    except SystemExit as exc:
        return {"ok": False, "status": "blocked", "reason": str(exc)}

    files = [os.path.normpath(item) for item in (args.file or []) if item]
    # Deliberately exclude map_state: a retry after a refresh must still be the
    # same atomic completion, not a second history record.
    record_id = digest({"project": args.project, "session": args.session,
                        "decision": args.decision, "files": sorted(files)})
    # One file is a step. The request it belongs to stays open until its items
    # are done, so an interrupted session has something to resume.
    try:
        objective = note_objective(workspace, args.project, args.task, args.session,
                                   files, args.decision)
    except SystemExit as exc:
        return {"ok": False, "status": "blocked", "reason": str(exc)}

    history = os.path.join(root(workspace, args.project), "history", record_id + ".json")
    if os.path.isfile(history):
        return {"ok": True, "status": "duplicate", "record_id": record_id}

    atomic = {
        "record_id": record_id, "task": args.task, "session": args.session,
        "decision": args.decision, "files": files,
        "map_state": args.map_state, "at": utc_now(),
    }

    if existing and existing.get("status") != "closed":
        # An open STANDARD/CRITICAL task owns the state. Record the completed
        # ATOMIC write in the hash-chained event log, never by closing or
        # rewriting the open task or stealing its session.
        append_event(workspace, args.project, "atomic_complete", existing,
                     {"atomic": atomic, "atomic_session": args.session})
        return {"ok": True, "status": "recorded_event_only", "record_id": record_id,
                "open_task": existing.get("task"),
                "open_session": existing.get("session_id")}

    state = new_state(args.project,
                      (f"atomic write: {', '.join(files) or 'unknown'}"
                       if objective or not args.task else args.task),
                      args.session, args.owner or "eos.atomic")
    state["status"] = "closed"
    state["decision"] = args.decision
    state["files"] = files
    state["map_state"] = args.map_state
    state["map_sha256"] = args.map_sha or ""
    state["next_action"] = ""
    state["closed_at"] = utc_now()
    state["record_id"] = record_id
    state["completion"] = "atomic_post_write"
    save_state(workspace, args.project, state, "atomic_complete", {"atomic": atomic})
    os.makedirs(os.path.dirname(history), exist_ok=True)
    write_json(history, state)
    return {"ok": True, "status": "recorded", "record_id": record_id,
            "objective": "open" if objective else "",
            "state": state_path(workspace, args.project)}


def cmd_record_blocked(args) -> int:
    """Persist a DENY without touching any session's active work state.

    A blocked write is evidence, not a task transition. It is written to a
    standalone file under the project's blocked/ directory so another session's
    open state and hash-chained events remain untouched.
    """
    workspace = ep.resolve_workspace(args.workspace)
    absolute = os.path.abspath(args.path if os.path.isabs(args.path)
                               else os.path.join(workspace, args.path))
    project = args.project or ""
    inferred = bool(project)
    if not project:
        try:
            import decision as edr
            project = edr.infer_project(workspace, absolute) or ""
            inferred = bool(project)
        except (ImportError, SystemExit, OSError):
            project = ""
    if not project:
        project = "auto-work"
    rel = os.path.relpath(absolute, workspace).replace("\\", "/")
    folder = os.path.join(root(workspace, project), "blocked")
    record_id = uuid.uuid4().hex[:12]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    value = {
        "schema": SCHEMA, "kind": "blocked_write", "project": project,
        "project_inferred": inferred, "session": args.session or "", "path": rel,
        "reason": args.reason, "decision": args.decision or "",
        "map_state": args.map_state or "", "map_sha256": args.map_sha or "",
        "at": utc_now(), "record_id": record_id,
    }
    target = os.path.join(folder, f"blocked-{stamp}-{record_id}.json")
    write_json(target, value)
    result = {"ok": True, "status": "recorded", "path": target,
              "record_id": record_id, "project": project, "file": rel,
              "session": value["session"], "project_inferred": inferred}
    if args.json:
        print(json.dumps(result, ensure_ascii=True))
    else:
        print(f"{str(result.get('status', 'blocked')).upper()}: {result.get('path', '')}".rstrip())
    return 0 if result.get("ok") else 1


def cmd_resume(args) -> int:
    workspace = ep.resolve_workspace(args.workspace)
    try:
        state = load_state(workspace, args.project)
    except SystemExit as exc:
        print(exc)
        return 1
    try:
        objective = open_objective(workspace, args.project)
    except SystemExit as exc:
        print(exc)
        return 1
    if not state and not objective:
        print("MISSING: no work state")
        return 1
    if args.json:
        value = dict(state or {})
        if objective:
            value["objective"] = {**objective, "next_action": derived_next(objective)}
        print(json.dumps(value, ensure_ascii=True))
        return 0
    if objective:
        print("\n".join(objective_lines(objective)))
    if state:
        print(f"{state['status']}: {state['task']}")
        print(f"  session: {state.get('session_id')}  owner: {state.get('owner')}")
        print(f"  decision: {state.get('decision') or '-'}  "
              f"challenge: {state.get('challenge') or '-'}")
        print(f"  files: {', '.join((state.get('files') or [])[:8]) or '-'}")
        print(f"  tests: {len(state.get('tests') or [])}  "
              f"open errors: {len(state.get('open_errors') or [])}")
        print(f"  next: {state.get('next_action') or 'UNKNOWN'}")
    return 0


def cmd_status(args) -> int:
    return cmd_resume(args)


def cmd_recover(args) -> int:
    workspace = ep.resolve_workspace(args.workspace)
    path = events_path(workspace, args.project)
    if not os.path.isfile(path):
        print("MISSING: no event log")
        return 1
    previous = ""
    last_state = None
    problems = []
    with open(path, encoding="utf-8", errors="replace") as handle:
        for number, line in enumerate(handle, 1):
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                problems.append(f"line {number}: not JSON")
                break
            if event.get("prev_sha256") != previous:
                problems.append(f"line {number}: broken hash chain")
                break
            expected = digest({k: v for k, v in event.items() if k != "event_sha256"})
            if event.get("event_sha256") != expected:
                problems.append(f"line {number}: event hash mismatch")
                break
            previous = event["event_sha256"]
            if isinstance(event.get("state"), dict):
                last_state = event["state"]
    if problems:
        print("BLOCKED: event log is corrupt")
        for problem in problems[:10]:
            print(f"  - {problem}")
        return 1
    if not last_state:
        print("BLOCKED: no valid state in the event log")
        return 1
    print(f"RECOVERABLE: last valid state for {args.project} is "
          f"{last_state.get('status')} ({last_state.get('task')})")
    if args.apply:
        write_json(state_path(workspace, args.project), last_state)
        print("RECOVERED: state.json restored from the event log")
    return 0


def selftest() -> int:
    cases = []

    def case(name):
        def wrap(fn):
            cases.append((name, fn))
            return fn
        return wrap

    def workspace() -> str:
        return tempfile.mkdtemp(prefix="eos-work-")

    @case("start creates a state and a hash-chained event")
    def _():
        root = workspace()
        assert cmd_start(argparse.Namespace(project="demo", task="fix a", session="s1",
                                           owner="agent1", new=False, workspace=root)) == 0
        state = load_state(root, "demo")
        assert state["status"] == "planned"
        event = last_event(root, "demo")
        assert event["event_sha256"] == digest({k: v for k, v in event.items()
                                                if k != "event_sha256"})
        return "created"

    @case("a new session resumes an active task")
    def _():
        root = workspace()
        cmd_start(argparse.Namespace(project="demo", task="fix a", session="s1",
                                     owner="agent1", new=False, workspace=root))
        assert cmd_start(argparse.Namespace(project="demo", task="another",
                                            session="s2", owner="agent2", new=False,
                                            workspace=root)) == 0
        state = load_state(root, "demo")
        assert state["task"] == "fix a"
        assert state["session_id"] == "s1"
        return "resumed"

    @case("another session cannot update without takeover")
    def _():
        root = workspace()
        cmd_start(argparse.Namespace(project="demo", task="fix a", session="s1",
                                     owner="agent1", new=False, workspace=root))
        args = argparse.Namespace(project="demo", session="s2", status="in_progress",
                                  decision="", challenge="", file=[], error=[], clear_error=[],
                                  test="", next="", map_sha="", git_head="", git_branch="",
                                  takeover=False, reason="", owner="", workspace=root)
        assert cmd_update(args) == 1
        return "blocked"

    @case("a stale owner's record is adopted by the next session with a trail")
    def _():
        old = {"session_id": "dead", "owner": "dead", "status": "blocked",
               "updated_at": "2026-01-01T00:00:00Z"}
        assert is_stale(old)
        assert not is_stale({**old, "updated_at": utc_now()})
        assert guard_owner(old, "s9", False, "")
        assert old["session_id"] == "s9" and old["adopted_from"][0]["session"] == "dead"
        fresh = {"session_id": "s1", "owner": "s1", "status": "in_progress", "updated_at": utc_now()}
        assert not guard_owner(fresh, "s2", False, "")
        return "adopted"

    @case("takeover with a reason succeeds")
    def _():
        root = workspace()
        cmd_start(argparse.Namespace(project="demo", task="fix a", session="s1",
                                     owner="agent1", new=False, workspace=root))
        args = argparse.Namespace(project="demo", session="s2", status="in_progress",
                                  decision="edr-1", challenge="", file=["a.py"], error=[],
                                  clear_error=[], test="pytest", next="run gate",
                                  map_sha="M", git_head="H", git_branch="main",
                                  takeover=True, reason="owner gone", owner="", workspace=root)
        assert cmd_update(args) == 0
        state = load_state(root, "demo")
        assert state["session_id"] == "s2"
        assert state["decision"] == "edr-1"
        return "taken"

    @case("start --new cannot replace another session's task")
    def _():
        root = workspace()
        cmd_start(argparse.Namespace(project="demo", task="fix a", session="s1",
                                     owner="agent1", new=False, workspace=root))
        blocked = cmd_start(argparse.Namespace(project="demo", task="new", session="s2",
                                               owner="agent2", new=True, takeover=False,
                                               reason="", workspace=root))
        assert blocked == 1
        allowed = cmd_start(argparse.Namespace(project="demo", task="new", session="s2",
                                               owner="agent2", new=True, takeover=True,
                                               reason="owner gone", workspace=root))
        assert allowed == 0
        assert load_state(root, "demo")["task"] == "new"
        return "supersede guarded"

    @case("a live lease blocks a real process even with the same session")
    def _():
        import subprocess
        root = workspace()
        handle, path, token = acquire_lock(root, "demo", "s1", "a")
        try:
            child = subprocess.run(
                [sys.executable, os.path.abspath(__file__), "start",
                 "--project", "demo", "--task", "x", "--session", "s1",
                 "--owner", "a", "--new", "--workspace", root],
                capture_output=True, text=True, timeout=120,
                env={**os.environ, "EOS_LOCK_TIMEOUT": "1"})
            assert child.returncode != 0, child.stdout
            assert "BLOCKED" in (child.stdout + child.stderr), child.stdout
        finally:
            release_lock(handle, path, token)
        return "same-session process blocked"

    @case("an ancient timestamp on disk does not let another process steal a live lease")
    def _():
        import subprocess
        root = workspace()
        os.makedirs(os.path.dirname(lock_path(root, "demo")), exist_ok=True)
        with open(lock_path(root, "demo"), "w", encoding="utf-8", newline="\n") as handle_file:
            json.dump({"pid": 1, "session": "old", "owner": "x", "ts": 0}, handle_file)
        handle, path, token = acquire_lock(root, "demo", "s1", "a")
        try:
            child = subprocess.run(
                [sys.executable, os.path.abspath(__file__), "start",
                 "--project", "demo", "--task", "x", "--session", "s2",
                 "--owner", "b", "--new", "--workspace", root],
                capture_output=True, text=True, timeout=120,
                env={**os.environ, "EOS_LOCK_TIMEOUT": "1"})
            assert child.returncode != 0, child.stdout
            assert "BLOCKED" in (child.stdout + child.stderr), child.stdout
        finally:
            release_lock(handle, path, token)
        return "no TTL steal"

    @case("the lease is exclusive and released")
    def _():
        root = workspace()
        handle, path, token = acquire_lock(root, "demo", "s1", "a", timeout=1)
        release_lock(handle, path, token)
        handle, path, token = acquire_lock(root, "demo", "s2", "b", timeout=1)
        release_lock(handle, path, token)
        return "released"

    @case("two real processes cannot both become the writer")
    def _():
        import subprocess
        root = workspace()
        script = os.path.abspath(__file__)
        children = []
        for session in ("p1", "p2"):
            children.append(subprocess.Popen(
                [sys.executable, script, "start", "--project", "demo",
                 "--task", "race", "--session", session, "--owner", session,
                 "--new", "--workspace", root],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True))
        outputs = [child.communicate(timeout=120)[0] for child in children]
        codes = [child.returncode for child in children]
        assert codes.count(0) == 1, (codes, outputs)
        loser = [text for text, code in zip(outputs, codes) if code != 0][0]
        assert "BLOCKED" in loser, loser
        state = load_state(root, "demo")
        winner = "p1" if codes[0] == 0 else "p2"
        assert state["session_id"] == winner, (state, codes)
        return "exactly one writer"

    def atomic_args(root, session="s1", decision="edr-1", file="a.py"):
        return argparse.Namespace(project="demo", task="create a", session=session,
                                  decision=decision, file=[file],
                                  map_state="CURRENT", map_sha="", owner="eos.atomic",
                                  json=True, workspace=root)

    @case("an atomic completion is recorded closed with a verifiable event")
    def _():
        root = workspace()
        assert cmd_record_atomic(atomic_args(root)) == 0
        state = load_state(root, "demo")
        assert state["status"] == "closed", state
        assert state["decision"] == "edr-1", state
        assert state["files"] == ["a.py"], state
        assert state["map_state"] == "CURRENT", state
        assert state["completion"] == "atomic_post_write", state
        event = last_event(root, "demo")
        assert event["action"] == "atomic_complete", event
        assert event["event_sha256"] == digest({k: v for k, v in event.items()
                                                if k != "event_sha256"})
        return "closed"

    @case("the same atomic completion is idempotent")
    def _():
        root = workspace()
        assert cmd_record_atomic(atomic_args(root)) == 0
        before = len(open(events_path(root, "demo"), encoding="utf-8").readlines())
        assert cmd_record_atomic(atomic_args(root)) == 0
        after = len(open(events_path(root, "demo"), encoding="utf-8").readlines())
        assert before == after, (before, after)
        history = os.path.join(root, ".agents", "evidence", "work", "demo", "history")
        assert len(os.listdir(history)) == 1, os.listdir(history)
        return "duplicate skipped"

    @case("an open task is never closed or overwritten by an atomic completion")
    def _():
        root = workspace()
        cmd_start(argparse.Namespace(project="demo", task="standard task", session="s1",
                                     owner="agent1", new=False, workspace=root))
        assert cmd_record_atomic(atomic_args(root, session="s2", decision="edr-atomic",
                                             file="b.py")) == 0
        state = load_state(root, "demo")
        assert state["status"] == "planned", state
        assert state["session_id"] == "s1", state
        assert state["task"] == "standard task", state
        event = last_event(root, "demo")
        assert event["action"] == "atomic_complete", event
        assert event["atomic"]["decision"] == "edr-atomic", event
        assert event["atomic_session"] == "s2", event
        return "open task preserved"

    @case("a new session replaces a closed record but keeps both histories")
    def _():
        root = workspace()
        assert cmd_record_atomic(atomic_args(root, session="s1", decision="edr-1",
                                             file="a.py")) == 0
        assert cmd_record_atomic(atomic_args(root, session="s2", decision="edr-2",
                                             file="b.py")) == 0
        state = load_state(root, "demo")
        assert state["decision"] == "edr-2", state
        assert state["files"] == ["b.py"], state
        history = os.path.join(root, ".agents", "evidence", "work", "demo", "history")
        assert len(os.listdir(history)) == 2, os.listdir(history)
        actions = [json.loads(line)["action"]
                   for line in open(events_path(root, "demo"), encoding="utf-8")
                   if line.strip()]
        assert actions.count("atomic_complete") == 2, actions
        return "two sessions"

    MULTI = "Finish the release:\n1. wire the switch\n2. admin UI\n3. run the suite\nGo."

    def step(root, number, task=MULTI, session="s1"):
        args = atomic_args(root, session=session, decision=f"edr-{number}",
                           file=f"f{number}.py")
        args.task = task
        return cmd_record_atomic(args)

    def objective(root, action, **kw):
        base = dict(project="demo", session="s1", task="", done=[], add=[], next="", reason="", evidence="",
                    json=False, workspace=root, action=action, file=[], decision="")
        base.update(kw)
        return cmd_objective(argparse.Namespace(**base))

    @case("one file write never completes a multi-step request")
    def _():
        root = workspace()
        assert step(root, 1) == 0
        assert step(root, 2) == 0
        value = open_objective(root, "demo")
        assert value and value["status"] == "open" and len(value["items"]) == 3, value
        assert value["files"] == ["f1.py", "f2.py"]
        assert derived_next(value) == "item 1: wire the switch"
        assert "admin UI" not in load_state(root, "demo")["task"], "closed under the request's name"
        return "open"

    @case("two open objectives of one workspace merge without losing history or ownership")
    def _():
        root = workspace()
        step(root, 1)
        other = "# second request\n1. alpha work\n2. beta work\n"
        note_objective(root, "twin", other, "s1", authority=True)
        assert open_objective(root, "twin")
        assert objective(root, "merge", from_project="twin") == 1, "merge needs a reason"
        assert objective(root, "merge", from_project="demo", reason="x") == 1, "not itself"
        assert objective(root, "merge", from_project="twin", reason="x", session="s2") == 1, "a live owner is not overridden"
        assert objective(root, "merge", from_project="../x", reason="x") == 1, "plain ids only"
        assert objective(root, "merge", from_project="twin", reason="same workspace and session") == 0
        target = open_objective(root, "demo")
        assert target and "alpha work" in target["carried"] and "beta work" in target["carried"], target
        record = target["merged_from"][0]
        assert record["project"] == "twin" and record["session_id"] == "s1" and record["authority"], record
        assert len(record["items"]) == 2
        closed = load_objective(root, "twin")
        assert closed["status"] == "abandoned" and "merged into demo" in closed["reason"], closed
        log = os.path.join(root, ".agents", "evidence", "work", "twin", "objective.log.jsonl")
        with open(log, encoding="utf-8") as handle:
            assert any('"action": "open"' in row for row in handle), "source history kept"
        assert objective(root, "merge", from_project="twin", reason="again") == 1, "source is no longer open"
        return "merged"

    @case("a single-step write still closes and opens no objective")
    def _():
        root = workspace()
        assert step(root, 1, task="fix the typo in a.py") == 0
        assert open_objective(root, "demo") is None
        assert load_state(root, "demo")["task"] == "fix the typo in a.py"
        return "unchanged"

    @case("another session resumes with items and a next action and is not locked out")
    def _():
        root = workspace()
        step(root, 1)
        assert objective(root, "checkpoint", done=[1], evidence="wire the switch: 3 tests passed in test_switch.py", next="bind the form") == 0
        assert step(root, 2, task="devam et", session="s2") == 0
        value = open_objective(root, "demo")
        assert value["task"] == MULTI and value["session_id"] == "s2"
        assert derived_next(value) == "bind the form"
        assert [n for n, _ in pending_items(value)] == [2, 3]
        assert objective(root, "checkpoint", session="s2", done=[2], evidence="admin UI renders: browser check screenshot.png") == 0
        assert derived_next(open_objective(root, "demo")) == "item 3: run the suite"
        return "resumed"

    @case("done is refused while an item is open; abandon needs a reason")
    def _():
        root = workspace()
        step(root, 1)
        assert objective(root, "done") == 1
        assert objective(root, "abandon") == 1
        assert objective(root, "checkpoint", done=[9]) == 1
        assert objective(root, "done", done=[1, 2, 3]) == 1
        assert objective(root, "done", done=[1, 2, 3], evidence="gate PASS artifact + 33 tests") == 1, "unrelated evidence"
        for number, proof in ((1, "wire the switch: 3 tests passed in test_switch.py"), (2, "admin UI renders: browser check screenshot.png"),
                              (3, "run the suite: 33 tests passed in suite.log")):
            assert objective(root, "checkpoint", done=[number], evidence=proof) == 0
        assert objective(root, "done", evidence="the full suite ran: 33 tests passed for the switch and admin UI") == 0
        assert open_objective(root, "demo") is None
        assert step(root, 4) == 0
        assert open_objective(root, "demo") is None, "a late write reopened a finished request"
        return "explicit end"

    @case("a new multi-step request keeps the unfinished items of the old one")
    def _():
        root = workspace()
        step(root, 1)
        objective(root, "checkpoint", done=[1], evidence="wire the switch: 3 tests passed in test_switch.py")
        step(root, 2, task="Also:\n1. run the suite\n2. write notes")
        value = open_objective(root, "demo")
        assert [i["text"] for i in value["items"]] == ["run the suite", "write notes"]
        assert value["carried"] == ["admin UI"], value["carried"]
        return "carried"

    @case("a STANDARD write advances the objective too, and pasted bullets open none")
    def _():
        root = workspace()
        assert objective(root, "step", task="- PASS a\n- PASS b", file=["x.py"]) == 0
        assert open_objective(root, "demo") is None
        assert objective(root, "step", task=MULTI, file=["x.py"], decision="edr-9") == 0
        assert open_objective(root, "demo")["files"] == ["x.py"]
        assert objective(root, "open", session="s2", task="migrate the panel") == 0
        value = open_objective(root, "demo")
        assert [i["text"] for i in value["items"]] == ["migrate the panel"]
        assert len(value["carried"]) == 3
        return "advanced"

    @case("a tampered objective is refused, not silently replaced")
    def _():
        root = workspace()
        step(root, 1)
        value = read_json(objective_path(root, "demo"))
        value["items"][0]["done"] = True
        write_json(objective_path(root, "demo"), value)
        assert step(root, 2) == 1
        assert objective(root, "checkpoint", done=[2]) == 1
        return "fail closed"

    @case("concurrent atomic records serialise under the OS lock")
    def _():
        import subprocess
        root = workspace()
        script = os.path.abspath(__file__)
        children = []
        for session, decision, file in (("s1", "edr-a", "a.py"),
                                        ("s2", "edr-b", "b.py")):
            children.append(subprocess.Popen(
                [sys.executable, script, "record-atomic", "--project", "demo",
                 "--task", "atomic", "--session", session, "--decision", decision,
                 "--file", file, "--map-state", "CURRENT", "--json",
                 "--workspace", root],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True))
        outputs = [child.communicate(timeout=120)[0] for child in children]
        codes = [child.returncode for child in children]
        assert codes == [0, 0], (codes, outputs)
        events = [json.loads(line) for line in open(events_path(root, "demo"),
                                                    encoding="utf-8") if line.strip()]
        assert [event["action"] for event in events].count("atomic_complete") == 2, events
        previous = ""
        for event in events:
            assert event["prev_sha256"] == previous, event
            assert event["event_sha256"] == digest({k: v for k, v in event.items()
                                                    if k != "event_sha256"}), event
            previous = event["event_sha256"]
        history = os.path.join(root, ".agents", "evidence", "work", "demo", "history")
        assert len(os.listdir(history)) == 2, os.listdir(history)
        return "serialised"

    @case("a corrupt state is refused and recover restores the event state")
    def _():
        root = workspace()
        cmd_start(argparse.Namespace(project="demo", task="fix a", session="s1",
                                     owner="agent1", new=False, workspace=root))
        path = state_path(root, "demo")
        data = read_json(path)
        data["task"] = "tampered"
        write_json(path, data)
        try:
            load_state(root, "demo")
        except SystemExit:
            pass
        else:
            raise AssertionError("corrupt state was accepted")
        assert cmd_recover(argparse.Namespace(project="demo", apply=True, workspace=root)) == 0
        state = load_state(root, "demo")
        assert state["task"] == "fix a"
        return "recovered"

    @case("closing a work state with an unreadable linked decision is blocked")
    def _():
        root = workspace()
        cmd_start(argparse.Namespace(project="demo", task="fix a", session="s1",
                                     owner="agent1", new=False, workspace=root))
        args = argparse.Namespace(project="demo", session="s1", status="in_progress",
                                  decision="edr-missing", challenge="", file=[], error=[],
                                  clear_error=[], test="", next="", map_sha="", git_head="",
                                  git_branch="", takeover=False, reason="", owner="",
                                  workspace=root)
        assert cmd_update(args) == 0
        close = argparse.Namespace(project="demo", session="s1", takeover=False,
                                   reason="", owner="", workspace=root)
        assert cmd_close(close) == 1
        return "unproven completion blocked"

    @case("a blocked write is recorded without touching the owner's state")
    def _():
        root = workspace()
        assert cmd_start(argparse.Namespace(project="demo", task="fix a", session="s1",
                                            owner="agent1", new=False,
                                            workspace=root)) == 0
        state_file = state_path(root, "demo")
        events_file = events_path(root, "demo")
        with open(state_file, "rb") as handle:
            state_before = handle.read()
        with open(events_file, "rb") as handle:
            events_before = handle.read()
        args = argparse.Namespace(
            project="demo", path="blocked.py", session="s2",
            reason="another session owns this write surface", decision="",
            map_state="CURRENT", map_sha="ABC", json=True, workspace=root,
        )
        assert cmd_record_blocked(args) == 0
        with open(state_file, "rb") as handle:
            assert handle.read() == state_before
        with open(events_file, "rb") as handle:
            assert handle.read() == events_before
        blocked_dir = os.path.join(root, ".agents", "evidence", "work", "demo", "blocked")
        files = os.listdir(blocked_dir)
        assert len(files) == 1, files
        value = read_json(os.path.join(blocked_dir, files[0]))
        assert value["session"] == "s2", value
        assert value["path"] == "blocked.py", value
        assert "another session owns" in value["reason"], value
        return "blocked evidence isolated"

    passed = failed = 0
    for name, fn in cases:
        try:
            detail = fn()
            passed += 1
            print(f"PASS  {name}  [{detail}]")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"FAIL  {name}: {type(exc).__name__}: {exc}")
    print(f"\n{passed}/{len(cases)} cases passed")
    return 0 if failed == 0 else 1


def main() -> int:
    parser = argparse.ArgumentParser(prog="work_state.py", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--workspace")
    common.add_argument("--project", required=True)

    p = sub.add_parser("start", parents=[common])
    p.add_argument("--task", required=True)
    p.add_argument("--session", required=True)
    p.add_argument("--owner", default="")
    p.add_argument("--new", action="store_true")
    p.add_argument("--takeover", action="store_true")
    p.add_argument("--reason", default="")
    p.set_defaults(func=cmd_start)

    p = sub.add_parser("update", parents=[common])
    p.add_argument("--session", required=True)
    p.add_argument("--status", default="")
    p.add_argument("--decision", default="")
    p.add_argument("--challenge", default="")
    p.add_argument("--file", action="append", default=[])
    p.add_argument("--error", action="append", default=[])
    p.add_argument("--clear-error", action="append", default=[])
    p.add_argument("--test", default="")
    p.add_argument("--next", default="")
    p.add_argument("--map-sha", default="")
    p.add_argument("--git-head", default="")
    p.add_argument("--git-branch", default="")
    p.add_argument("--takeover", action="store_true")
    p.add_argument("--reason", default="")
    p.add_argument("--owner", default="")
    p.set_defaults(func=cmd_update)

    p = sub.add_parser("close", parents=[common])
    p.add_argument("--session", required=True)
    p.add_argument("--takeover", action="store_true")
    p.add_argument("--reason", default="")
    p.add_argument("--owner", default="")
    p.set_defaults(func=cmd_close)

    p = sub.add_parser("record-atomic", parents=[common])
    p.add_argument("--task", default="")
    p.add_argument("--session", default="")
    p.add_argument("--decision", required=True)
    p.add_argument("--file", action="append", default=[])
    p.add_argument("--map-state", default="")
    p.add_argument("--map-sha", default="")
    p.add_argument("--owner", default="")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_record_atomic)

    p = sub.add_parser("record-blocked")
    p.add_argument("--workspace")
    p.add_argument("--project", default="")
    p.add_argument("--path", required=True)
    p.add_argument("--session", default="")
    p.add_argument("--reason", required=True)
    p.add_argument("--decision", default="")
    p.add_argument("--map-state", default="")
    p.add_argument("--map-sha", default="")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_record_blocked)

    p = sub.add_parser("objective", parents=[common])
    p.add_argument("action", choices=["open", "step", "show", "checkpoint", "done", "abandon", "block", "unblock", "reopen", "claim", "merge"])
    p.add_argument("--from-project", dest="from_project", default="")
    p.add_argument("--file", action="append", default=[])
    p.add_argument("--decision", default="")
    p.add_argument("--session", default="")
    p.add_argument("--task", default="")
    p.add_argument("--done", type=int, action="append", default=[])
    p.add_argument("--add", action="append", default=[])
    p.add_argument("--evidence", default="")
    p.add_argument("--next", default="")
    p.add_argument("--reason", default="")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_objective)

    p = sub.add_parser("resume", parents=[common])
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_resume)
    p = sub.add_parser("status", parents=[common])
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_status)
    p = sub.add_parser("recover", parents=[common])
    p.add_argument("--apply", action="store_true")
    p.set_defaults(func=cmd_recover)
    p = sub.add_parser("selftest")
    p.set_defaults(func=lambda _args: selftest())
    args = parser.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
