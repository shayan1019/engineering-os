#!/usr/bin/env python3
"""guardian_status.py ? EOS Guardian status reporter.

Reports current project intelligence status, open findings, and work ledger.

Usage:
  python engine/tools/guardian_status.py [--workspace DIR] [--json]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _eos_paths as ep
import guardian_scan
import guardian_audit


def _cache_path(workspace: str) -> str:
    key = hashlib.sha256(os.path.realpath(workspace).lower().encode("utf-8", "replace")).hexdigest()[:24]
    return os.path.join(ep.USER_EVIDENCE, "guardian-audit-cache", f"{key}.json")


def _counts(findings: list[dict]) -> dict:
    return {sev.lower(): len([f for f in findings if f["severity"] == sev])
            for sev in ("HIGH", "MEDIUM", "LOW", "INFO")}


def _cached_audit(workspace: str):
    try:
        with open(_cache_path(workspace), encoding="utf-8") as fh:
            value = json.load(fh)
        return value if isinstance(value, dict) else None
    except (OSError, ValueError):
        return None


def status(workspace: str, full: bool = False) -> dict:
    """Quick status by default: inventory and git only, plus the last audit's cached counts.

    The content audit (secrets, TODOs, large files) and the content fingerprint are the slow
    part; `full=True` runs them and caches the result for later quick calls."""
    snapshot = guardian_scan.scan(workspace, fingerprint=full)
    if full:
        findings = guardian_audit.audit(workspace, snapshot)
        counts = _counts(findings)
        partial = any(f.get("title") == "Audit coverage is partial" for f in findings) or bool(snapshot.get("truncated"))
        audit_block = {"state": "FRESH", "total_findings": len(findings), **counts, "partial": partial,
                       "audited_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        try:
            os.makedirs(os.path.dirname(_cache_path(workspace)), exist_ok=True)
            tmp_path = _cache_path(workspace) + ".tmp"
            with open(tmp_path, "w", encoding="utf-8", newline="\n") as fh:
                json.dump(audit_block, fh)
            os.replace(tmp_path, _cache_path(workspace))
        except OSError:
            pass
    else:
        cached = _cached_audit(workspace)
        if cached:
            audit_block = {**cached, "state": "CACHED"}
        else:
            audit_block = {"state": "NOT_RUN", "total_findings": 0, "high": 0, "medium": 0, "low": 0,
                           "info": 0, "note": "run `eos guardian status --full` or `eos guardian audit`"}
    findings = []

    # Check for existing ledger
    ledger_dir = os.path.join(ep.USER_EVIDENCE, "guardian-ledger")
    ledger_items = []
    if os.path.isdir(ledger_dir):
        for f in sorted(os.listdir(ledger_dir)):
            if f.endswith(".json"):
                try:
                    with open(os.path.join(ledger_dir, f), encoding="utf-8") as fh:
                        ledger_items.append(json.load(fh))
                except (json.JSONDecodeError, OSError):
                    pass

    high = ["x"] * int(audit_block.get("high", 0))

    # Health should consider test coverage, not just findings
    test_count = snapshot.get("test_count", 0)
    file_count = snapshot.get("file_count", 0)
    test_ratio = test_count / max(file_count, 1)
    has_tests = test_count > 0

    health_issues = []
    if high:
        health_issues.append(f"{len(high)} HIGH findings")
    if not has_tests and file_count > 5:
        health_issues.append("no test files found")
    if test_ratio < 0.1 and file_count > 20:
        health_issues.append(f"low test ratio ({test_count}/{file_count})")

    caveats = []
    if audit_block["state"] == "NOT_RUN":
        caveats.append("content audit has not run")
    if audit_block.get("partial") or snapshot.get("truncated"):
        caveats.append("coverage is partial (file or time budget reached)")
    if audit_block["state"] == "CACHED":
        caveats.append(f"audit counts are cached from {audit_block.get('audited_at', 'an earlier run')}")
    if health_issues:
        health = "ATTENTION"
    elif audit_block["state"] == "NOT_RUN":
        health = "UNKNOWN"
    elif caveats:
        health = "PASS_PARTIAL"
    else:
        health = "PASS"
    health_issues = health_issues + caveats

    return {
        "schema": 1,
        "kind": "guardian_status",
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "workspace": workspace,
        "project": {
            "languages": snapshot["languages"],
            "file_count": snapshot["file_count"],
            "test_count": snapshot["test_count"],
            "git_branch": snapshot["git"].get("branch"),
            "git_commit": (snapshot["git"].get("commit") or "")[:12],
            "dirty": snapshot["git"].get("dirty", False),
        },
        "mode": "full" if full else "quick",
        "audit": audit_block,
        "ledger": {
            "open_items": len([i for i in ledger_items if i.get("status") not in ("DONE", "BLOCKED")]),
            "total_items": len(ledger_items),
        },
        "health": health,
        "health_issues": health_issues,
    }


def _audit_line(rep: dict) -> str:
    a = rep["audit"]
    if a["state"] == "NOT_RUN":
        return f"audit: not run ({a.get('note', '')})"
    when = f", audited {a['audited_at']}" if a.get("audited_at") else ""
    return (f"audit: {a['total_findings']} findings (HIGH={a['high']}, MEDIUM={a['medium']}) "
            f"[{a['state'].lower()}{when}]")


def main() -> int:
    ap = argparse.ArgumentParser(prog="guardian_status.py")
    ap.add_argument("--workspace", default=None)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--full", action="store_true")
    args = ap.parse_args()

    workspace = args.workspace or os.getcwd()
    rep = status(workspace, full=args.full)

    if args.json:
        print(json.dumps(rep, indent=2))
    else:
        print(f"workspace: {rep['workspace']}")
        print(f"health: {rep['health']}")
        print(f"languages: {rep['project']['languages']}")
        print(f"files: {rep['project']['file_count']}, tests: {rep['project']['test_count']}")
        print(f"git: {rep['project']['git_branch']} @ {rep['project']['git_commit']} (dirty={rep['project']['dirty']})")
        print(_audit_line(rep))
        print(f"ledger: {rep['ledger']['open_items']} open / {rep['ledger']['total_items']} total")
    return 0


if __name__ == "__main__":
    sys.exit(main())
