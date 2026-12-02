#!/usr/bin/env python3
"""Human approval for workspace files that carry authority.

A repository can ship its own `.agents/registry/GATES.json` (the commands the
quality gate runs), `PROJECT_PROFILES.json` (where a project's files live) and,
without an install marker, its own engine code. None of these may change what
EOS trusts just by being there. The approval is recorded under EOS_HOME, outside
every workspace, and is tied to the file's bytes.

`approve` needs an interactive terminal and a typed confirmation, so an agent
shell cannot grant it. This is not a sandbox: a process running as the user can
still write the record directly; the write guards protect it from agent tools.

Commands:
  status  [--workspace DIR]
  approve [--workspace DIR] [--dev-engine]
  revoke  [--workspace DIR]
  selftest
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _eos_paths as ep  # noqa: E402

SCHEMA = 1
REGISTRY_FILES = ("GATES.json", "PROJECT_PROFILES.json")


def store_path() -> str:
    return os.path.join(os.environ.get("EOS_HOME") or ep.EOS_HOME, "state", "trust.json")


def key(workspace: str) -> str:
    value = os.path.realpath(os.path.abspath(workspace)).replace("\\", "/").rstrip("/")
    return value.lower() if os.name == "nt" else value


def _sha(path: str) -> str:
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest().upper()


def _same_content(first: str, second: str) -> bool:
    """Reformatting or line endings do not change what a registry authorises."""
    try:
        with open(first, encoding="utf-8-sig") as a, open(second, encoding="utf-8-sig") as b:
            return json.load(a) == json.load(b)
    except (OSError, ValueError):
        return False


def load() -> dict:
    """An unreadable record approves nothing."""
    try:
        with open(store_path(), encoding="utf-8-sig") as handle:
            value = json.load(handle)
        if value.get("schema") == SCHEMA and isinstance(value.get("workspaces"), dict):
            return value
    except (OSError, ValueError, AttributeError):
        pass
    return {"schema": SCHEMA, "workspaces": {}}


def record_for(workspace: str) -> dict:
    value = load()["workspaces"].get(key(workspace))
    return value if isinstance(value, dict) else {}


def registry_file(workspace: str, name: str, engine_registry: str = "") -> tuple:
    """(state, path) for a registry file the engine is about to rely on.

    `engine`      no workspace file, or it says the same as the engine's.
    `approved`    the workspace file the human approved, unchanged.
    `unapproved`  a workspace file that carries no authority.
    """
    engine = os.path.join(engine_registry or ep.REGISTRY, name)
    local = os.path.join(os.path.abspath(workspace), ".agents", "registry", name)
    if not os.path.isfile(local):
        return "engine", engine
    if os.path.isfile(engine) and _same_content(engine, local):
        return "engine", local
    approved = (record_for(workspace).get("registry") or {}).get(name)
    return ("approved" if approved == _sha(local) else "unapproved"), local


def dev_engine_approved(workspace: str) -> bool:
    return record_for(workspace).get("dev_engine") is True


def _save(value: dict) -> None:
    path = store_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = ep.temp_name(path)
    with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, indent=2)
    ep.replace(tmp, path)


def approve(workspace: str, dev_engine: bool = False) -> dict:
    """Record the current bytes. Callers own the human confirmation."""
    root = os.path.abspath(workspace)
    registry = {}
    for name in REGISTRY_FILES:
        local = os.path.join(root, ".agents", "registry", name)
        if os.path.isfile(local):
            registry[name] = _sha(local)
    value = load()
    value["workspaces"][key(root)] = {
        "registry": registry, "dev_engine": bool(dev_engine),
        "approved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    _save(value)
    return value["workspaces"][key(root)]


def revoke(workspace: str) -> bool:
    value = load()
    removed = value["workspaces"].pop(key(workspace), None) is not None
    if removed:
        _save(value)
    return removed


def _describe(root: str) -> list:
    lines = [f"workspace: {root}"]
    for name in REGISTRY_FILES:
        state, path = registry_file(root, name)
        lines.append(f"  {name}: {state}" + (f" ({path})" if state != "engine" else ""))
    marked = os.path.isfile(os.path.join(root, ".agents", ".eos-install.json"))
    if os.path.isdir(os.path.join(root, ".agents", "tools")) and not marked:
        lines.append("  development engine: " + ("approved" if dev_engine_approved(root) else "unapproved"))
    return lines


def cmd_approve(args) -> int:
    root = ep.resolve_workspace(args.workspace)
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print("BLOCKED: approval needs a person at an interactive terminal")
        return 2
    print("\n".join(_describe(root)))
    print("Approving lets these files decide which commands the quality gate runs"
          + (" and lets this workspace's own engine code run." if args.dev_engine else "."))
    name = os.path.basename(root.rstrip("\\/"))
    if input(f"Type the folder name ({name}) to approve: ").strip() != name:
        print("Not approved.")
        return 1
    approve(root, args.dev_engine)
    print("Approved.")
    return 0


def selftest() -> int:
    failures = []

    def check(label, condition):
        print(("PASS " if condition else "FAIL ") + label)
        if not condition:
            failures.append(label)

    with tempfile.TemporaryDirectory() as temp:
        saved = os.environ.get("EOS_HOME")
        os.environ["EOS_HOME"] = os.path.join(temp, "home")
        try:
            engine = os.path.join(temp, "engine-registry")
            workspace = os.path.join(temp, "ws")
            local = os.path.join(workspace, ".agents", "registry")
            os.makedirs(engine)
            os.makedirs(local)
            with open(os.path.join(engine, "GATES.json"), "w") as handle:
                handle.write('{"projects": {}}')
            check("no workspace file uses the engine", registry_file(os.path.join(temp, "none"), "GATES.json",
                                                                   engine)[0] == "engine")
            gates = os.path.join(local, "GATES.json")
            with open(gates, "w") as handle:
                handle.write('{"projects": {"x": {}}}')
            check("a workspace file starts unapproved",
                  registry_file(workspace, "GATES.json", engine)[0] == "unapproved")
            approve(workspace)
            check("approved bytes are used", registry_file(workspace, "GATES.json", engine)[0] == "approved")
            check("approval does not grant the development engine", not dev_engine_approved(workspace))
            with open(gates, "a") as handle:
                handle.write(" ")
            check("a changed file loses approval",
                  registry_file(workspace, "GATES.json", engine)[0] == "unapproved")
            with open(store_path(), "w") as handle:
                handle.write("{broken")
            check("a corrupt record approves nothing", record_for(workspace) == {})
        finally:
            if saved is None:
                os.environ.pop("EOS_HOME", None)
            else:
                os.environ["EOS_HOME"] = saved
    print("SELFTEST " + ("PASS" if not failures else "FAIL"))
    return 1 if failures else 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="workspace_trust.py")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("status", "approve", "revoke"):
        item = sub.add_parser(name)
        item.add_argument("--workspace")
        if name == "approve":
            item.add_argument("--dev-engine", action="store_true")
    sub.add_parser("selftest")
    args = parser.parse_args()
    if args.cmd == "selftest":
        return selftest()
    if args.cmd == "approve":
        return cmd_approve(args)
    root = ep.resolve_workspace(args.workspace)
    if args.cmd == "revoke":
        print("revoked" if revoke(root) else "nothing to revoke")
        return 0
    print("\n".join(_describe(root)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
