#!/usr/bin/env python3
"""EOS write guard for hosts that run a PreToolUse command hook (Claude Code, Codex).

It only ever narrows what the host would do: the answer is silence, `ask` or
`deny`, never `allow`, so the host's own permission rules and sandbox stay in
charge of everything EOS has no objection to.

What it covers
  * file-edit tools: EOS state and the engine mirror are refused; a file inside a
    registered workspace goes through the same write gate and decision records as
    the OpenCode guard.
  * shell tools: only writes that reach EOS state or the mirror, and commands
    that change the installed product or its approvals. Other shell writes are
    NOT gated here; the host's permission system governs them.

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
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _eos_paths as ep  # noqa: E402
import nexus_event  # noqa: E402

TOOLS = os.path.dirname(os.path.abspath(__file__))
MAX_INPUT = 8_000_000
FILE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit", "apply_patch"}
SHELL_TOOLS = {"Bash", "PowerShell", "shell", "exec_command"}
PATCH_FILE = re.compile(r"^\*\*\* (?:Add|Update|Delete) File: (.+?)\s*$|^\*\*\* Move to: (.+?)\s*$", re.M)
SURFACE_WORDS = re.compile(r"trust\.json|gate\.key|\.eos-install\.json|[\\/]\.eos[\\/](state|versions|config\.json)", re.I)


class Verdict(Exception):
    def __init__(self, effect: str, reason: str):
        super().__init__(reason)
        self.effect, self.reason = effect, reason


def norm(path) -> str:
    return os.path.normcase(os.path.realpath(os.path.abspath(str(path))))


def under(path, parent) -> bool:
    path, parent = norm(path), norm(parent)
    return path == parent or path.startswith(parent.rstrip("\\/") + os.sep)


def absolute(path: str, cwd: str) -> str:
    # NTFS stream and trailing-dot spellings name the same file.
    path = re.sub(r"::\$DATA$", "", os.path.expanduser(str(path)), flags=re.I)
    if not os.path.isabs(path):
        path = os.path.join(cwd, path)
    parts = [p if set(p) <= {"."} else p.rstrip(". ") for p in path.replace("\\", "/").split("/")]
    return os.path.abspath("/".join(parts))


def mirror_roots(path: str):
    """The managed `.agents` folders above a path."""
    for parent in Path(path).parents:
        if parent.name.lower() == ".agents" and (parent / ".eos-install.json").is_file():
            yield parent


def surface(path: str, home: Path) -> None:
    """Refuse or question a write by what it would change, wherever the session is."""
    if under(path, ep.EOS_HOME):
        raise Verdict("deny", "EOS state is written only by EOS commands")
    for root in mirror_roots(path):
        rel = Path(os.path.abspath(path)).relative_to(root).as_posix().lower()
        if re.match(r"(tools|router)(/|$)|\.eos-install\.json$", rel):
            raise Verdict("deny", "the managed engine mirror is updated only by: eos install --local .agents --force")
    name = os.path.basename(path).lower()
    if name in {"eos-guard.js", "eos-activation.js"} and under(path, home / ".config" / "opencode"):
        raise Verdict("deny", "the installed OpenCode guard is changed only by EOS")
    posix = Path(os.path.abspath(path)).as_posix().lower()
    if re.search(r"/\.agents/registry/(gates|project_profiles)\.json$", posix):
        raise Verdict("ask", "this file decides what EOS gates run; it loses its approval when changed")
    hooks = [home / ".claude" / "settings.json", home / ".claude" / "settings.local.json",
             home / ".codex" / "hooks.json", home / ".codex" / "config.toml"]
    if any(norm(path) == norm(item) for item in hooks):
        raise Verdict("ask", "this host configuration can remove the EOS guard")


def targets(tool: str, tool_input: dict) -> list:
    if tool == "apply_patch" or (tool in FILE_TOOLS and "command" in tool_input):
        command = tool_input.get("command")
        text = "\n".join(map(str, command)) if isinstance(command, list) else str(command or tool_input.get("input") or "")
        found = [a or b for a, b in PATCH_FILE.findall(text)]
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
    path.write_text(json.dumps({"task": task.strip()[:4000]}), encoding="utf-8")


def task_for(session: str) -> str:
    try:
        return str(json.loads(task_file(session).read_text(encoding="utf-8"))["task"])
    except (OSError, ValueError, KeyError, TypeError):
        return ""


def run_tool(workspace: str, name: str, *args: str) -> dict:
    env = {**os.environ, "EOS_WORKSPACE": workspace, "EOS_HOME": ep.EOS_HOME,
           "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"}
    result = subprocess.run([sys.executable, "-B", os.path.join(TOOLS, name), *args], cwd=workspace, env=env,
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=100)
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
        raise Verdict("deny", f"EOS write gate: {reasons}")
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
def shell(command: str, workspace: str) -> None:
    node = nexus_node()
    script = os.path.join(TOOLS, "shell_surface.mjs")
    if node:
        result = subprocess.run([node, script], input=json.dumps({"command": command, "workspace": workspace,
                                                                 "home": ep.EOS_HOME}),
                                capture_output=True, text=True, encoding="utf-8", timeout=30)
        try:
            value = json.loads(result.stdout)
        except ValueError:
            raise Verdict("deny", f"EOS could not inspect this command: {result.stderr[-300:]}")
        if value.get("effect") in {"deny", "ask"}:
            raise Verdict(value["effect"], str(value.get("reason", "")))
        return
    if SURFACE_WORDS.search(command):
        raise Verdict("ask", "Node.js is not available, so EOS cannot inspect a command naming its own state")


def nexus_node() -> str:
    from shutil import which
    return os.environ.get("EOS_NODE") or which("node") or ""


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
        line = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "session": session,
                "kind": "permission", "action": action, "resource": resource[:300], "verdict": verdict,
                "reason": reason[:600], "decision": decision, "host": host}
        with open(path / f"{safe}.jsonl", "a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(line) + "\n")
    except OSError:
        pass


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
            command = tool_input.get("command")
            resource = " ".join(map(str, command)) if isinstance(command, list) else str(command or "")
            shell(resource, workspace or cwd)
            decision = ""
        else:
            decision = ""
            files = [absolute(item, cwd) for item in targets(tool, tool_input)]
            for resource in files:
                surface(resource, Path.home())
            for resource in files:
                if workspace and under(resource, workspace):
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
    try:
        raw = sys.stdin.buffer.read(MAX_INPUT + 1)
        if len(raw) > MAX_INPUT:
            raise Verdict("deny", "the tool input is too large to inspect")
        payload = json.loads(raw.decode("utf-8-sig"))
        if not isinstance(payload, dict):
            raise Verdict("deny", "the hook input is not an object")
        judge(host, payload)
    except Verdict as verdict:
        print(json.dumps(answer(host, verdict.effect, verdict.reason)), flush=True)
    except Exception as exc:  # noqa: BLE001 - a broken guard must hold the call
        print(f"EOS write guard failed and refused the call: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
