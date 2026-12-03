"""Generate EOS-owned hook settings for a supported host session."""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import re
import shlex
import sys

import _eos_paths as ep
import eos_discipline
import nexus_event

EVENTS = {
    "claude": ("SessionStart", "UserPromptSubmit", "Stop", "SessionEnd", "PreToolUse",
               "PostToolUse", "PostToolUseFailure", "PermissionDenied", "SubagentStart", "SubagentStop"),
    "codex": ("SessionStart", "SessionEnd", "UserPromptSubmit", "Stop", "PreToolUse", "PostToolUse",
              "SubagentStart", "SubagentStop"),
}


GUARDED_TOOLS = {"claude": "Write|Edit|MultiEdit|NotebookEdit|Bash|PowerShell",
                 "codex": "Bash|apply_patch|Edit|Write|shell|exec_command|local_shell"}


def quote(value, shell):
    if shell == "powershell":
        return "'" + value.replace("'", "''") + "'"
    return shlex.quote(value.replace("\\", "/") if os.name == "nt" else value)


def stable_launcher():
    """The installed `eos` launcher, when this engine runs from an EOS home that has one."""
    home = Path(os.environ.get("EOS_HOME") or Path.home() / ".eos")
    launcher = home / "bin" / ("eos.exe" if os.name == "nt" else "eos")
    try:
        engine = Path(__file__).resolve().parent
        inside = home.resolve() in engine.parents
    except OSError:
        return None
    return launcher if inside and launcher.is_file() else None


def config(host, shell):
    here = Path(__file__).resolve().parent

    launcher = stable_launcher()

    def command(script, *args):
        # Preferred: the stable `eos hook` launcher. Its text never names a version directory, so host
        # trust records (Codex keeps one per hook text) survive updates. Fallback: the pinned interpreter.
        parts = ([str(launcher), "hook", script, *args] if launcher
                 else [sys.executable, "-B", str(here / script), *args])
        return ("& " if shell == "powershell" else "") + " ".join(quote(part, shell) for part in parts)

    hooks = {
        event: [{"hooks": [{"type": "command", "command": command("nexus_event.py", host),
                            "async": True, "timeout": 3 if event == "SessionEnd" else 5}]}] for event in EVENTS[host]
    }
    hooks["SessionStart"][0]["hooks"].insert(0, {"type": "command", "timeout": 5,
                                              "command": command("eos_host_hooks.py", "context", host)})
    hooks["UserPromptSubmit"][0]["hooks"].insert(0, {"type": "command", "timeout": 8,
                                                  "command": command("eos_host_hooks.py", "prompt", host)})
    # Completion gate: a turn may not end while a fresh objective still has unticked, unblocked items.
    hooks["Stop"][0]["hooks"].insert(0, {"type": "command", "timeout": 8,
                                      "command": command("eos_host_hooks.py", "stop", host)})
    # The write guard: synchronous, and only for tools that can change files.
    guard = {"type": "command", "timeout": 120, "command": command("host_guard.py", host)}
    if shell == "powershell":
        # `& program` leaves exit code 2 in $LASTEXITCODE; the host sees 1 unless it is passed on.
        guard["command"] += "; if ($null -eq $LASTEXITCODE) { exit 2 } else { exit $LASTEXITCODE }"
    if host == "claude":
        # Without this Claude Code runs the call when the hook fails or times out.
        guard["onFailure"] = "block"
    hooks["PreToolUse"].insert(0, {"matcher": GUARDED_TOOLS[host], "hooks": [guard]})
    return {"hooks": hooks}


def context(host):
    raw = sys.stdin.buffer.read(nexus_event.MAX_HOOK_BYTES + 1)
    if len(raw) > nexus_event.MAX_HOOK_BYTES:
        return
    try:
        event = json.loads(raw)
        if not isinstance(event, dict) or event.get("hook_event_name") != "SessionStart":
            return
        root = nexus_event.hook_workspace(event)
        if root is None:
            return
    except (AttributeError, OSError, ValueError, TypeError):
        return
    discipline = eos_discipline.describe(ep.ENGINE_ROOT)
    policy = eos_discipline.render(discipline)
    routes = "Use `eos route` for task-level project, skill and specialist selection when needed."
    # Start, resume, compaction and model switch all arrive here: the ledger is re-offered each time.
    project = owned_objective(root, event.get("session_id"))[0] or route_project(root, event)
    ledger = ledger_lines(root, project, closed=3)
    if ledger:
        routes += "\n<eos-ledger>\n" + "\n".join(ledger) + "\n</eos-ledger>"
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart",
                                            "additionalContext": policy + "\n" + routes}}), flush=True)
    record_context(host, root, event, discipline, "native-session-context")


def record_context(host, root, event, discipline, mechanism):
    session = nexus_event.opaque(event.get("session_id"))
    if session and discipline["status"] == "AVAILABLE":
        if mechanism == "native-session-context":
            nexus_event.emit(root, f"{host}-{session}", host, "context.resolved",
                             mechanism="activation-discipline", version=f"revision-{discipline['revision']}")
        # Writing to stdout proves the context was offered to the host, not that it was accepted.
        nexus_event.emit(root, f"{host}-{session}", host, "discipline.context_emitted",
                         mechanism=mechanism, version=f"revision-{discipline['revision']}",
                         content_sha256=discipline["content_sha256"], model=nexus_event.identifier(event.get("model")))
    elif session:
        nexus_event.emit(root, f"{host}-{session}", host, "discipline.unavailable",
                         mechanism=mechanism)


def route(task, root, cwd=None):
    """Run the engine router in this process, so the prompt never reaches a command line."""
    router = Path(ep.ENGINE_ROOT) / "router" / "route_task.py"
    output = io.StringIO()
    argv, path = sys.argv, list(sys.path)
    sys.argv = [str(router), "--task", task, "--root", str(root), "--cwd", str(cwd or root)]
    try:
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
            try:
                runpy.run_path(str(router), run_name="__main__")
            except SystemExit as stop:
                if stop.code not in (0, None):
                    return None
        result = json.loads(output.getvalue())
        return result if isinstance(result, dict) else None
    except Exception:  # noqa: BLE001 - routing advice must never break the host prompt
        return None
    finally:
        sys.argv, sys.path[:] = argv, path


def _line(value, limit=200):
    """One printable line from registry text: no control characters, bounded length."""
    if not isinstance(value, str):
        return ""
    text = "".join(ch for ch in value if ch.isprintable())
    # Angle brackets could close the <eos-...> wrapper this text is placed in.
    return text.replace("<", "‹").replace(">", "›").strip()[:limit]


FOLLOW_UP_WORDS = 4
CONTINUE_WORDS = {"continue", "resume", "devam", "devam et", "go on", "keep going"}


def routing_text(task, previous, root, event):
    """What the router reads. A new request is routed on its own words, so a changed task changes
    the selection. Only a short follow-up ("do it", "devam et") borrows the request it refers to,
    and "continue" also borrows the open objective's pending items."""
    text = task.strip()[:8000]
    if len(text.split()) >= FOLLOW_UP_WORDS and text.casefold().rstrip(".!?") not in CONTINUE_WORDS:
        return text
    parts = [text]
    if previous:
        parts.insert(0, previous.strip()[:4000])
    if text.casefold().rstrip(".!?") in CONTINUE_WORDS:
        try:
            import work_state  # noqa: PLC0415
            project = (route_project(root, event) or "")
            objective = work_state.open_objective(str(root), project) if project else None
            if objective:
                parts.insert(0, " ".join(item for _, item in work_state.pending_items(objective)[:6]))
        except (OSError, ValueError, SystemExit, ImportError):
            pass
    return " . ".join(part for part in parts if part)[:8000]


def owned_objective(root, session):
    """(project, objective) of the open objective this session owns, or ("", None)."""
    import work_state  # noqa: PLC0415
    base = Path(root) / ".agents" / "evidence" / "work"
    try:
        names = sorted(entry.name for entry in base.iterdir() if entry.is_dir())
    except OSError:
        return "", None
    for name in names:
        try:
            value = work_state.open_objective(str(root), name)
        except (OSError, ValueError, SystemExit):
            continue
        if value and work_state.same_session(value, session):
            return name, value
    return "", None


def route_project(root, event):
    routed = route("project", root, event.get("cwd"))
    return nexus_event.identifier(((routed or {}).get("resolved") or {}).get("project_id")) or ""


def ledger_lines(root, project, closed=2):
    """The project's durable state: the open objective and what was recently delivered."""
    if not project:
        return []
    try:
        import work_state  # noqa: PLC0415
        lines = []
        objective = work_state.open_objective(str(root), project)
        if objective:
            lines.extend(_line(line, 240) for line in work_state.objective_lines(objective)[:12])
            lines.append("next: " + _line(work_state.derived_next(objective), 240))
        for item in work_state.recent_closed(str(root), project, closed):
            lines.append(_line(f"delivered earlier ({item['status']}, {item['at'][:10]}): {item['task']}"
                               + (f" | evidence: {item['evidence']}" if item["evidence"] else ""), 330))
        if lines:
            lines.append("a new request is routed on its own words: do not redo delivered work, keep "
                         "its decisions and safety limits, and link regressions to it.")
        return lines
    except Exception:  # noqa: BLE001 - the ledger is advice; it must never break the host prompt
        return []


def depth_of(routed):
    return [name for name in (routed.get("skills") or {}).get("primary") or [] if name == "fable-5-1"]


def caps(task, risk):
    """Simple work gets few skills and no panel of specialists; complex or high-risk work gets more."""
    simple = len(task.split()) <= 14 and risk not in {"high", "critical"}
    return (3, 2) if simple else (5, 4)


def prompt(host):
    raw = sys.stdin.buffer.read(nexus_event.MAX_HOOK_BYTES + 1)
    if len(raw) > nexus_event.MAX_HOOK_BYTES:
        return
    try:
        event = json.loads(raw.decode("utf-8", "replace"))
        if not isinstance(event, dict) or event.get("hook_event_name") != "UserPromptSubmit":
            return
        root = nexus_event.hook_workspace(event)
        task = event.get("prompt")
        if root is None or not isinstance(task, str) or not task.strip():
            return
        task = task.encode("utf-8", "replace").decode("utf-8")
    except (AttributeError, OSError, ValueError, TypeError):
        return
    discipline = eos_discipline.describe(ep.ENGINE_ROOT)
    core_context = eos_discipline.render(discipline)
    session_key = str(event.get("session_id") or "")
    previous = ""
    try:
        import host_guard  # noqa: PLC0415
        previous = host_guard.task_for(session_key)
        host_guard.remember_task(session_key, task)
    except OSError:
        pass  # without it the guard asks instead of opening a record itself
    routed = route(routing_text(task, previous, root, event), root, event.get("cwd"))
    if routed is None:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                                "additionalContext": core_context}}), flush=True)
        record_context(host, root, event, discipline, "native-prompt-context")
        return
    project = nexus_event.identifier((routed.get("resolved") or {}).get("project_id"))
    risk = nexus_event.identifier((routed.get("risk") or {}).get("level")) or "unknown"
    skills = routed.get("skills") or {}
    reasons = skills.get("selection_reasons") or {}
    skill_cap, specialist_cap = caps(task, risk)
    # fable-5-1 is the methodology-depth mechanism, not a task skill; Fable 5.2 and GPT-6.2 Astra
    # are the mandatory core and are never part of this selection.
    names = [name for name in (skills.get("primary") or []) if nexus_event.identifier(name)
             and name != "fable-5-1"][:skill_cap]
    specialists = [name for name in ((routed.get("agents") or {}).get("specialists") or [])
                   if nexus_event.identifier(name)][:specialist_cap]
    lines = ["<eos-route>", f"project: {project or 'unresolved'} | risk: {risk}"]
    # One contract: the risk gate, policy, graph and discipline signals the workspace route hook
    # used to inject separately now ride in this single block, so a prompt is routed once.
    policy = (routed.get("risk") or {}).get("policy") or {}
    gate = nexus_event.identifier(policy.get("gate"))
    if gate:
        lines.append(f"gate: {gate}")
        action = _line(policy.get("action"))
        if action and gate != "auto":
            lines.append(f"policy: {action}")
    if routed.get("kg_required"):
        lines.append("kg_required: true")
    signal = routed.get("fable_5_1_signal") or {}
    if signal.get("active"):
        lines.append("methodology depth: fable-5-1 active" + (f" ({_line(signal.get('reason'), 60)})" if signal.get("reason") else ""))
    if names:
        lines.append("task skills (invoke the Skill tool for each one the work needs; a skill counts as loaded only after that call): " + ", ".join(names))
    if specialists:
        lines.append("specialists (delegate independent work with the Agent tool when it pays off; otherwise work inline): " + ", ".join(specialists))
    lines.extend(ledger_lines(root, project))
    lines.append("</eos-route>")
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                            "additionalContext": core_context + "\n" + "\n".join(lines)}}), flush=True)
    record_context(host, root, event, discipline, "native-prompt-context")
    session = nexus_event.opaque(event.get("session_id"))
    if not session:
        return
    stream = f"{host}-{session}"
    nexus_event.emit(root, stream, host, "query.routed")
    if project:
        nexus_event.emit(root, stream, host, "context.resolved")
    if depth_of(routed) and signal.get("active"):
        nexus_event.emit(root, stream, host, "skill.selected", skill="fable-5-1", reason="methodology-depth")
    for name in names:
        nexus_event.emit(root, stream, host, "skill.selected", skill=name, reason=reasons.get(name))
    for name in specialists:
        nexus_event.emit(root, stream, host, "agent.selected", agent=name)


STOP_FRESH_SECONDS = 4 * 3600


STOP_INTENT = re.compile(r"\b(stop|halt|cancel|enough|durdur|dur|yeter|iptal|b[ıi]rak)\b", re.I)


def _age(stamp):
    """Seconds since an ISO timestamp, or None when it is unreadable or in the future."""
    from datetime import datetime, timezone  # noqa: PLC0415
    try:
        age = (datetime.now(timezone.utc)
               - datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))).total_seconds()
    except (ValueError, TypeError):
        return None
    return age if age > -300 else None


def stop_requested(prompt_text):
    """A short last user message that tells the agent to stop is never overridden."""
    words = (prompt_text or "").split()
    return 0 < len(words) <= 8 and bool(STOP_INTENT.search(prompt_text))


def stop_reason(objective, session, last_prompt=""):
    """The continuation prompt, or "" when the turn may end.

    Only the session that owns the objective is held: another session in the same project
    (a reviewer, a Q&A chat, a headless run) is never told to continue someone else's work."""
    import work_state  # noqa: PLC0415
    if not work_state.same_session(objective, session) or stop_requested(last_prompt):
        return ""
    pending = work_state.pending_items(objective)
    if not pending:
        return ""
    blocked = objective.get("blocked")
    if blocked:
        # A self-declared blocker releases the gate, but only for the freshness window.
        block_age = _age((blocked or {}).get("at"))
        if block_age is not None and block_age <= STOP_FRESH_SECONDS:
            return ""
    age = _age(objective.get("updated_at"))
    if age is None or age > STOP_FRESH_SECONDS:
        return ""
    lines = [f"EOS completion gate: the open objective still has {len(pending)} unticked item(s).",
             *(_line(f"[ ] {n}. {text}", 200) for n, text in pending[:6]),
             "Continue with the next item now. Stopping is valid only when: a person's decision or approval "
             "is required, a security boundary blocks you, a quota or external dependency blocks you (run "
             "`work_state.py objective block --reason <text>`), or the user dropped it (`abandon --reason`). "
             "Context size or session capacity is not a reason: the host compacts. Tick finished items with "
             "`objective checkpoint --done N`; close with `objective done --evidence <proof>`."]
    return "\n".join(lines)


def stop(host):
    """Stop hook. Fails open on any problem; blocks at most once per stop (stop_hook_active)."""
    raw = sys.stdin.buffer.read(nexus_event.MAX_HOOK_BYTES + 1)
    if len(raw) > nexus_event.MAX_HOOK_BYTES:
        return
    try:
        event = json.loads(raw)
        if (not isinstance(event, dict) or event.get("hook_event_name") != "Stop"
                or event.get("stop_hook_active")):
            return
        root = nexus_event.hook_workspace(event)
        if root is None:
            return
        import work_state  # noqa: PLC0415
        # The record names its owner, so the session finds its objective without resolving a project
        # from a working directory (a hub root is not itself a project).
        project, objective = owned_objective(root, event.get("session_id"))
        if not objective:
            return
        last = ""
        try:
            import host_guard  # noqa: PLC0415
            last = host_guard.task_for(str(event.get("session_id") or ""))
        except (OSError, ImportError):
            pass
        reason = stop_reason(objective, event.get("session_id"), last) if objective else ""
    except Exception:  # noqa: BLE001 - a gate that cannot decide must let the turn end
        return
    if not reason:
        return
    print(json.dumps({"decision": "block", "reason": reason}), flush=True)
    session = nexus_event.opaque(event.get("session_id"))
    if session:
        nexus_event.emit(root, f"{host}-{session}", host, "completion.gate_blocked")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("config", "context", "prompt", "stop"))
    parser.add_argument("host", choices=EVENTS)
    parser.add_argument("--shell", choices=("bash", "powershell"), default="bash")
    args = parser.parse_args()
    if args.action == "config":
        print(json.dumps(config(args.host, args.shell)))
    elif args.action == "prompt":
        prompt(args.host)
    elif args.action == "stop":
        stop(args.host)
    else:
        context(args.host)


if __name__ == "__main__":
    main()
