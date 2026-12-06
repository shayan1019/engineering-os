"""NEXUS read-only EOS evidence observer and private desktop stream."""
from __future__ import annotations

import argparse
import hashlib
import heapq
import hmac
import json
import math
import os
import re
import stat
import sys
import threading
import time
from collections import Counter, OrderedDict, deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from itertools import islice
from pathlib import Path
from typing import BinaryIO

MAX_LINE = 16384
MAX_FILES = 64
MAX_SCAN_ENTRIES = 4096
MAX_EVENTS = 500
MAX_SESSIONS = 256
MAX_PROJECTS = 16
MAX_REGISTRY = 1_000_000
MAX_REGISTRY_ITEMS = 96
MAX_GRAPH_BUILD_STATE = 16384
MAX_DETAIL_SESSIONS = 24
MAX_SKILL_ITEMS = 1024
MAX_SKILL_ROWS = 64
MAX_AGENT_ROWS = 24
MAX_NAMES = 128
MAX_LEDGER_FILES = 32
MAX_LEDGER_BYTES = 262144
MAX_SNAPSHOT = 1_000_000
UNVERIFIED_PASS = "REPORTED_PASS"
TAIL_BYTES = 65536
POLL_BYTES = 262144
LIVE_SECONDS = 60
HELLO_CONTEXT = b"eos-nexus-stdio-v1"
FAMILIES = ("tools", "skills")
ALLOWED_STATUS = {"ALLOW", "NO_OBJECTION", "ASK", "ERROR", "DENY", "AFTER", "USED", "SKIPPED", "CLOSED", "FAILED", "TOUCHED", "BLOCKED", "PASS", "FAIL"}

EVENT_STATES = {
    "session.started": "ACTIVE", "session.heartbeat": "ACTIVE",
    "session.resumed": "ACTIVE", "session.idle": "IDLE", "session.ended": "COMPLETED",
    "agent.selected": "SELECTED", "agent.started": "ACTIVE", "agent.completed": "COMPLETED",
    "agent.failed": "FAILED", "agent.denied": "DENIED", "agent.stopped": "STOPPED",
    "skill.discovered": "DISCOVERED", "skill.selected": "RECOMMENDED", "skill.not_used": "NOT_USED",
    "skill.loaded": "LOADED", "skill.used": "IN_USE", "skill.completed": "COMPLETED",
    "skill.rejected": "REJECTED", "skill.unavailable": "UNAVAILABLE", "skill.failed": "FAILED",
    "tool.started": "ACTIVE", "tool.completed": "COMPLETED", "tool.failed": "FAILED",
    "tool.denied": "DENIED",
    "model.reported": "OBSERVED", "mcp.reported": "OBSERVED",
    "context.resolved": "OBSERVED", "query.routed": "OBSERVED",
    "discipline.context_emitted": "CONTEXT_EMITTED",
    "discipline.injected": "INJECTED", "discipline.unavailable": "UNAVAILABLE",
    "engine.reported": "OBSERVED", "graph.reported": "OBSERVED", "orchestrator.reported": "OBSERVED",
    "security.denied": "DENY", "security.allowed": "ALLOW", "security.asked": "ASK",
    "gate.verified": "OBSERVED", "gate.started": "RUNNING", "evidence.recorded": "OBSERVED",
    "promotion.recorded": "OBSERVED", "rollback.recorded": "OBSERVED",
    "telemetry.loss": "LOSS",
    "completion.gate_blocked": "BLOCKED", "completion.gate_stalled": "STALLED",
    "completion.gate_unavailable": "UNAVAILABLE", "completion.continued": "CONTINUED",
    "ceo.decision": "DECIDED", "ceo.delegation_ran": "DELEGATED", "ceo.delegation_ignored": "IGNORED",
}
# A producer reason is a short token, never prose: words joined by - or _.
REASON = re.compile(r"[a-z]{2,16}(?:[-_][a-z0-9]{1,16}){0,3}", re.ASCII)
REASON_KINDS = {"skill.rejected", "skill.failed", "skill.unavailable", "agent.failed", "agent.denied",
                "tool.failed", "tool.denied", "security.denied", "security.asked"}
# Documented merge: the unified discipline replaced two earlier methodology skills.
LEGACY_ALIASES = {"fable5-thinking": "fable-5-1", "graph-engineering": "fable-5-1"}
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,99}", re.ASCII)
LOCAL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}", re.ASCII)
# Known credential forms are excluded even when a producer places them in an ID.
CREDENTIAL = re.compile(
    r"(?:^|[:/.])(?:sk-(?:ant-|proj-|svcacct-)?[A-Za-z0-9_-]{12,}"
    r"|gh[pousr]_[A-Za-z0-9]{10,}|github_pat_[A-Za-z0-9_]{10,}"
    r"|(?:AKIA|ASIA)[A-Z0-9]{16}|xox[baprs]-[A-Za-z0-9-]{10,})"
    r"|^eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\."
    r"|^[A-Za-z0-9_-]{48,}$", re.ASCII,
)


PATH_ROOTS = {"users", "user", "home", "etc", "var", "tmp", "usr", "windows", "program", "programdata", "mnt", "opt"}


def identifier(value: object, pattern: re.Pattern = IDENTIFIER) -> str | None:
    if isinstance(value, str) and pattern.fullmatch(value) and not CREDENTIAL.search(value):
        # A provider/model pair has one slash; deeper or rooted shapes are file paths.
        parts = value.split("/")
        if len(parts) > 2 or (len(parts) == 2 and parts[0].lower() in PATH_ROOTS):
            return None
        return value
    return None


def timestamp(value: object) -> str | None:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9TZ:+.\-]{10,40}", value):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            return None
        return parsed.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    except (ValueError, OverflowError):
        return None


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def duration(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 86400:
        return float(value)
    return None


def local_path(path: Path) -> Path:
    """Normalize lexically. Never follow a workspace-controlled junction."""
    normalized = Path(os.path.abspath(path))
    if str(normalized).startswith(("\\\\", "//")):
        raise OSError("non-local path")
    if os.name == "nt" and normalized.drive:
        import ctypes
        if ctypes.windll.kernel32.GetDriveTypeW(normalized.anchor) == 4:
            raise OSError("non-local drive")
    return normalized


def checked_stat(path: Path, *, directory: bool) -> os.stat_result:
    for parent in reversed(path.parents):
        parent_stat = parent.lstat()
        if is_redirect(parent_stat) or not stat.S_ISDIR(parent_stat.st_mode):
            raise OSError("redirected parent")
    info = path.lstat()
    if is_redirect(info) or not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)):
        raise OSError("unexpected file type")
    if not directory and info.st_nlink != 1:
        raise OSError("unexpected file links")
    return info


def is_redirect(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    )


def open_checked(path: Path, expected: os.stat_result) -> BinaryIO:
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    stream = os.fdopen(os.open(path, flags), "rb")
    actual = os.fstat(stream.fileno())
    if not os.path.samestat(expected, actual) or not stat.S_ISREG(actual.st_mode) or actual.st_nlink != 1:
        stream.close()
        raise OSError("changed file")
    return stream


def bounded_bytes(path: Path, limit: int) -> bytes:
    info = checked_stat(path, directory=False)
    if info.st_size > limit:
        raise ValueError("input exceeds limit")
    with open_checked(path, info) as stream:
        payload = stream.read(limit + 1)
    if len(payload) > limit:
        raise ValueError("input grew over limit")
    return payload


def list_candidates(directory: Path, suffix: str, issues: Counter, *, directories: bool = False) -> list[tuple]:
    try:
        checked_stat(directory, directory=True)
        with os.scandir(directory) as entries:
            batch = list(islice(entries, MAX_SCAN_ENTRIES + 1))
            if len(batch) > MAX_SCAN_ENTRIES:
                issues["directory_limit"] += 1
            candidates = []
            for entry in batch[:MAX_SCAN_ENTRIES]:
                name = entry.name
                if not name.endswith(suffix):
                    continue
                try:
                    info = entry.stat(follow_symlinks=False)
                    if is_redirect(info):
                        issues["redirect_skipped"] += 1
                    elif directories and stat.S_ISDIR(info.st_mode):
                        candidates.append((info.st_mtime_ns, Path(entry.path), info))
                    elif not directories and stat.S_ISREG(info.st_mode):
                        candidates.append((info.st_mtime_ns, Path(entry.path), info))
                except OSError:
                    issues["read_error"] += 1
    except FileNotFoundError:
        return []
    except OSError:
        issues["read_error"] += 1
        return []
    candidates.sort(key=lambda candidate: (candidate[0], candidate[1].name), reverse=True)
    if len(candidates) > MAX_FILES:
        issues["file_limit"] += len(candidates) - MAX_FILES
    verified = []
    for stamp, path, _ in candidates[:MAX_FILES]:
        try:
            # Windows DirEntry.stat omits inode, device and link count.
            info = path.lstat()
            if is_redirect(info) or (not directories and info.st_nlink != 1):
                issues["redirect_skipped"] += 1
            else:
                verified.append((stamp, path, info))
        except OSError:
            issues["read_error"] += 1
    return verified


def registry_items(name: str, document: dict) -> list[str]:
    limit = MAX_SKILL_ITEMS if name == "SKILL_INDEX" else MAX_REGISTRY_ITEMS
    fields = {
        "AGENT_REGISTRY": ("roles",),
        "COMPATIBILITY": ("runtime_matrix",),
        "HOSTS": ("hosts",),
        "ORCHESTRATORS": ("providers",),
        "PROJECT_PROFILES": ("profiles", "projects"),
        "ROUTING_MAP": ("clusters",),
        "SKILL_INDEX": ("skills", "entries"),
    }
    items = set()
    for key in fields.get(name, ()):
        entries = document.get(key)
        if isinstance(entries, dict):
            entries = list(islice(entries.keys(), limit))
        if isinstance(entries, list):
            for entry in entries[:limit]:
                if isinstance(entry, dict):
                    entry = entry.get("id") or entry.get("name") or entry.get("runtime")
                item = identifier(entry, LOCAL_NAME)
                if item:
                    items.add(item)
    return sorted(items)


def skill_catalog(document: dict) -> list[list[str]]:
    """Compact provenance rows: name, source, scope, revision. Revision is a digest prefix."""
    rows = []
    entries = document.get("entries")
    for entry in (entries if isinstance(entries, list) else [])[:MAX_SKILL_ITEMS]:
        if not isinstance(entry, dict):
            continue
        name = identifier(entry.get("name"), LOCAL_NAME)
        if not name:
            continue
        digest = entry.get("sha256")
        rows.append([name, identifier(entry.get("source"), LOCAL_NAME) or "unknown",
                     identifier(entry.get("scope"), LOCAL_NAME) or "unknown",
                     digest[:12].lower() if isinstance(digest, str) and re.fullmatch(r"[0-9A-Fa-f]{64}", digest) else ""])
    return rows


def skill_counters(document: dict) -> dict:
    """Separate counters: a global catalog and a workspace catalog are different scopes.

    hostLoadable stays unknown with its reason: the index lists what exists on disk, not what a
    host's loader accepted, so counting it would be a guess."""
    entries = [e for e in (document.get("entries") if isinstance(document.get("entries"), list) else [])
               if isinstance(e, dict)]
    names = {identifier(e.get("name"), LOCAL_NAME) for e in entries} - {None}
    kinds = Counter()
    collisions = document.get("collisions") if isinstance(document.get("collisions"), list) else []
    for row in collisions:
        kind = identifier(row.get("kind"), LOCAL_NAME) if isinstance(row, dict) else None
        kinds[kind or "UNKNOWN"] += 1
    return {
        "entries": len(entries),
        "workspace": sum(1 for e in entries if e.get("scope") == "project"),
        "global": sum(1 for e in entries if e.get("scope") in ("user", "global")),
        "unknown": sum(1 for e in entries if e.get("scope") not in ("project", "user", "global")),
        "unique": len(names),
        "collisions": len(collisions),
        "collisionKinds": dict(kinds),
        "hostLoadable": None,
        "hostLoadableReason": "the skill index records files on disk; no host loader evidence is attached to it",
    }


def skill_index_files(engine: Path, roots) -> list[Path]:
    """The index files NEXUS may describe, best first.

    The installed engine writes one index per (version, workspace). The newest file by time is whatever workspace
    touched its index last, often a scratch or acceptance folder with a handful of skills, which then stood for
    every session on the screen. The index of this engine version and of a workspace NEXUS observes comes first,
    and the largest of those wins, so a small catalog never hides the real one."""
    folder = engine.parent.parent.parent / "state" / "skill-index"
    found = list_candidates(folder, ".json", Counter())
    version = engine.parent.name
    keys = set()
    for root in roots or ():
        try:
            text = os.path.normcase(os.path.abspath(str(root)))
            keys.add(hashlib.sha256(text.encode("utf-8")).hexdigest()[:16])
        except (OSError, ValueError):
            continue

    def entries(path: Path) -> int:
        try:
            return int(json.loads(bounded_bytes(path, MAX_REGISTRY).decode("utf-8-sig")).get("count") or 0)
        except (OSError, ValueError, TypeError, RecursionError):
            return 0

    current = [(m, p) for m, p, _ in found if p.name.startswith(version + "-")]
    observed = [(m, p) for m, p in current if p.stem.rsplit("-", 1)[-1] in keys]
    ordered = []
    for group in (observed, current, [(m, p) for m, p, _ in found]):
        ordered.extend(p for _m, p in sorted(group, key=lambda row: (-entries(row[1]), -row[0])))
    seen = set()
    return [p for p in ordered if not (p in seen or seen.add(p))]


def read_registry(engine: Path, roots=()) -> dict:
    engine = local_path(engine)
    result = {}
    required = ("AGENT_REGISTRY", "SKILL_INDEX", "HOSTS", "ORCHESTRATORS", "PROJECT_PROFILES")
    for name in required:
        result[name] = {"state": "unavailable"}
    for _, path, _ in list_candidates(engine / "registry", ".json", Counter()):
        name = identifier(path.stem, LOCAL_NAME)
        if not name:
            continue
        try:
            raw = bounded_bytes(path, MAX_REGISTRY)
            value = json.loads(raw.decode("utf-8-sig"))
            if not isinstance(value, dict):
                continue
            counts = {
                key: len(v) for k, v in islice(value.items(), MAX_REGISTRY_ITEMS)
                if isinstance(v, (list, dict)) and (key := identifier(k, LOCAL_NAME))
            }
            result[name] = {"state": "discovered", "sha256": hashlib.sha256(raw).hexdigest(),
                            "counts": counts, "items": registry_items(name, value)}
            if name == "SKILL_INDEX":
                result[name]["catalog"] = skill_catalog(value)
                result[name]["counters"] = skill_counters(value)
            if name == "ORCHESTRATORS" and isinstance(value.get("providers"), list):
                result[name]["adapterOnly"] = sorted({item for row in value["providers"][:MAX_REGISTRY_ITEMS]
                    if isinstance(row, dict) and (item := identifier(row.get("id"), LOCAL_NAME))
                    and isinstance(row.get("execution"), dict) and row["execution"].get("protocol") is None})
        except (OSError, ValueError, RecursionError):
            result[name] = {"state": "unavailable"}
    # An installed engine writes its skill index per workspace under the product
    # home; the newest one describes what routing actually saw.
    if engine.parent.parent.name == "versions":
        for path in skill_index_files(engine, roots):
            try:
                raw = bounded_bytes(path, MAX_REGISTRY)
                value = json.loads(raw.decode("utf-8-sig"))
                result["SKILL_INDEX"] = {"state": "discovered", "sha256": hashlib.sha256(raw).hexdigest(),
                                         "counts": {"entries": len(value["entries"])},
                                         "items": registry_items("SKILL_INDEX", value),
                                         "catalog": skill_catalog(value),
                                         "counters": skill_counters(value)}
                break
            except (OSError, ValueError, KeyError, TypeError, RecursionError):
                continue
    policy_path = engine / "skills" / "fable-5-1" / "core" / "activation-discipline.md"
    result["DISCIPLINE"] = {"state": "unavailable"}
    try:
        raw = bounded_bytes(policy_path, 1601)
        policy = raw.decode("utf-8").replace("\r\n", "\n").strip()
        header, _, body = policy.partition("\n")
        revision = re.fullmatch(r"<!-- eos-discipline revision=([1-9][0-9]{0,3}) -->", header)
        manifest_path = engine.parent / "install-manifest.json"
        if manifest_path.is_file():
            manifest = json.loads(bounded_bytes(manifest_path, MAX_REGISTRY).decode("utf-8"))
            rel = "engine/" + policy_path.relative_to(engine).as_posix()
            matching = [entry.get("sha256") for entry in manifest["entries"] if entry.get("rel") == rel]
            if matching != [hashlib.sha256(raw).hexdigest().upper()]:
                revision = None
        if revision and 0 < len(body.strip()) <= 1500:
            version = f"revision-{revision[1]}"
            sections = re.fullmatch(r"EOS Unified Engineering Discipline\n\n## Fable 5\.2\n\n(.+?)\n\n## GPT-6\.2 Astra\n\n(.+)", body.strip(), re.S)
            if int(revision[1]) < 3 or (sections and all(section.strip() for section in sections.groups())):
                result["DISCIPLINE"] = {"state": "available", "version": version,
                                        "content_sha256": hashlib.sha256(body.strip().encode("utf-8")).hexdigest()}
                if sections:
                    rel = policy_path.relative_to(engine).as_posix()
                    result["DISCIPLINE"]["components"] = [
                        {"name": name, "source": f"{rel}#{anchor}", "version": version,
                         "content_sha256": hashlib.sha256(section.strip().encode("utf-8")).hexdigest()}
                        for (name, anchor), section in zip(
                            (("Fable 5.2", "fable-52"), ("GPT-6.2 Astra", "gpt-62-astra")), sections.groups())
                    ]
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        pass
    installed_skills = []
    for _, skill, _ in list_candidates(engine / "skills", "", Counter(), directories=True):
        item = identifier(skill.name, LOCAL_NAME)
        if not item:
            continue
        try:
            checked_stat(skill / "SKILL.md", directory=False)
        except OSError:
            continue
        installed_skills.append(item)
    if installed_skills:
        index = result["SKILL_INDEX"]
        items = sorted(set(index.get("items", [])) | set(installed_skills))
        result["SKILL_INDEX"] = {**index, "state": "discovered", "items": items[:MAX_SKILL_ITEMS],
                                 "counts": {**index.get("counts", {}), "packaged": len(installed_skills)}}
    definitions = []
    for _, agent, _ in list_candidates(engine / "agents", ".md", Counter()):
        item = identifier(agent.stem, LOCAL_NAME)
        if item:
            definitions.append(item)
    if definitions:
        roster = result["AGENT_REGISTRY"]
        merged = sorted(set(roster.get("items", [])) | set(definitions))
        result["AGENT_REGISTRY"] = {**roster, "state": "discovered", "items": merged[:MAX_REGISTRY_ITEMS],
                                    "counts": {**roster.get("counts", {}), "definitions": len(definitions)}}
    return result


def engine_identity(engine: Path) -> dict:
    """Which engine build this observer serves, from its install layout only."""
    installed = engine.parent.parent.name == "versions"
    result = {"layout": "installed" if installed else "source",
              "version": identifier(engine.parent.name, LOCAL_NAME) if installed else "source-checkout"}
    try:
        raw = bounded_bytes(engine.parent / "install-manifest.json", MAX_REGISTRY)
        result["manifestSha256"] = hashlib.sha256(raw).hexdigest()[:16]
    except (OSError, ValueError):
        pass
    return result


@dataclass
class Cursor:
    inode: tuple[int, int]
    offset: int = 0
    pending: bytes = b""
    discarding: bool = False
    boundary: bytes = b""
    mtime: int = -1
    baseline: int = 0

    def restart(self, info: os.stat_result, issues: Counter) -> None:
        self.offset = max(0, info.st_size - TAIL_BYTES)
        self.pending = b""
        self.discarding = self.offset > 0
        self.boundary = b""
        if self.discarding:
            issues["older_history_truncated"] += 1

    def lines(self, path: Path, info: os.stat_result, allowance: int,
              issues: Counter) -> tuple[list[tuple[int, bytes]], int]:
        if info.st_size == self.offset and info.st_mtime_ns == self.mtime:
            return [], 0
        current = checked_stat(path, directory=False)
        if not os.path.samestat(info, current):
            raise OSError("changed file")
        with open_checked(path, current) as stream:
            if info.st_size < self.offset or (
                self.boundary and (
                    stream.seek(self.offset - len(self.boundary)) >= 0
                    and stream.read(len(self.boundary)) != self.boundary
                )
            ):
                issues["log_reset"] += 1
                self.restart(info, issues)
            stream.seek(self.offset)
            payload = stream.read(min(allowance, max(0, info.st_size - self.offset)))
        if not payload:
            return [], 0
        origin = self.offset - len(self.pending)
        buffer = self.pending + payload
        self.offset += len(payload)
        self.mtime = info.st_mtime_ns
        self.boundary = (self.boundary + payload)[-24:]
        self.pending = b""
        complete = buffer.split(b"\n")
        final = complete.pop()
        lines = []
        for next_line in complete:
            if self.discarding:
                self.discarding = False
            elif len(next_line) > MAX_LINE:
                issues["oversized_event"] += 1
            elif next_line:
                lines.append((origin, next_line))
            origin += len(next_line) + 1
        if not self.discarding:
            if len(final) > MAX_LINE:
                issues["oversized_event"] += 1
                self.discarding = True
            else:
                self.pending = final
        return lines, len(payload)


def load_event(raw: bytes, issues: Counter) -> dict | None:
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError):
        issues["malformed_event"] += 1
        return None
    if isinstance(value, dict):
        return value
    issues["malformed_event"] += 1
    return None


def legacy_event(value: dict, family: str, stem: str) -> dict:
    safe = {"session": re.sub(r"[^A-Za-z0-9_.-]", "_", stem)[:80], "family": family}
    stamp = timestamp(value.get("ts"))
    if stamp:
        safe["ts"] = stamp
    elapsed = duration(value.get("duration_seconds"))
    if elapsed is not None:
        safe["duration_seconds"] = elapsed
    for key in ("kind", "action", "tool", "status", "risk", "skill"):
        item = identifier(value.get(key), LOCAL_NAME)
        if item:
            safe[key] = item
    verdict = value.get("verdict")
    safe["verdict"] = verdict.upper() if isinstance(verdict, str) and verdict.upper() in ALLOWED_STATUS else "UNKNOWN"
    return safe


def read_events(workspace: Path, max_events: int = MAX_EVENTS) -> dict:
    root = local_path(workspace) / ".agents" / "evidence"
    result = deque(maxlen=min(max(1, max_events), MAX_EVENTS))
    issues: Counter = Counter()
    for family in FAMILIES:
        for _, path, info in reversed(list_candidates(root / family, ".jsonl", issues)):
            reader = Cursor((info.st_dev, info.st_ino))
            reader.restart(info, issues)
            try:
                lines, _ = reader.lines(path, info, TAIL_BYTES, issues)
            except OSError:
                issues["read_error"] += 1
                continue
            for _, raw in lines:
                value = load_event(raw, issues)
                if value is not None:
                    row = legacy_event(value, family, path.stem)
                    if not identifier(row["session"], LOCAL_NAME):
                        row["session"] = "unavailable"
                    result.append(row)
    return {"mode": "recorded", "events": sorted(result, key=lambda e: e.get("ts", "")),
            "issues": sorted(issues), "limit": MAX_EVENTS}


def workspace_digest(workspace: Path) -> str:
    name = str(workspace).replace("\\", "/").rstrip("/")
    if os.name == "nt":
        name = name.lower()
    return hashlib.sha256(name.encode("utf-8")).hexdigest()[:24]


@dataclass(frozen=True)
class Project:
    root: Path
    id: str
    label: str


def find_projects(eos_home: Path, explicit: list[Path], issues: Counter) -> list[Project]:
    projects = {}
    if len(explicit) > MAX_PROJECTS:
        issues["project_limit"] += 1
    roots = [(root, None) for root in explicit[:MAX_PROJECTS]]
    try:
        registry = json.loads(bounded_bytes(eos_home / "workspaces.json", MAX_REGISTRY).decode("utf-8-sig"))
        registered = registry.get("workspaces", []) if isinstance(registry, dict) else []
        if isinstance(registered, list):
            if len(registered) > MAX_PROJECTS:
                issues["project_limit"] += 1
            for entry in registered[:MAX_PROJECTS]:
                if (isinstance(entry, dict) and isinstance(entry.get("path"), str)
                        and Path(entry["path"]).is_absolute() and not entry.get("missing")):
                    roots.append((Path(entry["path"]), entry.get("name")))
    except FileNotFoundError:
        pass
    except (OSError, ValueError, RecursionError):
        issues["workspace_registry_unavailable"] += 1
    for raw_path, label in roots:
        if len(projects) >= MAX_PROJECTS:
            issues["project_limit"] += 1
            break
        try:
            path = local_path(raw_path)
            checked_stat(path, directory=True)
        except (OSError, ValueError):
            issues["workspace_unavailable"] += 1
            continue
        project_id = workspace_digest(path)
        safe_label = project_label(label) or project_label(path.name)
        projects.setdefault(project_id, Project(path, project_id, safe_label or f"Project {len(projects) + 1}"))
    return list(projects.values())


def project_label(value: object) -> str | None:
    if (isinstance(value, str) and 1 <= len(value) <= 80 and not CREDENTIAL.search(value)
            and all(char.isalnum() or char in " ._-()" for char in value)):
        return value
    return None


def event_digest(*pieces: str) -> str:
    return hashlib.sha256("\0".join(pieces).encode("utf-8")).hexdigest()[:24]


def graphify_observation(project: Project, now: datetime) -> dict | None:
    """Project-scoped observation of Graphify's own completed build stamp."""
    folder = project.root / "graphify-out"
    try:
        graph = checked_stat(folder / "graph.json", directory=False)
        raw = bounded_bytes(folder / ".graphify_build_state.json", MAX_GRAPH_BUILD_STATE)
        build = json.loads(raw.decode("utf-8"))
        if not isinstance(build, dict) or type(build.get("graph_mtime_ns")) is not int or type(build.get("graph_size")) is not int:
            return None
        if graph.st_size <= 0 or build["graph_size"] != graph.st_size or build["graph_mtime_ns"] != graph.st_mtime_ns:
            return None
        source = build.get("scan_root")
        if not isinstance(source, str) or not Path(source).is_absolute() or local_path(Path(source)) != project.root:
            return None
        stamp = datetime.fromtimestamp(graph.st_mtime, timezone.utc)
        if stamp > now + timedelta(seconds=5):
            return None
    except (OSError, UnicodeError, ValueError, OverflowError, RecursionError):
        return None
    receipt = event_digest(project.id, str(graph.st_mtime_ns), str(graph.st_size))
    return {"id": receipt, "project": project.id, "host": "graphify", "kind": "graph.reported",
            "family": "graph", "status": "OBSERVED", "source": "graphify-build-state",
            "mechanism": "graphify-build", "ts": timestamp(stamp.isoformat()), "evidence": f"project:{receipt}"}


_JSON_CACHE: dict = {}


def read_small_json(path: Path) -> dict | None:
    """Bounded read, cached by (mtime, size) so unchanged ledgers are not re-parsed every refresh."""
    try:
        info = checked_stat(path, directory=False)
        key = (info.st_mtime_ns, info.st_ctime_ns, info.st_size)
        cached = _JSON_CACHE.get(path)
        if cached and cached[0] == key:
            return cached[1]
        value = json.loads(bounded_bytes(path, MAX_LEDGER_BYTES).decode("utf-8-sig"))
    except (OSError, ValueError, RecursionError, UnicodeError):
        return None
    value = value if isinstance(value, dict) else None
    if len(_JSON_CACHE) > 1024:
        _JSON_CACHE.clear()
    _JSON_CACHE[path] = (key, value)
    return value


def read_artifact(path: Path) -> tuple[str | None, dict | None]:
    """Digest and parsed JSON from one read of the same bytes (no second read to race against)."""
    try:
        raw = bounded_bytes(path, MAX_LEDGER_BYTES)
        value = json.loads(raw.decode("utf-8-sig"))
    except (OSError, ValueError, RecursionError, UnicodeError):
        return None, None
    return hashlib.sha256(raw).hexdigest(), value if isinstance(value, dict) else None


def word(value: object) -> str | None:
    item = identifier(value, LOCAL_NAME)
    return item.lower() if item else None


def child_dirs(folder: Path, limit: int) -> list[Path]:
    return [path for _, path, _ in list_candidates(folder, "", Counter(), directories=True)[:limit]]


def child_files(folder: Path, prefix: str, limit: int) -> list[tuple[Path, os.stat_result]]:
    found = [(path, info) for _, path, info in list_candidates(folder, ".json", Counter())
             if path.name.startswith(prefix)]
    return found[:limit]


def summarize_records(folder: Path, kind: str, prefix: str, cache: dict, digests: dict | None = None) -> dict | None:
    """Verdict counts of recorded gate or promotion artifacts. NEXUS does not re-verify them."""
    projects = child_dirs(folder, 16)
    if not projects:
        return None
    verdicts: Counter = Counter()
    latest: dict | None = None
    total = 0
    for project in projects:
        for path, info in child_files(project, prefix, MAX_LEDGER_FILES):
            key = (info.st_mtime_ns, info.st_ctime_ns, info.st_size)
            summary = cache.get(path)
            if not summary or summary[0] != key:
                sha, value = read_artifact(path)
                row = None
                if value and value.get("kind") == kind:
                    row = {"sha": sha, "verdict": word(value.get("verdict")) or ("recorded" if kind == "promotion" else "unknown"),
                           "ts": timestamp(value.get("created_at")),
                           "suite": word(value.get("suite")) or word(value.get("label"))}
                summary = cache[path] = (key, row)
            row = summary[1]
            if row is None:
                continue
            total += 1
            if digests is not None and row.get("sha"):
                digests[row["sha"]] = row["verdict"].upper()
            verdicts[row["verdict"].upper()] += 1
            if latest is None or (row["ts"] or "") > (latest["ts"] or ""):
                latest = row
    if len(cache) > 512:
        cache.clear()
    return {"total": total, "verdicts": dict(verdicts), "latest": latest, "recordedOnly": True}


def project_ledger(project: Project, cache: dict, digests: dict | None = None) -> dict:
    """Bounded structural summary of a workspace's own records. No free text leaves this function."""
    root = project.root
    agents = root / ".agents"
    ledger: dict = {"hub": "UNKNOWN", "strict": "UNREGISTERED", "objectives": None, "review": None,
                    "gates": None, "promotions": None,
                    "recovery": {"baselines": None, "latest": None, "attempts": None}}
    profiles_path = agents / "registry" / "PROJECT_PROFILES.json"
    try:
        checked_stat(profiles_path, directory=False)
        present = True
    except OSError:
        present = False
    if present:
        document = read_small_json(profiles_path)
        profiles = document.get("profiles") if document else None
        if not isinstance(profiles, list):
            ledger["hub"] = ledger["strict"] = "UNKNOWN"
        else:
            ledger["hub"] = "YES"
            for profile in profiles[:MAX_REGISTRY_ITEMS]:
                if not isinstance(profile, dict) or not isinstance(profile.get("path"), str):
                    continue
                try:
                    same = local_path(root / profile["path"]) == root
                except (OSError, ValueError):
                    continue
                if same:
                    risk = str(profile.get("risk") or "").lower()
                    ledger["hub"] = "NO"
                    ledger["strict"] = ("STRICT" if risk == "strict" or (risk != "normal" and profile.get("invariants"))
                                        else "NORMAL")
                    break
    else:
        ledger["hub"] = "NO"

    work = child_dirs(agents / "evidence" / "work", 16)
    if work:
        counts: Counter = Counter()
        current = None
        for folder in work:
            objective = read_small_json(folder / "objective.json")
            if not objective or objective.get("kind") != "objective":
                continue
            state = read_small_json(folder / "state.json") or {}
            status = word(objective.get("status")) or "unknown"
            flow = word(state.get("status"))
            if status == "open" and isinstance(objective.get("blocked"), dict):
                flow = "blocked"  # a recorded real blocker is reported as such, not as progress
            items = objective.get("items") if isinstance(objective.get("items"), list) else []
            done = sum(1 for item in items[:96] if isinstance(item, dict) and item.get("done") is True)
            counts["total"] += 1
            if status == "open":
                counts["open"] += 1
                if done > 0 or flow == "in_progress":
                    counts["inProgress"] += 1
                if current is None:
                    current = {"items": min(len(items), 96), "done": done, "workState": flow or "unknown"}
                    gate = read_small_json(folder / "gate.json") or {}
                    delegation = gate.get("delegation") if isinstance(gate.get("delegation"), dict) else {}
                    if gate:
                        # Facts the completion gate recorded; absent keys stay absent, nothing is invented.
                        current["gate"] = {
                            "stalls": int(gate.get("stalls") or 0) if str(gate.get("stalls") or 0).isdigit() else 0,
                            "tests": word(gate.get("tests")) or "unknown",
                            "specialist": word(delegation.get("specialist")) or "",
                            "reason": word(delegation.get("class")) or "",
                            "delegation": ("ran" if delegation.get("ran") is True else "requested") if delegation else "",
                            "tried": [word(x) for x in (gate.get("tried") or [])[:6] if word(x)],
                            "ended": bool(gate.get("ended")),
                        }
                    if isinstance(objective.get("blocked"), dict):
                        current["blocker"] = word(str(objective["blocked"].get("reason", ""))[:60]) or "recorded"
            elif status in ("done", "closed", "completed"):
                counts["completed"] += 1
            elif status == "abandoned":
                counts["abandoned"] += 1
            if flow == "blocked":
                counts["blocked"] += 1
        ledger["objectives"] = {key: counts.get(key, 0) for key in
                                ("total", "open", "inProgress", "blocked", "completed", "abandoned")}
        ledger["objectives"]["current"] = current
        ledger["objectives"]["integrity"] = "UNVERIFIED"

    decisions = child_dirs(agents / "evidence" / "decisions", 8)
    if decisions:
        states: Counter = Counter()
        for folder in decisions:
            for path, _ in child_files(folder, "edr-", MAX_LEDGER_FILES):
                record = read_small_json(path)
                state = word(record.get("state")) if record else None
                if state:
                    states[state] += 1
        ledger["review"] = {"states": dict(states), "total": sum(states.values())}

    ledger["gates"] = summarize_records(agents / "evidence" / "gates", "quality_gate", "gate-", cache, digests)
    ledger["promotions"] = summarize_records(agents / "evidence" / "promotions", "promotion", "promo-", cache)
    backups = agents / "backups"
    baselines = sorted(path.name for path in child_dirs(backups, 32)
                       if path.name.startswith("baseline_") and word(path.name))
    attempts = list_candidates(agents / "evidence" / "recovery", ".json", Counter())
    ledger["recovery"] = {"baselines": len(baselines) if backups.is_dir() else None,
                          "latest": baselines[-1] if baselines else None,
                          "attempts": len(attempts) if (agents / "evidence" / "recovery").is_dir() else None}
    return ledger


def new_stats() -> dict:
    return {"skills": {}, "agents": {}, "tools": {"completed": 0, "failed": 0, "denied": 0, "names": set()},
            "servers": {}, "gates": {}, "security": Counter(), "model": None, "provider": None,
            "events": 0, "discipline": None, "promotions": 0, "rollbacks": 0}


def bounded_put(table: dict, key: str, value: dict, limit: int) -> None:
    table[key] = value
    while len(table) > limit:
        oldest = min(table, key=lambda name: table[name].get("ts") or "")
        del table[oldest]


def update_stats(stats: dict, event: dict) -> None:
    """Fold one authenticated host event into a session's bounded lifecycle accumulator."""
    kind, family, status, stamp = event["kind"], event["family"], event["status"], event.get("ts") or ""
    stats["events"] += 1
    if family == "skill":
        name = event["skill"]
        previous = stats["skills"].get(name)
        if previous is not None and stamp < (previous.get("ts") or ""):
            return
        row = {"id": name, "state": status, "ts": stamp, "host": event["host"], "evidence": event["evidence"]}
        for key in ("task", "mechanism", "version"):
            if key in event:
                row[key] = event[key]
        carried = previous or {}
        if kind == "skill.selected":
            row["selected"] = {"ts": stamp, "reason": event.get("reason"), "task": event.get("task"),
                               "evidence": event["evidence"]}
        elif "selected" in carried:
            row["selected"] = carried["selected"]
        if kind in ("skill.loaded", "skill.used", "skill.completed"):
            row["loaded"] = {"ts": stamp, "mechanism": event.get("mechanism"), "evidence": event["evidence"]}
        elif "loaded" in carried:
            row["loaded"] = carried["loaded"]
        if status in ("REJECTED", "FAILED", "UNAVAILABLE"):
            row["failure"] = event.get("reason") or "not-reported"
        bounded_put(stats["skills"], name, row, MAX_NAMES)
    elif family == "agent":
        name = event["agent"]
        previous = stats["agents"].get(name)
        if previous is not None and stamp < (previous.get("ts") or ""):
            return
        state = {"agent.selected": "SELECTED", "agent.started": "STARTED", "agent.completed": "COMPLETED",
                 "agent.failed": "FAILED", "agent.denied": "DENIED", "agent.stopped": "STOPPED"}.get(kind, status)
        row = {"id": name, "state": state, "ts": stamp, "evidence": event["evidence"]}
        if event.get("parent"):
            row["parent"] = event["parent"]
        if state in ("FAILED", "DENIED"):
            row["failure"] = event.get("reason") or "not-reported"
        bounded_put(stats["agents"], name, row, MAX_NAMES)
    elif family == "tool":
        tools = stats["tools"]
        if kind == "tool.completed":
            tools["completed"] += 1
        elif kind == "tool.failed":
            tools["failed"] += 1
        elif kind == "tool.denied":
            tools["denied"] += 1
        if event.get("tool") and len(tools["names"]) < MAX_NAMES:
            tools["names"].add(event["tool"])
    elif family == "mcp":
        server = event.get("server")
        if server and (server in stats["servers"] or len(stats["servers"]) < MAX_NAMES):
            stats["servers"][server] = event.get("connection_status", "reported")
        if event.get("tool") and len(stats["tools"]["names"]) < MAX_NAMES:
            stats["tools"]["names"].add(event["tool"])
    elif family == "gate":
        key = event.get("correlation") or event.get("artifact_sha256") or event["id"]
        previous = stats["gates"].get(key)
        # A start never replaces a terminal result, and an older receipt never replaces a newer one.
        if previous and (stamp < previous["ts"] or (status == "RUNNING" and previous["status"] != "RUNNING")):
            return
        if len(stats["gates"]) >= MAX_NAMES and key not in stats["gates"]:
            stats["gates"].pop(next(iter(stats["gates"])))
        stats["gates"][key] = {"status": status if status in ("PASS", "FAIL", "BLOCKED", "RUNNING") else "UNVERIFIED",
                               "ts": stamp, "digest": event.get("artifact_sha256")}
    elif family == "security":
        stats["security"][status] += 1
    elif family == "model":
        stats["model"] = event.get("model") or stats["model"]
        stats["provider"] = event.get("provider") or stats["provider"]
    elif family == "discipline":
        stats["discipline"] = {"state": status, "version": event.get("version"),
                               "content_sha256": event.get("content_sha256"), "ts": stamp,
                               "mechanism": event.get("mechanism"), "evidence": event["evidence"]}
    elif kind == "promotion.recorded":
        stats["promotions"] += 1
    elif kind == "rollback.recorded":
        stats["rollbacks"] += 1
    owner = event.get("agent")
    if owner and family in ("tool", "mcp"):
        row = stats["agents"].get(owner)
        if row and row["state"] == "STARTED":
            row["state"] = "RUNNING"


PINNED = {"SELECTED": 0, "RECOMMENDED": 0, "IN_USE": 1, "LOADED": 2}


def gate_matches(digest: object, known: dict) -> bool:
    """True when the digest names an on-disk gate artifact of this workspace whose own verdict is PASS.

    Only the newest MAX_LEDGER_FILES artifacts per gate project folder are indexed, so a PASS whose
    artifact is older than that window is reported UNVERIFIED rather than PASS.
    """
    return isinstance(digest, str) and known.get(digest.lower()) == "PASS"


def gate_state(row: dict, known: dict) -> str:
    if row["status"] == "PASS":
        return "PASS" if gate_matches(row.get("digest"), known) else "UNVERIFIED"
    return row["status"]


def export_stats(stats: dict, known: dict | None = None) -> dict:
    known = known or {}
    skills = sorted(stats["skills"].values(), key=lambda row: (PINNED.get(row["state"], 9), row["id"]))
    agents = sorted(stats["agents"].values(), key=lambda row: row["id"])
    tools = stats["tools"]
    return {
        "events": stats["events"],
        "skills": skills[:MAX_SKILL_ROWS], "skillCounts": dict(Counter(row["state"] for row in skills)),
        "skillTotal": len(skills),
        "skillTally": {"selected": sum(1 for row in skills if "selected" in row),
                       "loaded": sum(1 for row in skills if "loaded" in row),
                       "used": sum(1 for row in skills if row["state"] in ("IN_USE", "COMPLETED")),
                       "completed": sum(1 for row in skills if row["state"] == "COMPLETED")},
        "agents": agents[:MAX_AGENT_ROWS], "agentCounts": dict(Counter(row["state"] for row in agents)),
        "tools": {"completed": tools["completed"], "failed": tools["failed"], "denied": tools["denied"],
                  "names": len(tools["names"])},
        "servers": dict(Counter(stats["servers"].values())), "serverCount": len(stats["servers"]),
        "gates": dict(Counter(gate_state(row, known) for row in stats["gates"].values())), "security": dict(stats["security"]),
        "model": stats["model"], "provider": stats["provider"], "discipline": stats["discipline"],
        "promotions": stats["promotions"], "rollbacks": stats["rollbacks"],
    }


def typed_event(value: dict, issues: Counter) -> dict | None:
    kind = value.get("kind")
    stamp = timestamp(value.get("ts"))
    host = identifier(value.get("host"), LOCAL_NAME)
    if type(value.get("schema")) is not int or value.get("schema") != 1 or not stamp or not host:
        issues["invalid_host_event"] += 1
        return None
    if not isinstance(kind, str) or kind not in EVENT_STATES:
        issues["unsupported_host_event"] += 1
        return None
    family = kind.partition(".")[0]
    result = {"kind": kind, "ts": stamp, "host": host, "family": family,
              "status": EVENT_STATES[kind], "source": "host"}
    for key in ("agent", "parent", "skill", "tool", "provider", "model", "server", "query", "task",
                "correlation", "mechanism", "version"):
        field_pattern = IDENTIFIER if key == "model" else LOCAL_NAME
        name = identifier(value.get(key), field_pattern)
        if name and key == "model" and re.match(r"^[A-Za-z]:/", name):
            name = None
        if name:
            result[key] = name
    required = {"agent": "agent", "skill": "skill", "tool": "tool"}.get(family)
    if required and required not in result:
        issues["invalid_host_event"] += 1
        return None
    if kind in ("discipline.injected", "discipline.context_emitted"):
        content = value.get("content_sha256")
        if (not isinstance(content, str) or not re.fullmatch(r"[0-9a-f]{64}", content)
                or not re.fullmatch(r"revision-[1-9][0-9]{0,3}", result.get("version", ""))
                or (host, result.get("mechanism")) not in {
                    ("opencode", "opencode-system-context"), ("claude", "native-session-context"),
                    ("codex", "native-session-context"), ("claude", "native-prompt-context"),
                    ("codex", "native-prompt-context")}):
            issues["invalid_host_event"] += 1
            return None
        result["content_sha256"] = content
        # A stdout hook proves emission only, including journals written by older builds.
        if result.get("mechanism") in ("native-session-context", "native-prompt-context"):
            result["status"] = "CONTEXT_EMITTED"
    reason = value.get("reason")
    if kind == "skill.selected" and reason in ("routing-map", "explicit-request", "project-preference",
                                               "shared-methodology", "skill-index-ranking"):
        result["reason"] = reason
    elif kind in REASON_KINDS:
        token = value.get("reason")
        if isinstance(token, str) and REASON.fullmatch(token) and not CREDENTIAL.search(token):
            result["reason"] = token
    severity = value.get("severity")
    if isinstance(severity, str) and severity.upper() in {"INFO", "LOW", "MEDIUM", "HIGH", "CRITICAL"}:
        result["severity"] = severity.upper()
    elapsed = duration(value.get("duration_seconds"))
    if elapsed is not None:
        result["duration_seconds"] = elapsed
    if family == "tool":
        for key in ("input_bytes", "output_bytes", "argument_count"):
            count = value.get(key)
            if type(count) is int and 0 <= count <= 100_000_000:
                result[key] = count
    if kind == "gate.verified":
        verdict = value.get("verdict")
        artifact = value.get("artifact_sha256")
        has_digest = isinstance(artifact, str) and re.fullmatch(r"[0-9a-fA-F]{64}", artifact)
        if has_digest:
            result["artifact_sha256"] = artifact.lower()
        if isinstance(verdict, str) and (verdict in {"FAIL", "BLOCKED"} or verdict == "PASS" and has_digest):
            result["status"] = verdict
            result["verdict"] = verdict
    if kind == "evidence.recorded":
        artifact = value.get("artifact_sha256")
        if isinstance(artifact, str) and re.fullmatch(r"[0-9a-fA-F]{64}", artifact):
            result["artifact_sha256"] = artifact.lower()
    if family == "security":
        result["verdict"] = result["status"]
    if family == "mcp" and value.get("connection_status") in ("connected", "pending", "disabled", "failed", "needs_auth"):
        result["connection_status"] = value["connection_status"]
    if family == "model":
        for key in ("input_tokens", "output_tokens"):
            count = value.get(key)
            if type(count) is int and 0 <= count <= 100_000_000:
                result[key] = count
        cost = value.get("cost")
        if type(cost) in (int, float) and 0 <= cost <= 1_000_000 and math.isfinite(cost):
            result["cost"] = cost
            currency = value.get("currency")
            if isinstance(currency, str) and re.fullmatch(r"[A-Z]{3}", currency):
                result["currency"] = currency
    if kind == "telemetry.loss":
        count = value.get("lost")
        issues["producer_loss"] += count if type(count) is int and 0 < count <= 1_000_000 else 1
    return result


@dataclass
class Observer:
    engine: Path
    eos_home: Path
    explicit: list[Path]
    files: dict[Path, Cursor] = field(default_factory=dict)
    issues: Counter = field(default_factory=Counter)
    events: list = field(default_factory=list)
    seen: OrderedDict = field(default_factory=OrderedDict)
    sessions: OrderedDict = field(default_factory=OrderedDict)
    projects: list[Project] = field(default_factory=list)
    registry: dict = field(default_factory=dict)
    metadata_issues: Counter = field(default_factory=Counter)
    graphify: dict = field(default_factory=dict)
    live_receipts: dict = field(default_factory=dict)
    refreshed: float = -math.inf
    sequence: int = 0
    stats: dict = field(default_factory=dict)
    ledgers: dict = field(default_factory=dict)
    ledger_cache: dict = field(default_factory=dict)
    home_gates: dict | None = None
    gate_digests: dict = field(default_factory=dict)
    identity: dict = field(default_factory=dict)
    totals: Counter = field(default_factory=Counter)

    def scan(self, now: datetime | None = None) -> dict:
        now = now or utc_now()
        future_limit = timestamp((now + timedelta(seconds=5)).isoformat())
        transient: Counter = Counter()
        monotonic_now = time.monotonic()
        if monotonic_now - self.refreshed >= 5:
            self.metadata_issues = Counter()
            self.projects = find_projects(self.eos_home, self.explicit, self.metadata_issues)
            self.registry = read_registry(self.engine, [project.root for project in self.projects])
            self.graphify = {project.id: observation for project in self.projects
                             if (observation := graphify_observation(project, now)) is not None}
            self.gate_digests = {project.id: {} for project in self.projects}
            self.ledgers = {project.id: project_ledger(project, self.ledger_cache, self.gate_digests[project.id])
                            for project in self.projects}
            self.home_gates = summarize_records(self.eos_home / "evidence" / "gates", "quality_gate", "gate-",
                                                self.ledger_cache)
            self.identity = engine_identity(self.engine)
            self.refreshed = monotonic_now
        if not self.projects:
            transient["no_projects"] += 1
        paths = set()
        pending_files = 0
        for project in self.projects:
            dirs = [("host", self.eos_home / "evidence" / "nexus" / project.id)]
            dirs.extend((family, project.root / ".agents" / "evidence" / family) for family in FAMILIES)
            for source, folder in dirs:
                allowance = POLL_BYTES if source == "host" else TAIL_BYTES
                candidates = list_candidates(folder, ".jsonl", transient)
                for _, path, info in candidates:
                    paths.add(path)
                    if not allowance:
                        if path not in self.files or info.st_size != self.files[path].offset:
                            transient["poll_budget"] += 1
                            pending_files += 1
                        continue
                    cursor = self.files.get(path)
                    inode = (info.st_dev, info.st_ino)
                    if cursor is None or cursor.inode != inode:
                        if cursor is not None:
                            self.issues["log_reset"] += 1
                        cursor = self.files[path] = Cursor(inode)
                        cursor.restart(info, self.issues)
                        cursor.baseline = info.st_size
                    try:
                        lines, read = cursor.lines(path, info, min(TAIL_BYTES, allowance), self.issues)
                    except OSError:
                        transient["read_error"] += 1
                        continue
                    allowance -= read
                    if cursor.offset < info.st_size or cursor.pending:
                        pending_files += 1
                    for offset, raw in lines:
                        self.ingest(project.id, path, source, cursor, offset, raw, future_limit)
        self.files = {path: self.files[path] for path in paths if path in self.files}
        current_projects = {project.id for project in self.projects}
        sessions = [self.session_status(row, now) for row in self.sessions.values() if row["project"] in current_projects]
        modes = {row["project"] for row in sessions if row["mode"] == "live"}
        live_ids = {row["id"] for row in sessions if row["mode"] == "live"}
        history = {row[2]["id"]: row for row in sorted(self.events) if row[2]["project"] in current_projects}
        recent_live = sorted(row for session in live_ids for row in self.live_receipts.get(session, {}).values())
        pinned = {row[2]["id"]: row for row in recent_live[-MAX_EVENTS // 2:]}
        remaining = [row for key, row in history.items() if key not in pinned]
        displayed = sorted(list(pinned.values()) + remaining[-(MAX_EVENTS - len(pinned)):])
        historical = {row["project"] for row in sessions}
        for row in sorted(sessions, key=lambda item: item["lastSeen"] or "", reverse=True)[:MAX_DETAIL_SESSIONS]:
            if row["id"] in self.stats:
                row["stats"] = export_stats(self.stats[row["id"]],
                                            self.gate_digests.get(row["project"], {}))
        projects = [{"id": project.id, "label": project.label,
                     "mode": "live" if project.id in modes else ("stale" if project.id in historical else "disconnected"),
                     "graphify": self.graphify.get(project.id), "ledger": self.ledgers.get(project.id)}
                    for project in self.projects]
        combined = self.issues + self.metadata_issues + transient
        rejected = {key: combined[key] for key in ("malformed_event", "oversized_event", "invalid_host_event",
                                                   "unsupported_host_event", "future_event") if combined[key]}
        dropped = {key: combined[key] for key in ("producer_loss", "history_window_full", "older_history_truncated",
                                                  "poll_budget", "session_limit") if combined[key]}
        stream = {"processed": self.totals["processed"], "live": self.totals["live"],
                  "historical": self.totals["historical"], "pendingFiles": pending_files,
                  "rejected": rejected, "dropped": dropped}
        return {"schema": 1, "type": "snapshot", "mode": ("live" if modes else ("stale" if historical else "disconnected")),
                "timestamp": timestamp(now.isoformat()), "registries": self.registry, "projects": projects,
                "sessions": sessions, "engine": self.identity, "stream": stream, "homeGates": self.home_gates,
                "events": [self.present(event) for _, _, event in displayed],
                "issues": sorted(combined), "issueCounts": dict(combined), "limit": MAX_EVENTS}

    def ingest(self, project: str, path: Path, source: str, cursor: Cursor, offset: int, raw: bytes,
               future_limit: str) -> None:
        value = load_event(raw, self.issues)
        if value is None:
            return
        if source == "host":
            event = typed_event(value, self.issues)
            if not event:
                return
        else:
            event = legacy_event(value, source, path.stem)
            verdict = event["verdict"]
            # Legacy permission receipts may show a denial. A legacy skill
            # "USED" receipt can come from a pre-execution permission request.
            event["status"] = verdict if source == "tools" and verdict in {"ALLOW", "NO_OBJECTION", "ASK", "DENY", "BLOCKED", "ERROR"} else "UNKNOWN"
            event["verdict"] = event["status"]
            event["host"] = "opencode"
            event["source"] = "recorded"
        if event.get("ts", "") > future_limit:
            self.issues["future_event"] += 1
            if source == "host":
                return
            event.pop("ts", None)
        host = event["host"]
        session = event_digest(project, host, path.stem)
        reported_id = identifier(value.get("id"), LOCAL_NAME) if source == "host" else None
        signature = reported_id or event_digest(str(cursor.inode), str(offset), raw.hex())
        event_id = event_digest(project, session, source, signature)
        if event_id in self.seen:
            return
        self.seen[event_id] = None
        while len(self.seen) > MAX_EVENTS * 4:
            self.seen.popitem(last=False)
        self.sequence += 1
        event.update(id=event_id, project=project, session=session, sequence=self.sequence,
                     evidence=f"{source}:{event_id}")
        if source == "host":
            self.totals["processed"] += 1
            self.totals["historical" if offset < cursor.baseline else "live"] += 1
            update_stats(self.stats.setdefault(session, new_stats()), event)
        entry = (event.get("ts", ""), self.sequence, event)
        if source == "host" and event["family"] != "session":
            recent = self.live_receipts.setdefault(session, OrderedDict())
            subject = (event['family'], event.get('correlation') or event.get('tool') or event.get('agent') or event.get('skill') or '')
            if subject not in recent or entry > recent[subject]:
                recent[subject] = entry
                recent.move_to_end(subject)
            if len(recent) > 24:
                recent.popitem(last=False)
        if len(self.events) == MAX_EVENTS:
            heapq.heappushpop(self.events, entry)
            self.issues["history_window_full"] = 1
        else:
            heapq.heappush(self.events, entry)
        session_state = self.sessions.setdefault(session, {"id": session, "project": project, "host": host,
                                                            "lastSeen": None, "lifecycleAt": None,
                                                            "lifecycleKind": None, "activeAt": None})
        stamp = event.get("ts")
        if stamp and (not session_state["lastSeen"] or stamp > session_state["lastSeen"]):
            session_state["lastSeen"] = stamp
        if source == "host" and stamp and event["family"] in ("session", "tool", "agent") and (
            not session_state["activeAt"] or stamp > session_state["activeAt"]
        ):
            session_state["activeAt"] = stamp
        if source == "host" and event["family"] == "session" and (
            not session_state["lifecycleAt"] or stamp >= session_state["lifecycleAt"]
        ):
            session_state["lifecycleAt"] = stamp
            session_state["lifecycleKind"] = event["kind"]
        self.sessions.move_to_end(session)
        while len(self.sessions) > MAX_SESSIONS:
            removed, _ = self.sessions.popitem(last=False)
            self.live_receipts.pop(removed, None)
            self.stats.pop(removed, None)
            self.issues["session_limit"] += 1

    def present(self, event: dict) -> dict:
        """A PASS receipt is shown as verified only when its digest matches an on-disk gate artifact."""
        if event.get("kind") == "gate.verified" and event.get("status") == "PASS":
            if not gate_matches(event.get("artifact_sha256"), self.gate_digests.get(event["project"], {})):
                return {**event, "status": UNVERIFIED_PASS, "verdict": UNVERIFIED_PASS}
        return event

    @staticmethod
    def session_status(state: dict, now: datetime) -> dict:
        # Hosts send no heartbeat, so a working session proves itself with its tool and agent events.
        active = state["lifecycleKind"] in {"session.started", "session.heartbeat", "session.resumed"}
        seen = state["lifecycleAt"]
        latest = state.get("activeAt")
        if latest and seen and state["lifecycleKind"] != "session.ended" and latest > seen:
            active, seen = True, latest
        mode = "stale"
        if active and seen:
            age = now - datetime.fromisoformat(seen.replace("Z", "+00:00"))
            if -timedelta(seconds=5) <= age <= timedelta(seconds=LIVE_SECONDS):
                mode = "live"
        elif state["lifecycleKind"] == "session.ended":
            mode = "disconnected"
        return {"id": state["id"], "project": state["project"], "host": state["host"],
                "lastSeen": state["lastSeen"], "mode": mode}


def write_message(stream: BinaryIO, payload: dict) -> None:
    stream.write(json.dumps(payload, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode("ascii") + b"\n")
    stream.flush()


def fit_snapshot(result: dict) -> dict:
    """Soft cap: keep the serialized snapshot well under the desktop's line limit.

    The largest contributor is shed first (a session's stats rows or the oldest half of the events),
    so oversized stats cannot push out unrelated events. The cap is approximate, not a hard guarantee.
    """
    def size(value: object) -> int:
        return len(json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":")))
    if size(result) <= MAX_SNAPSHOT:
        return result
    result = {**result, "events": list(result["events"]), "sessions": [dict(row) for row in result["sessions"]],
              "issues": sorted(set(result.get("issues", [])) | {"snapshot_truncated"})}
    result["issueCounts"] = {**result.get("issueCounts", {}), "snapshot_truncated": 1}
    while size(result) > MAX_SNAPSHOT:
        stats = [(size(row["stats"]), row) for row in result["sessions"] if "stats" in row]
        biggest = max(stats, key=lambda item: item[0], default=None)
        if biggest and (not result["events"] or biggest[0] >= size(result["events"])):
            biggest[1].pop("stats")
        elif result["events"]:
            del result["events"][: max(1, len(result["events"]) // 2)]
        else:
            break
    return result


def observe_stdio(observer: Observer, incoming: BinaryIO, outgoing: BinaryIO, interval: float) -> int:
    raw = incoming.readline(1024)
    try:
        hello = json.loads(raw)
        token = hello.get("token") if isinstance(hello, dict) and hello.get("type") == "hello" else None
        if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{64}", token):
            return 2
        proof = hmac.new(bytes.fromhex(token), HELLO_CONTEXT, hashlib.sha256).hexdigest()
    except (ValueError, RecursionError):
        return 2
    write_message(outgoing, {"schema": 1, "type": "hello", "proof": proof})
    stopped = threading.Event()

    def await_eof() -> None:
        try:
            incoming.read(1)
        except OSError:
            pass
        finally:
            stopped.set()

    threading.Thread(target=await_eof, daemon=True, name="nexus-parent").start()
    previous = None
    heartbeat = 0.0
    while not stopped.is_set():
        result = fit_snapshot(observer.scan())
        comparable = {key: value for key, value in result.items() if key != "timestamp"}
        now = time.monotonic()
        if comparable != previous or now >= heartbeat:
            write_message(outgoing, result)
            previous = comparable
            heartbeat = now + 5.0
        stopped.wait(interval)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only, sanitized EOS evidence observer")
    parser.add_argument("--workspace", type=Path, action="append", default=[])
    parser.add_argument("--engine", type=Path, required=True)
    parser.add_argument("--eos-home", type=Path, default=Path(os.environ.get("EOS_HOME") or Path.home() / ".eos"))
    parser.add_argument("--stdio", action="store_true")
    parser.add_argument("--interval", type=float, default=0.75)
    args = parser.parse_args()
    try:
        engine = local_path(args.engine)
        eos_home = local_path(args.eos_home)
        if args.stdio:
            interval = min(5, max(0.25, args.interval))
            return observe_stdio(Observer(engine, eos_home, args.workspace), sys.stdin.buffer, sys.stdout.buffer, interval)
        if len(args.workspace) != 1:
            parser.error("snapshot mode requires exactly one --workspace")
        print(json.dumps({"schema": 1, "source": "local-evidence", "registries": read_registry(engine),
                          "recorded": read_events(args.workspace[0]), "live": "unknown"}, ensure_ascii=True))
        return 0
    except BrokenPipeError:
        return 0
    except (OSError, ValueError):
        return 1


if __name__ == "__main__":
    sys.exit(main())
