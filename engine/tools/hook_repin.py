#!/usr/bin/env python3
"""Move EOS-owned host hook commands to the active engine version, safely and idempotently.

Host hook files (Claude Code settings, Codex hooks) name the engine by an absolute path that
contains the version directory: `...\\.eos\\versions\\1.0.10-rc.5\\engine\\tools\\host_guard.py`.
After an install of a newer version those commands keep running the old engine until someone
rewrites them. This tool does that rewrite as part of the install:

  * only commands that run an EOS engine script (or its bundled interpreter) from the EOS home
    are touched; every other hook, permission and setting is left byte-for-byte alone;
  * a file is changed only when it parses as JSON, the target version really contains the file
    the command runs, and the result still parses; otherwise it is reported and left untouched;
  * the first change to a file keeps a `.eos-repin.bak` copy; a second run changes nothing.

Commands:
  apply [--home DIR] [--version V] [--file PATH]...   rewrite (default files: user and registered workspaces)
  check [--home DIR] [--version V] [--file PATH]...   report only
  selftest
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

VERSION_NAME = re.compile(r"\d+\.\d+\.\d+(?:-[A-Za-z0-9.]+)?\Z")
# `<sep>.eos<sep>versions<sep><version><sep><rest of the path to an engine or runtime file>`
PINNED = re.compile(r"(?P<head>[\\/]\.eos[\\/]versions[\\/])(?P<version>\d+\.\d+\.\d+(?:-[A-Za-z0-9.]+)?)"
                    r"(?P<tail>[\\/](?:engine[\\/][^\s\"'`;&|)]+|runtime[\\/][^\s\"'`;&|)]+))")


def eos_home(value: str = "") -> Path:
    return Path(value or os.environ.get("EOS_HOME") or Path.home() / ".eos")


def active_version(home: Path) -> str:
    try:
        value = json.loads((home / "config.json").read_text(encoding="utf-8")).get("active_version")
    except (OSError, ValueError):
        return ""
    return value if isinstance(value, str) and VERSION_NAME.match(value) else ""


def default_files(home: Path) -> list[Path]:
    user = Path.home()
    files = [user / ".claude" / "settings.json", user / ".claude" / "settings.local.json",
             user / ".codex" / "hooks.json"]
    try:
        registry = json.loads((home / "workspaces.json").read_text(encoding="utf-8"))
        for item in registry.get("workspaces", []):
            root = Path(str(item.get("path", "")))
            if root.is_dir():
                files += [root / ".claude" / "settings.json", root / ".claude" / "settings.local.json",
                          root / ".codex" / "hooks.json"]
    except (OSError, ValueError, AttributeError):
        pass
    seen, unique = set(), []
    for path in files:
        key = os.path.normcase(str(path))
        if key not in seen and path.is_file():
            seen.add(key)
            unique.append(path)
    return unique


HOOK_SCRIPTS = ("host_guard.py", "eos_host_hooks.py", "nexus_event.py", "claude_route_hook.py")
# One shell word: single-quoted, double-quoted or bare.
WORD = r"""(?:'[^']*'|"[^"]*"|[^\s'"]+)"""
PINNED_INVOCATION = re.compile(
    r"(?P<py>" + WORD + r")\s+(?P<flag>['\"]?-B['\"]?)\s+(?P<script>" + WORD + r")(?=\s|$)")


def unquote(word: str) -> str:
    return word[1:-1] if len(word) > 1 and word[0] == word[-1] and word[0] in "'\"" else word


def to_launcher(command: str, home: Path) -> str:
    """Replace `<versioned python> -B <versioned engine>/tools/<hook>.py` by `<launcher> hook <hook>.py`.

    The launcher text names no version, so host trust records for the hook survive updates.
    Only the exact EOS invocation shape is converted; quoting style is kept; anything else is untouched.
    """
    launcher = home / "bin" / ("eos.exe" if os.name == "nt" else "eos")
    if not launcher.is_file():
        return command

    def swap(match):
        py, script = unquote(match.group("py")), unquote(match.group("script"))
        norm_py, norm_script = re.split(r"[\\/]", py), re.split(r"[\\/]", script)
        versions = os.path.normcase(str(home / "versions")).replace("\\", "/").rstrip("/") + "/"
        if not (os.path.normcase(py).replace("\\", "/").startswith(versions)
                and os.path.normcase(script).replace("\\", "/").startswith(versions)):
            return match.group(0)
        if (norm_py[-3:] != ["runtime", "python", "python.exe"] or ".eos" not in norm_py or "versions" not in norm_py
                or norm_script[-3:-1] != ["engine", "tools"] or norm_script[-1] not in HOOK_SCRIPTS
                or ".eos" not in norm_script or "versions" not in norm_script):
            return match.group(0)
        quote = match.group("py")[0] if match.group("py")[0] in "'\"" else ""
        slash = "/" if "/" in py and "\\" not in py else "\\"
        text = str(launcher).replace("\\", "/") if slash == "/" else str(launcher)
        if quote == "'":
            text = text.replace("'", "''")
        return f"{quote}{text}{quote} {quote}hook{quote} {quote}{norm_script[-1]}{quote}"

    return PINNED_INVOCATION.sub(swap, command)


def rewrite_command(command: str, home: Path, version: str) -> tuple[str, list[str]]:
    """Return the command with the pinned version replaced and the problems that stopped a change."""
    problems: list[str] = []
    converted = to_launcher(command, home)
    if converted != command:
        return converted, problems

    def swap(match):
        if match.group("version") == version:
            return match.group(0)
        tail = match.group("tail")
        rel = re.split(r"[\\/]", tail.lstrip("\\/"))
        target = home / "versions" / version
        if not (target.joinpath(*rel)).is_file():
            problems.append(f"{version} has no {'/'.join(rel)}")
            return match.group(0)
        return match.group("head") + version + tail

    if not any(unquote(m.group("script")).replace("\\", "/").rsplit("/", 1)[-1] in HOOK_SCRIPTS
               for m in PINNED_INVOCATION.finditer(command)):
        return command, problems
    return PINNED.sub(swap, command), problems


def walk(node, home: Path, version: str, report: dict):
    if isinstance(node, dict):
        return {key: (walk_command(value, home, version, report) if key == "command" and isinstance(value, str)
                      else walk(value, home, version, report)) for key, value in node.items()}
    if isinstance(node, list):
        return [walk(item, home, version, report) for item in node]
    return node


def walk_command(value: str, home: Path, version: str, report: dict) -> str:
    new, problems = rewrite_command(value, home, version)
    report["problems"].extend(problems)
    if new != value:
        report["changed"] += 1
    return new


def process(path: Path, home: Path, version: str, apply: bool) -> dict:
    report = {"file": str(path), "changed": 0, "problems": [], "written": False}
    try:
        text = path.read_text(encoding="utf-8")
        data = json.loads(text)
    except (OSError, ValueError) as error:
        report["problems"].append(f"unreadable: {error}")
        return report
    if not isinstance(data, dict) or "hooks" not in data:
        return report
    updated = dict(data)
    updated["hooks"] = walk(data["hooks"], home, version, report)
    if not report["changed"] or report["problems"] or not apply:
        return report
    indent = 2 if text.lstrip().startswith("{\n") else None
    body = json.dumps(updated, indent=indent, ensure_ascii=False) + ("\n" if text.endswith("\n") else "")
    try:
        json.loads(body)
        backup = path.with_name(path.name + ".eos-repin.bak")
        temp = path.with_name(path.name + ".eos-repin.tmp")
        if path.is_symlink() or backup.is_symlink() or temp.is_symlink():
            report["problems"].append("not written: refusing to follow a link")
            return report
        if not backup.exists():
            shutil.copy2(path, backup)
        temp.write_text(body, encoding="utf-8", newline="")
        os.replace(temp, path)
        report["written"] = True
    except (OSError, ValueError) as error:
        report["problems"].append(f"not written: {error}")
    return report


def run(apply: bool, home_arg: str, version_arg: str, files: list[str]) -> int:
    home = eos_home(home_arg)
    version = version_arg or active_version(home)
    if not version or not VERSION_NAME.match(version) or not (home / "versions" / version).is_dir():
        print(json.dumps({"ok": False, "error": "no installed active version to pin to"}))
        return 2
    targets = [Path(item) for item in files] or default_files(home)
    reports = [process(path, home, version, apply) for path in targets]
    ok = all(not item["problems"] for item in reports)
    print(json.dumps({"ok": ok, "version": version, "apply": apply, "files": reports}, ensure_ascii=False))
    return 0 if ok else 1


def selftest() -> int:
    with tempfile.TemporaryDirectory(prefix="eos-repin-") as tmp:
        home = Path(tmp) / ".eos"
        for version in ("1.0.10-rc.5", "1.0.10-rc.6"):
            script = home / "versions" / version / "engine" / "tools" / "host_guard.py"
            script.parent.mkdir(parents=True)
            script.write_text("", encoding="utf-8")
        (home / "config.json").write_text(json.dumps({"active_version": "1.0.10-rc.6"}), encoding="utf-8")
        old = str(home / "versions" / "1.0.10-rc.5" / "engine" / "tools" / "host_guard.py")
        settings = Path(tmp) / "settings.json"
        original = {"permissions": {"allow": ["Bash(ls)"]},
                    "hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": f"python -B {old} claude"},
                                                        {"type": "command", "command": "python other.py"}]}]}}
        settings.write_text(json.dumps(original, indent=2) + "\n", encoding="utf-8")
        assert run(False, str(home), "", [str(settings)]) == 0
        assert settings.read_text(encoding="utf-8") == json.dumps(original, indent=2) + "\n", "check must not write"
        assert run(True, str(home), "", [str(settings)]) == 0
        changed = json.loads(settings.read_text(encoding="utf-8"))
        assert "1.0.10-rc.6" in changed["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        assert changed["hooks"]["PreToolUse"][0]["hooks"][1]["command"] == "python other.py"
        assert changed["permissions"] == original["permissions"]
        assert settings.with_name("settings.json.eos-repin.bak").is_file()
        before = settings.read_text(encoding="utf-8")
        assert run(True, str(home), "", [str(settings)]) == 0 and settings.read_text(encoding="utf-8") == before
        broken = Path(tmp) / "broken.json"
        broken.write_text("{not json", encoding="utf-8")
        assert run(True, str(home), "", [str(broken)]) == 1 and broken.read_text(encoding="utf-8") == "{not json"
        missing = {"hooks": {"Stop": [{"hooks": [{"command": f"python -B {home}/versions/1.0.10-rc.5/engine/tools/nexus_event.py"}]}]}}
        keep = Path(tmp) / "keep.json"
        keep.write_text(json.dumps(missing), encoding="utf-8")
        assert run(True, str(home), "", [str(keep)]) == 1 and "rc.5" in keep.read_text(encoding="utf-8")
        # Launcher conversion: both shell styles, idempotent, other commands untouched.
        (home / "bin").mkdir()
        (home / "bin" / ("eos.exe" if os.name == "nt" else "eos")).write_text("", encoding="utf-8")
        for version in ("1.0.10-rc.5", "1.0.10-rc.6"):
            (home / "versions" / version / "runtime" / "python").mkdir(parents=True, exist_ok=True)
            (home / "versions" / version / "runtime" / "python" / "python.exe").write_text("", encoding="utf-8")
        py = str(home / "versions" / "1.0.10-rc.5" / "runtime" / "python" / "python.exe")
        gd = str(home / "versions" / "1.0.10-rc.5" / "engine" / "tools" / "host_guard.py")
        launcher = str(home / "bin" / ("eos.exe" if os.name == "nt" else "eos"))
        ps = f"& '{py}' '-B' '{gd}' 'codex'; if ($null -eq $LASTEXITCODE) {{ exit 2 }} else {{ exit $LASTEXITCODE }}"
        fixed, _ = rewrite_command(ps, home, "1.0.10-rc.6")
        assert fixed == f"& '{launcher}' 'hook' 'host_guard.py' 'codex'; if ($null -eq $LASTEXITCODE) {{ exit 2 }} else {{ exit $LASTEXITCODE }}", fixed
        bash = f"{py.replace(chr(92), '/')} -B {gd.replace(chr(92), '/')} claude"
        fixed, _ = rewrite_command(bash, home, "1.0.10-rc.6")
        assert fixed == f"{launcher.replace(chr(92), '/')} hook host_guard.py claude", fixed
        assert rewrite_command(fixed, home, "1.0.10-rc.6")[0] == fixed, "idempotent"
        other = f"'{py}' '-B' " + r"'C:\elsewhere\evil.py' 'x'"
        kept = rewrite_command(other, home, "1.0.10-rc.6")[0]
        assert "evil.py" in kept and " hook " not in kept and launcher not in kept, "foreign scripts are not converted"
        foreign = Path(tmp) / "other" / ".eos"
        (foreign / "bin").mkdir(parents=True)
        (foreign / "bin" / ("eos.exe" if os.name == "nt" else "eos")).write_text("x")
        alien = f"'{foreign / 'versions' / '1.0.0' / 'runtime' / 'python' / 'python.exe'}' '-B' " \
                f"'{foreign / 'versions' / '1.0.0' / 'engine' / 'tools' / 'host_guard.py'}' 'codex'"
        assert " hook " not in rewrite_command(alien, home, "1.0.10-rc.6")[0], "another install is not rewritten"
        assert rewrite_command("mytool --cfg " + gd, home, "1.0.10-rc.6")[0] == "mytool --cfg " + gd, "non-hook commands untouched"
    print("hook_repin selftest: PASS")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("apply", "check", "selftest"))
    parser.add_argument("--home", default="")
    parser.add_argument("--version", default="")
    parser.add_argument("--file", action="append", default=[])
    args = parser.parse_args()
    if args.action == "selftest":
        return selftest()
    return run(args.action == "apply", args.home, args.version, args.file)


if __name__ == "__main__":
    sys.exit(main())
