#!/usr/bin/env python3
"""Safe cleanup of old EOS state under the user's EOS home. Dry run unless --apply.

Removed: installed versions beyond the newest KEEP (the active and previous version are never removed, nor is
a version a running process still uses), the install logs of removed versions, and finished skill-acquire
jobs older than JOB_DAYS. config.json is backed up before its version list is rewritten. Nothing outside the
EOS home is touched, and a version directory is removed only when it is a direct child of versions/.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

KEEP_DEFAULT = 3
JOB_DAYS = 14


def eos_home(value: str = "") -> Path:
    return Path(value or os.environ.get("EOS_HOME") or Path.home() / ".eos")


def version_key(name: str):
    import re  # noqa: PLC0415
    return [(0, int(part), "") if part.isascii() and part.isdigit() else (1, 0, part) for part in re.split(r"[.\-]", name)]


def busy_versions(home: Path, names: list) -> set:
    """Versions whose files a running process has open, found by executable path (Windows) or by command line."""
    found = set()
    root = str(home / "versions").lower().replace("/", "\\")
    try:
        if os.name == "nt":
            out = subprocess.run(["powershell", "-NoProfile", "-Command",
                                  "Get-CimInstance Win32_Process | ForEach-Object { $_.ExecutablePath + ' ' + $_.CommandLine }"],
                                 capture_output=True, text=True, encoding="utf-8", errors="replace",
                                 timeout=30).stdout or ""
        else:
            out = subprocess.run(["ps", "-eo", "args"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                                 timeout=30).stdout or ""
    except (OSError, subprocess.SubprocessError):
        return set(names)  # cannot tell: treat everything as busy rather than guess
    text = out.lower().replace("/", "\\")
    for name in names:
        if f"{root}\\{name.lower()}\\" in text:
            found.add(name)
    return found


def plan(home: Path, keep: int) -> dict:
    config_path = home / "config.json"
    config = json.loads(config_path.read_text(encoding="utf-8")) if config_path.is_file() else {}
    protected = {config.get("active_version"), config.get("previous_version")} - {None}
    if not protected:
        return {"remove_versions": [], "kept_busy": [], "protected": [], "old_jobs": [], "config": config}
    versions_dir = home / "versions"
    names = sorted((p.name for p in versions_dir.iterdir() if p.is_dir()), key=version_key) if versions_dir.is_dir() else []
    newest = set(names[-keep:]) if keep > 0 else set()
    candidates = [n for n in names if n not in protected and n not in newest]
    busy = busy_versions(home, candidates) if candidates else set()
    remove = [n for n in candidates if n not in busy]
    jobs = []
    jobs_dir = home / "state" / "skill-acquire" / "jobs"
    if jobs_dir.is_dir():
        limit = time.time() - JOB_DAYS * 86400
        jobs = [str(p) for p in jobs_dir.iterdir() if p.is_file() and p.stat().st_mtime < limit]
    return {"remove_versions": remove, "kept_busy": sorted(busy), "protected": sorted(protected),
            "old_jobs": jobs, "config": config}


def hold_install_lock(home: Path):
    """The installer's own lock, taken without waiting. None means an install is running: do not clean."""
    path = home / "install.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+b")
    try:
        if os.name == "nt":
            import msvcrt  # noqa: PLC0415
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl  # noqa: PLC0415
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def release_install_lock(handle) -> None:
    try:
        if os.name == "nt":
            import msvcrt  # noqa: PLC0415
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    finally:
        handle.close()


def apply(home: Path, result: dict) -> None:
    versions_dir = (home / "versions").resolve()
    for name in result["remove_versions"]:
        target = (versions_dir / name).resolve()
        raw = versions_dir / name
        if (target.parent != versions_dir or target.name != name or raw.is_symlink() or not target.is_dir()
                or name in result["protected"]):
            continue
        shutil.rmtree(target)
        log = home / "state" / f"install-{name}.log"
        if log.is_file():
            log.unlink()
    for job in result["old_jobs"]:
        try:
            Path(job).unlink()
        except OSError:
            pass
    config_path = home / "config.json"
    config = result["config"]
    if result["remove_versions"] and isinstance(config.get("versions"), list):
        shutil.copy2(config_path, config_path.with_name("config.json.pre-prune.bak"))
        gone = set(result["remove_versions"])
        latest = json.loads(config_path.read_text(encoding="utf-8"))  # not the copy read before the scan
        latest["versions"] = [v for v in latest.get("versions", []) if v.get("version") not in gone]
        temp = config_path.with_name("config.json.tmp")
        temp.write_text(json.dumps(latest, indent=2), encoding="utf-8")
        os.replace(temp, config_path)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--home", default="")
    parser.add_argument("--keep", type=int, default=KEEP_DEFAULT)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    home = eos_home(args.home)
    result = plan(home, args.keep)
    print(f"protected: {', '.join(result['protected']) or 'none'}")
    print(f"busy (kept): {', '.join(result['kept_busy']) or 'none'}")
    print(f"versions to remove: {len(result['remove_versions'])}  old skill jobs: {len(result['old_jobs'])}")
    for name in result["remove_versions"]:
        print(f"  - {name}")
    if not args.apply:
        print("DRY RUN: nothing removed; pass --apply to clean")
        return 0
    lock = hold_install_lock(home)
    if lock is None:
        print("BLOCKED: an install is running; nothing removed")
        return 1
    try:
        result = plan(home, args.keep)  # decided again under the lock, not from the scan before it
        apply(home, result)
    finally:
        release_install_lock(lock)
    print("PASS: cleaned")
    return 0


if __name__ == "__main__":
    sys.exit(main())
