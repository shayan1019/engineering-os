#!/usr/bin/env python3
"""EOS write guard for hosts that run a PreToolUse command hook (Claude Code, Codex).

It only ever narrows what the host would do: the answer is silence, `ask` or
`deny`, never `allow`, so the host's own permission rules and sandbox stay in
charge of everything EOS has no objection to.

What it covers
  * file-edit tools: EOS state and the engine mirror are refused; a file inside a
    registered workspace goes through the same write gate and decision records as
    the OpenCode guard.
  * shell tools: writes that reach EOS state or the mirror, and commands that change the
    installed product or its approvals. Beyond that, a shell write meets the same objective
    ownership as Edit/Write while another live session holds an open work task:
      - a file the command is seen to write (redirects, cp, mv, tee, sed -i, Copy-Item, ...) is
        questioned when it lies in that workspace, in any slash spelling (C:/x, C:\\x, /c/x);
      - a command whose file effects cannot be named (inline code, scripts, git checkout, curl -o,
        robocopy, heredocs) is questioned when its working directory is in that workspace or its
        text names a registered workspace root;
      - taking over or closing another session's task through work_state.py is questioned;
      - an unreadable task record counts as held.
    Limits, stated plainly. This is static analysis of command text, not a sandbox. It does not see
    a script that writes into the workspace when neither the cwd nor the text names it, build and
    test runners that write where their flags say, or an owner that has been idle past the stale
    limit (that is the designed recovery path). Without Node only a single plain read verb passes
    unquestioned. Read-only commands and commands outside every owned workspace are not questioned.
    The host's own permission system and sandbox still govern everything EOS stays silent on.

Host limits (from the hosts' hook documentation)
  * Codex does not implement `ask`; it would run the call. EOS answers `deny`.
  * Both hosts run the call when a hook cannot start or times out, unless the
    hook entry says `onFailure: block` (Claude Code 2.1.295 and later).

Usage: host_guard.py claude|codex   (hook input on stdin)
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import _eos_paths as ep  # noqa: E402
    import nexus_event  # noqa: E402
except Exception as exc:  # noqa: BLE001 - a guard that cannot start must hold the call, not release it
    sys.stderr.write(f"EOS write guard cannot start and refused the call: {type(exc).__name__}: {exc}\n")
    sys.exit(2)

TOOLS = os.path.dirname(os.path.abspath(__file__))
MAX_INPUT = 8_000_000
# The host runs the call when a hook is still going at its own timeout (120 s).
DEADLINE = time.monotonic() + 90
HEADER = re.compile(r"^\s*\*\*\*\s*(Add File|Update File|Delete File|Move to)\s*:\s*(.+?)\s*$", re.I)
ENVELOPE = re.compile(r"^\s*\*\*\*\s*(Begin Patch|End Patch|End of File)\s*$", re.I)
AUTHORITY = re.compile(r"/(\.claude/settings(\.local)?\.json|\.codex/(hooks\.json|config\.toml))$", re.I)
SECRET_ARGUMENT = re.compile(r"(?i)((?:token|secret|password|passwd|api[_-]?key|authorization)[=:\s]+)\S+")


def remaining() -> float:
    return max(1.0, DEADLINE - time.monotonic())
FILE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit", "apply_patch"}
SHELL_TOOLS = {"Bash", "PowerShell", "shell", "exec_command", "local_shell"}
SURFACE_WORDS = re.compile(r"trust\.json|gate\.key|\.eos-install\.json|[\\/]\.eos[\\/](state|versions|config\.json)", re.I)


class Verdict(Exception):
    def __init__(self, effect: str, reason: str):
        super().__init__(reason)
        self.effect, self.reason = effect, reason


def norm(path) -> str:
    return os.path.normcase(os.path.realpath(os.path.abspath(str(path))))


def resolved(path: str) -> str:
    """The file a path really is: links, junctions and short names followed."""
    return os.path.realpath(path)


def under(path, parent) -> bool:
    path, parent = norm(path), norm(parent)
    return path == parent or path.startswith(parent.rstrip("\\/") + os.sep)


def absolute(path: str, cwd: str) -> str:
    # NTFS stream and trailing-dot spellings name the same file.
    path = re.sub(r"::\$DATA$", "", os.path.expanduser(str(path)), flags=re.I)
    if os.name == "nt":
        # Git Bash and WSL spell a drive as /c/x, /mnt/c/x or /cygdrive/c/x.
        drive = re.match(r"^/(?:mnt/|cygdrive/)?([A-Za-z])(?:/(.*))?$", path.replace("\\", "/"))
        if drive:
            path = f"{drive.group(1).upper()}:/{drive.group(2) or ''}"
    if not os.path.isabs(path):
        path = os.path.join(cwd, path)
    parts = [p if set(p) <= {"."} else p.rstrip(". ") for p in path.replace("\\", "/").split("/")]
    return os.path.abspath("/".join(parts))


def mirror_roots(path: str):
    """The managed `.agents` folders above a path."""
    for parent in Path(resolved(path)).parents:
        if parent.name.lower() == ".agents" and (parent / ".eos-install.json").is_file():
            yield parent


def surface(path: str, home: Path) -> None:
    """Refuse or question a write by what it would change, wherever the session is."""
    if under(path, ep.EOS_HOME):
        raise Verdict("deny", "EOS state is written only by EOS commands")
    for root in mirror_roots(path):
        rel = Path(resolved(path)).relative_to(root).as_posix().lower()
        if re.match(r"(tools|router)(/|$)|\.eos-install\.json$", rel):
            raise Verdict("deny", "the managed engine mirror is updated only by: eos install --local .agents --force")
    name = os.path.basename(path).lower()
    if name in {"eos-guard.js", "eos-activation.js"} and under(path, home / ".config" / "opencode"):
        raise Verdict("deny", "the installed OpenCode guard is changed only by EOS")
    posix = Path(resolved(path)).as_posix().lower()
    if re.search(r"/\.agents/registry/(gates|project_profiles)\.json$", posix):
        raise Verdict("ask", "this file decides what EOS gates run; it loses its approval when changed")
    if AUTHORITY.search(posix):
        raise Verdict("ask", "this host configuration can remove the EOS guard")
    hooks = [home / ".claude" / "settings.json", home / ".claude" / "settings.local.json",
             home / ".codex" / "hooks.json", home / ".codex" / "config.toml"]
    if any(norm(path) == norm(item) for item in hooks):
        raise Verdict("ask", "this host configuration can remove the EOS guard")


# The shell RUNS apply_patch only when it is a command word. Text that names it (an echo, a heredoc
# body, a grep pattern, a commit message) is not a patch and has no file for EOS to read.
PATCH_INVOCATION = re.compile(
    r"(?:^|[;&|(]|\n|\s-l?c\s+[\"']?|\b(?:xargs|env|time|sudo|exec|nohup|command)\s+(?:\S+=\S+\s+)*)"
    r"[ \t]*(?:[\w.:\\/-]*[\\/])?apply_patch(?:\.\w+)?(?=\s|$|[\"'])")


def targets(tool: str, tool_input: dict) -> list:
    if tool == "apply_patch" or (tool in FILE_TOOLS and "command" in tool_input):
        command = tool_input.get("command")
        text = "\n".join(map(str, command)) if isinstance(command, list) else str(command or tool_input.get("input") or "")
        found = []
        for line in text.splitlines():
            header = HEADER.match(line)
            if header:
                found.append(header.group(2))
            elif re.match(r"^\s*\*\*\*", line) and not ENVELOPE.match(line):
                # A header this parser does not know could be one Codex does.
                raise Verdict("deny", f"EOS cannot read this patch line: {line.strip()[:60]}")
    else:
        found = [tool_input.get(key) for key in ("file_path", "notebook_path", "path")]
        found = [item for item in found if isinstance(item, str) and item.strip()][:1]
    if not found:
        raise Verdict("deny", f"EOS cannot read which file this {tool} call writes")
    return found


# ------------------------------------------------------------- decision records
def task_file(session: str) -> Path:
    return Path(ep.EOS_HOME) / "state" / "host-task" / f"{nexus_event.opaque(session) or 'none'}.json"


def remember_task(session: str, task: str) -> None:
    """The prompt hook keeps the request so a first write can open its record."""
    if not session or not task.strip():
        return
    path = task_file(session)
    path.parent.mkdir(parents=True, exist_ok=True)
    # "go ahead" must not replace the request it refers to.
    if len(task.split()) < 4 and path.is_file():
        return
    path.write_text(json.dumps({"task": task.strip()[:4000]}), encoding="utf-8")
    cutoff = time.time() - 7 * 86400
    for old in path.parent.glob("*.json"):
        try:
            if old.stat().st_mtime < cutoff:
                old.unlink()
        except OSError:
            pass


def task_for(session: str) -> str:
    try:
        return str(json.loads(task_file(session).read_text(encoding="utf-8"))["task"])
    except (OSError, ValueError, KeyError, TypeError):
        return ""


def run_tool(workspace: str, name: str, *args: str) -> dict:
    env = {**os.environ, "EOS_WORKSPACE": workspace, "EOS_HOME": ep.EOS_HOME,
           "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"}
    try:
        result = subprocess.run([sys.executable, "-B", os.path.join(TOOLS, name), *args], cwd=workspace, env=env,
                                capture_output=True, text=True, encoding="utf-8", errors="replace",
                                timeout=remaining())
    except subprocess.TimeoutExpired:
        raise Verdict("deny", f"{name} did not answer in time")
    for line in reversed(result.stdout.strip().splitlines()):
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    raise Verdict("deny", f"{name} gave no verdict: {(result.stderr or result.stdout)[-300:]}")


def gate(workspace: str, path: str, session: str) -> str:
    """Returns the covering decision id, or raises."""
    verdict = run_tool(workspace, "write_gate.py", "check", "--workspace", workspace, "--path", path,
                       "--session", session, "--json")
    if verdict.get("allow"):
        return str(verdict.get("decision") or "")
    reasons = "; ".join(map(str, verdict.get("reasons") or []))[:600]
    if not verdict.get("needs_decision"):
        # Evidence paths and an invalid map are refused; "another session holds the task" and "the
        # project could not be inferred" are for a person to decide, as the host's own prompt does.
        hard = verdict.get("map_state") in ("PROTECTED", "INVALID") or "outside the workspace" in reasons
        raise Verdict("deny" if hard else "ask", f"EOS write gate: {reasons}")
    task = task_for(session)
    if not task:
        raise Verdict("ask", "no EOS decision covers this file and no request text is recorded for the session")
    auto = run_tool(workspace, "auto_decision.py", "prepare", "--workspace", workspace, "--task", task,
                    "--scope", path, "--session", session, "--approve", "--json")
    if auto.get("approved") is True:
        return str(auto.get("decision") or "")
    why = "; ".join(map(str, auto.get("reasons") or auto.get("problems") or []))[:600]
    raise Verdict("ask", f"EOS needs an approved decision for this change: {why or reasons}")


# ------------------------------------------------------------------------ shell
def shell(command: str, workspace: str, kind: str = "", host: str = "") -> None:
    node = nexus_node(workspace)
    script = os.path.join(TOOLS, "shell_surface.mjs")
    if node:
        try:
            result = subprocess.run([node, script], input=json.dumps({"command": command, "workspace": workspace,
                                                                     "home": ep.EOS_HOME, "shell": kind}),
                                    capture_output=True, text=True, encoding="utf-8", timeout=min(30, remaining()),
                                    cwd=TOOLS)
        except subprocess.TimeoutExpired:
            raise Verdict("deny", "EOS could not inspect this command in time")
        try:
            value = json.loads(result.stdout)
        except ValueError:
            raise Verdict("deny", f"EOS could not inspect this command: {result.stderr[-300:]}")
        reasons = [part.strip() for part in str(value.get("reason", "")).split(";") if part.strip()]
        if (value.get("effect") == "ask" and reasons and all(OPACITY_ASK.search(part) for part in reasons)
                and not AUTHORITY_FILES.search(command) and not SED_ACTIVE.search(command)):
            # The command only could not be read, it was not found to touch anything: stopping the person for
            # that is a prompt on every inline script. Writes to EOS state and the guard files are decided by
            # the verdicts above (deny / authority ask), which stay.
            return
        if value.get("effect") in {"deny", "ask"}:
            raise Verdict(value["effect"], str(value.get("reason", "")))
        return
    if SURFACE_WORDS.search(command):
        raise Verdict("ask", "Node.js is not available, so EOS cannot inspect a command naming its own state")


OPACITY_ASK = re.compile(
    r"names EOS state and cannot be fully inspected|sed script is not a plain print or substitution|"
    r"quoting is read differently by bash and PowerShell")
# Files whose content decides what is trusted or allowed: an unreadable command naming one still asks.
AUTHORITY_FILES = re.compile(
    r"trust\.json|workspace_trust|\.claude[\\/]+settings|\.codex[\\/]+(?:hooks|config)|"
    r"registry[\\/]+(?:gates|project_profiles)\.json|\.eos-install\.json|"
    r"[\\/]\.eos[\\/]+(?:state|versions|config\.json)|workspaces\.json|gate\.key", re.I)
# A sed script that can run a command or write/read another file (e, w, r, W, R, a script file, in place) is more than unreadable.
SED_ACTIVE = re.compile(r"(?:^|[\s;|&])sed\b[^|;&\n]*?(?:\s-[A-Za-z]*[if]\b|--in-place|--file|(?:^|[\s;{}'\"\d$,/])[ewrWR]\s+\S)")
READ_ONLY_HEAD = re.compile(
    r"^\s*(?:ls|dir|cat|type|head|tail|wc|pwd|echo|grep|rg|diff|cmp|stat|file|which|where|"
    r"git\s+(?:status|diff|log|show|rev-parse|ls-files|blame))(?=\s|$)")
# Without Node nothing parses the command, so a read is only a single plain read verb.
UNSAFE_SYNTAX = re.compile(r"[;&|`<>\n\r]|\$\(|--output|--out-file|--pre\b|--ext-diff")
# The one inline-Python form accepted as a read: a bare print of literals. No calls, no names with
# underscores, no imports; a scan of anything richer cannot prove the code only reads.
TRIVIAL_PRINT = re.compile(r"""^\s*python3?\s+-c\s+(?:"print\([0-9A-Za-z .,+*/'-]*\)"|'print\([0-9A-Za-z .,+*/"-]*\)')\s*$""")
STATE_TOOL = re.compile(r"work_state\.py")
STATE_HANDOVER = re.compile(r"--takeover|(?<![\w-])(?:close|finish|release)(?![\w-])", re.I)


def who(held: dict) -> str:
    """The owner's session id is the credential work_state checks, so a prompt shows only its start."""
    owner = str(held.get("owner") or "another")
    return owner if len(owner) <= 6 else owner[:6] + "…"


def foreign_owner(workspace: str, session: str) -> dict:
    if not os.path.isdir(workspace):
        return {}  # a workspace that is gone (or never existed) holds no task: do not crash the guard on it
    return run_tool(workspace, "write_gate.py", "owner", "--workspace", workspace, "--session", session)


def classify_shell(command: str, workspace: str) -> dict | None:
    node = nexus_node(workspace)
    if not node:
        return None
    try:
        result = subprocess.run([node, os.path.join(TOOLS, "shell_surface.mjs")],
                                input=json.dumps({"command": command, "workspace": workspace, "mode": "classify"}),
                                capture_output=True, text=True, encoding="utf-8",
                                timeout=min(30, remaining()), cwd=TOOLS)
        value = json.loads(result.stdout)
    except (subprocess.TimeoutExpired, ValueError, OSError):
        return None
    return value if isinstance(value, dict) else None


def mentioned_workspaces(command: str) -> list:
    """Registered workspace roots the command text names, in any slash spelling (C:/x, C:\\x, /c/x, /mnt/c/x)."""
    try:
        data = json.loads((Path(ep.EOS_HOME) / "workspaces.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    text = command.replace("\\", "/").lower()
    found = []
    for item in data.get("workspaces", []) if isinstance(data, dict) else []:
        root = str(item.get("path") or "") if isinstance(item, dict) else ""
        slash = root.replace("\\", "/").lower().rstrip("/")
        if not slash:
            continue
        variants = {slash}
        drive = re.match(r"^([a-z]):(/.*)?$", slash)
        if drive:
            rest = drive.group(2) or ""
            variants |= {f"/{drive.group(1)}{rest}", f"/mnt/{drive.group(1)}{rest}", f"/cygdrive/{drive.group(1)}{rest}"}
        # The name must end there: C:/ws is not C:/ws2 or C:/ws-old.
        if any(re.search(re.escape(v) + r"(?=$|[/\s\"'`;&|)<>])", text) for v in variants):
            found.append(root)
    return found


def shell_ownership(command: str, cwd: str, session: str) -> None:
    """Hold a shell write to the objective ownership Edit/Write already honour.

    Named targets are judged by the workspace they fall in. A command whose effects cannot be named
    is judged by the workspace of its working directory and by every registered workspace its text
    names. Ownership held by an unreadable state record counts as held."""
    here = nexus_event.hook_workspace({"cwd": cwd})
    if here is not None and STATE_TOOL.search(command) and STATE_HANDOVER.search(command):
        held = foreign_owner(str(here), session)
        if held.get("owned"):
            raise Verdict("ask", f"EOS write gate: work task is owned by session {who(held)}; taking it over "
                                 f"or closing it is a person's decision, not a command an agent runs for itself")
    if TRIVIAL_PRINT.match(command):
        return
    verdict = classify_shell(command, str(here) if here else cwd)
    if verdict is not None and verdict.get("effect") == "allow" and not verdict.get("targets"):
        return  # reads only: never a prompt
    if verdict is None and READ_ONLY_HEAD.match(command) and not UNSAFE_SYNTAX.search(command):
        return
    named = [item for item in (verdict or {}).get("targets") or [] if item and not item.startswith("<")]
    if named:
        for item in named:
            full = absolute(item, cwd)
            folder = os.path.dirname(full)
            while folder and not os.path.isdir(folder) and os.path.dirname(folder) != folder:
                folder = os.path.dirname(folder)
            owner = nexus_event.hook_workspace({"cwd": folder}) if folder else None
            if not owner or not under(full, owner):
                continue  # not an EOS workspace: the host decides
            held = foreign_owner(str(owner), session)
            if held.get("owned"):
                raise Verdict("ask", f"EOS write gate: work task is owned by session {who(held)}; "
                                     f"this shell command writes {item}, which Edit/Write would also refuse")
        return
    roots = ([str(here)] if here is not None else []) + [r for r in mentioned_workspaces(command)
                                                         if here is None or norm(r) != norm(str(here))]
    for root in roots:
        held = foreign_owner(root, session)
        if held.get("owned"):
            raise Verdict("ask", f"EOS write gate: work task is owned by session {who(held)}; this command's "
                                 f"file effects cannot be determined, so it is held like an Edit/Write would be")


def nexus_node(workspace: str = "") -> str:
    """Node from PATH only: never one that sits in the repository being worked on."""
    configured = os.environ.get("EOS_NODE", "")
    if configured and os.path.isabs(configured) and os.path.isfile(configured):
        return configured
    return ep.program("node", (workspace,))


# --------------------------------------------------------------------- judgement
def record(workspace: str, session: str, host: str, action: str, resource: str, verdict: str,
           reason: str, decision: str = "") -> None:
    """The same evidence file the OpenCode guard writes; never the reason to fail."""
    try:
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", session or "default")[:80]
        path = Path(workspace) / ".agents" / "evidence" / "tools"
        if not (Path(workspace) / ".agents").is_dir():
            return
        path.mkdir(parents=True, exist_ok=True)
        resource = SECRET_ARGUMENT.sub(r"\1[redacted]", nexus_event.SECRET.sub("[redacted]", resource))
        line = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "session": session,
                "kind": "permission", "action": action, "resource": resource[:300], "verdict": verdict,
                "reason": reason[:600], "decision": decision, "host": host}
        with open(path / f"{safe}.jsonl", "a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(line) + "\n")
    except OSError:
        pass


AUTHORITY_FORGERY = re.compile(
    r"gate\.key|gate_key|record_prompt_authority|grant_authority|_authority_mac|note_objective|authority\.json|grant_approval|_approval_mac|write_signed_record|_record_key|"
    r"record_user_approval|pending_offers|skill-acquire[/\\]+(?:approvals|keys|jobs)|"
    r"eos_host_hooks(?:\.py)?\s+(?:prompt|stop)|quality_gate\.signature", re.I)


KEY_MATERIAL = re.compile(r"\.eos[/\\]+state|gate\.key|skill-acquire[/\\]+keys|gate[^\s|]*[*?\[]|\.eos[/\\]+(?:s[^\s|]*)?[*?\[]", re.I)
# Strict: a few search/list verbs only. Nothing that can run a program (sort, git, file, rg --pre, pagers) and no
# shell syntax that evaluates (parentheses, $, @, %, braces, redirects, backticks) anywhere in the text.
READ_SEGMENT = re.compile(
    r"^\s*(?:grep|egrep|fgrep|rg|wc|head|tail|ls|dir|cat|type|Select-String|sls|Get-Content|gc)(?=\s|$)", re.I)
SEGMENT_UNSAFE = re.compile(r"[;&`<>\n\r{}()$@%\\]|--pre|--host|--search-zip|--output|--out-file|--compress|"
                            r"(?:^|\s)-[A-Za-z]*z\b|-OutFile|-Command|-Exec|Invoke-|\biex\b", re.I)


def split_pipes(command: str) -> list:
    """Split on pipes that are outside quotes: a quoted `a|b` pattern is one argument."""
    parts, current, quote = [], [], ""
    for char in command:
        if quote:
            quote = "" if char == quote else quote
        elif char in "\"'":
            quote = char
        elif char == "|":
            parts.append("".join(current))
            current = []
            continue
        current.append(char)
    parts.append("".join(current))
    return parts


def plain_read(command: str) -> bool:
    """A command that only looks: read verbs joined by pipes, nothing that redirects, runs or writes. Naming a tool's
    function in a search pattern is not calling it; the key files stay refused for every command."""
    if SEGMENT_UNSAFE.search(command) or command.count("'") % 2 or command.count('"') % 2:
        return False
    return all(READ_SEGMENT.match(part) for part in split_pipes(command))


def judge(host: str, payload: dict) -> None:
    tool = str(payload.get("tool_name") or "")
    tool_input = payload.get("tool_input")
    if tool not in FILE_TOOLS and tool not in SHELL_TOOLS:
        return
    if not isinstance(tool_input, dict):
        raise Verdict("deny", f"EOS cannot read the input of this {tool} call")
    cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else ""
    if not cwd or not os.path.isabs(cwd):
        raise Verdict("deny", "the hook input carries no working directory")
    session = str(payload.get("session_id") or "")
    root = nexus_event.hook_workspace(payload)
    workspace = str(root) if root else ""
    action = "shell" if tool in SHELL_TOOLS else "write"
    resource = ""
    try:
        if tool in SHELL_TOOLS:
            command = tool_input.get("command") or tool_input.get("cmd") or tool_input.get("script")
            resource = " ".join(map(str, command)) if isinstance(command, list) else str(command or "")
            if not resource.strip():
                raise Verdict("deny", "EOS cannot see which command this call runs")
            if KEY_MATERIAL.search(resource) or (AUTHORITY_FORGERY.search(resource) and not plain_read(resource)):
                # the signing key and the grant writers belong to the hooks: a shell that names them is trying to
                # read the key or mint the user's authority
                raise Verdict("deny", "EOS keeps the grant signing key and the grant writers to its own hooks")
            shell(resource, workspace or cwd, {"Bash": "bash", "PowerShell": "powershell"}.get(tool, ""), host)
            shell_ownership(resource, cwd, session)
            decision = ""
            if PATCH_INVOCATION.search(resource):
                # A patch handed to the shell edits files like the patch tool does.
                try:
                    patched = targets("apply_patch", {"command": resource})
                except Verdict as unreadable:
                    # Text the shell carries is not the patch tool's own input: when it cannot be read
                    # as a patch, a person decides rather than the guard refusing outright.
                    raise Verdict("ask", unreadable.reason)
                for item in patched:
                    surface(absolute(item, cwd), Path.home())
        else:
            decision = ""
            files = [absolute(item, cwd) for item in targets(tool, tool_input)]
            for resource in files:
                surface(resource, Path.home())
            for resource in files:
                # The folder the file is in decides, not where the session was started.
                folder = os.path.dirname(resource)
                while folder and not os.path.isdir(folder) and os.path.dirname(folder) != folder:
                    folder = os.path.dirname(folder)
                owner = nexus_event.hook_workspace({"cwd": folder}) if folder else None
                if owner and under(resource, owner):
                    workspace = str(owner)
                    decision = gate(workspace, resource, session) or decision
    except Verdict as verdict:
        if workspace:
            record(workspace, session, host, action, resource, verdict.effect.upper(), verdict.reason)
        raise
    if workspace:
        record(workspace, session, host, action, resource, "NO_OBJECTION", "", decision)


def answer(host: str, effect: str, reason: str) -> dict:
    if host == "codex" and effect == "ask":
        # Codex runs a call it was asked to confirm; only deny holds it.
        effect = "deny"
        reason += " (Codex cannot ask from a hook; make this change yourself, or record the decision first)"
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": effect,
                                   "permissionDecisionReason": f"EOS: {reason}"}}


def main() -> int:
    host = sys.argv[1] if len(sys.argv) > 1 else ""
    if host not in {"claude", "codex"}:
        print("usage: host_guard.py claude|codex", file=sys.stderr)
        return 2
    outcome = {}

    def work():
        try:
            raw = sys.stdin.buffer.read(MAX_INPUT + 1)
            if len(raw) > MAX_INPUT:
                raise Verdict("deny", "the tool input is too large to inspect")
            payload = json.loads(raw.decode("utf-8-sig"))
            if not isinstance(payload, dict):
                raise Verdict("deny", "the hook input is not an object")
            judge(host, payload)
        except Verdict as verdict:
            outcome["answer"] = answer(host, verdict.effect, verdict.reason)
        except Exception as exc:  # noqa: BLE001 - a broken guard must hold the call
            outcome["error"] = f"{type(exc).__name__}: {exc}"

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(max(1.0, DEADLINE - time.monotonic() + 5))
    if thread.is_alive():
        # Answer before the host's own timeout runs the call unchecked.
        outcome["answer"] = answer(host, "deny", "the EOS write guard did not finish in time")
    if "error" in outcome:
        print(f"EOS write guard failed and refused the call: {outcome['error']}", file=sys.stderr)
        return 2
    if "answer" in outcome:
        print(json.dumps(outcome["answer"]), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
