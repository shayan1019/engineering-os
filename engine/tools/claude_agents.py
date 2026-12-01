"""Render EOS agent contracts as Claude Code subagents.

The canonical contracts use OpenCode frontmatter. Claude Code ignores a file
without `name`, so copying them verbatim installs agents that can never run.
Tool grants only narrow the contract: Claude cannot scope a tool to a path or a
command pattern, so a path-scoped edit grant gives no edit tool at all.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path
import re
import shutil
import sys

import _eos_paths as ep

RULE = re.compile(r'- action: (\S+)\n\s+resource: "?([^"\n]*?)"?\n\s+effect: (\S+)')
# An open runner grant already lets the role execute arbitrary project code.
OPEN_RUNNERS = ("python *", "pytest *", "python -m pytest *", "cargo test*")


def render(name, text):
    text = text.replace("\r\n", "\n")
    parts = text.split("---\n", 2)
    if len(parts) != 3 or parts[0]:
        raise ValueError(f"{name}: no frontmatter")
    header, body = parts[1], parts[2]
    description = re.search(r"^description: (.+)$", header, re.M)
    if not description:
        raise ValueError(f"{name}: no description")
    rules = RULE.findall(header)
    tools = ["Read", "Glob", "Grep"]
    # The verifier exists to run the gate, so it needs a shell the host session still governs.
    if name == "verifier" or any(action == "shell" and effect == "allow" and resource in OPEN_RUNNERS
                                 for action, resource, effect in rules):
        tools.append("Bash")
    if ("edit", "*", "allow") in rules:
        tools += ["Edit", "Write"]
    return (f"---\nname: {name}\ndescription: {json.dumps(description[1].strip())}\n"
            f"tools: {', '.join(tools)}\n---\n{body}")


def owned(current, name, source):
    """True when the installed file is one EOS wrote: verbatim contract or an earlier rendering."""
    current = current.replace("\r\n", "\n")
    if current == source.replace("\r\n", "\n") or current == render(name, source):
        return True
    header = current.split("---\n", 2)
    wanted = re.search(r"^description: (.+)$", source.replace("\r\n", "\n"), re.M)
    return len(header) == 3 and "\nmode: subagent\n" in "\n" + header[1] and wanted is not None \
        and f"description: {wanted[1]}\n" in header[1]


def install(destination, apply, source_dir=None):
    source_dir = Path(source_dir or Path(ep.ENGINE_ROOT) / "agents")
    destination = Path(destination)
    backup = destination.parent / "backups" / ("eos-agents-" + dt.datetime.now().strftime("%Y%m%d%H%M%S%f"))
    report = {"written": [], "unchanged": [], "conflicts": [], "backup": None}
    for path in sorted(source_dir.glob("*.md")):
        source = path.read_text(encoding="utf-8")
        wanted = render(path.stem, source)
        target = destination / path.name
        current = target.read_text(encoding="utf-8") if target.is_file() else None
        if current is not None and current.replace("\r\n", "\n") == wanted:
            report["unchanged"].append(path.stem)
            continue
        if current is not None and not owned(current, path.stem, source):
            report["conflicts"].append(path.stem)
            continue
        report["written"].append(path.stem)
        if not apply:
            continue
        if current is not None:
            backup.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, backup / path.name)
            report["backup"] = str(backup)
        destination.mkdir(parents=True, exist_ok=True)
        target.write_bytes(wanted.encode("utf-8"))
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("status", "install"))
    parser.add_argument("--dest", default=str(Path.home() / ".claude" / "agents"))
    args = parser.parse_args()
    report = install(args.dest, args.action == "install")
    print(json.dumps(report, indent=2))
    return 1 if report["conflicts"] else 0


if __name__ == "__main__":
    sys.exit(main())
