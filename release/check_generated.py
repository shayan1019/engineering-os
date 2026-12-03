#!/usr/bin/env python3
"""Fail when generated or machine-local output is tracked by git.

Test runs create files such as `<cwd>/.agents/evidence/map/*/PROJECT_MAP.json` in whatever directory
they started from, and `git add -A` then publishes them. CI runs this over `git ls-files`; the
`pre-commit` hook in `.githooks/` runs it over the staged files (`git config core.hooksPath .githooks`).

Usage:  check_generated.py              tracked files
        check_generated.py --staged     files staged for the next commit
        check_generated.py --selftest
"""
from __future__ import annotations

import fnmatch
import subprocess
import sys

# Anchored to any directory depth; a pattern is matched against the whole repo-relative path.
FORBIDDEN = (
    "*/.agents/evidence/*", ".agents/evidence/*",
    "*/PROJECT_MAP.json",
    "*/__pycache__/*", "*.pyc",
    "*.eos-repin.bak", "*.eos-repin.tmp",
    "cli/target/*", "*/target/debug/*", "*/target/release/*",
    "*.log",
)
# Product files that look generated but are not.
ALLOWED = ()


def offending(paths):
    bad = []
    for path in paths:
        norm = path.replace("\\", "/")
        if any(fnmatch.fnmatch(norm, pattern) for pattern in ALLOWED):
            continue
        if any(fnmatch.fnmatch(norm, pattern) for pattern in FORBIDDEN):
            bad.append(norm)
    return bad


def git_paths(staged: bool):
    command = ["git", "diff", "--cached", "--name-only", "--diff-filter=AM"] if staged else ["git", "ls-files"]
    result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", check=True)
    return [line for line in result.stdout.splitlines() if line.strip()]


def selftest() -> int:
    assert offending(["engine/tools/.agents/evidence/map/auto-tools/PROJECT_MAP.json"])
    assert offending([".agents/evidence/gates/x.json"])
    assert offending(["engine/tools/__pycache__/a.pyc"])
    assert offending(["cli/target/release/eos.exe"])
    assert not offending(["engine/tools/host_guard.py", "cli/src/main.rs", "docs/ARCHITECTURE.md", "VERSION"])
    print("check_generated selftest: PASS")
    return 0


def main() -> int:
    if "--selftest" in sys.argv:
        return selftest()
    bad = offending(git_paths("--staged" in sys.argv))
    if bad:
        print("generated or machine-local files must not be committed:")
        for path in bad:
            print("  " + path)
        return 1
    print("check_generated: no generated files tracked")
    return 0


if __name__ == "__main__":
    sys.exit(main())
