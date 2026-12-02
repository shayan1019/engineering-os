#!/usr/bin/env python3
"""Persistent project map.

This is a persisted snapshot of the same evidence `impact.py` computes, not a
second source of truth. It adds what a single task cannot carry:

  * module, import, test, contract and component indexes
  * source hashes plus Git HEAD and dirty state
  * coverage, confidence and UNKNOWN
  * an incremental update that keeps unchanged entries

A map is `CURRENT`, `STALE`, `MISSING` or `INVALID`. `eos_activate` must not
claim the project is known when the map is not CURRENT. A missing map is
created from real files; a corrupt map is rejected, never trusted.

Commands:
  create  --project <id> [--force]
  verify  --project <id> [--json]
  update  --project <id>
  excerpt --project <id> [--max-lines N]
  status  --project <id> [--json]
  selftest
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _eos_paths as ep  # noqa: E402
import impact as impact_tool  # noqa: E402

SCHEMA = 1
KIND = "project_map"
MAX_FILES = 30000
SRC_EXT = (".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue", ".svelte", ".astro",
           ".mq4", ".mq5", ".mqh", ".pine", ".go", ".rs", ".java", ".kt", ".kts", ".scala",
           ".groovy", ".cs", ".fs", ".vb", ".razor", ".c", ".cc", ".cpp", ".cxx", ".h", ".hh",
           ".hpp", ".m", ".mm", ".swift", ".dart", ".ino", ".php", ".rb", ".ex", ".exs", ".erl",
           ".hs", ".clj", ".lua", ".pl", ".pm", ".r", ".jl", ".zig", ".sol", ".sql", ".graphql",
           ".proto", ".prisma", ".sh", ".ps1", ".tf", ".gd", ".html", ".css", ".scss")
SKIP = {"Pods", "DerivedData", "bower_components", "htmlcov", "obj",
        ".git", ".venv", ".venv-win", ".venv-qc", "venv", "node_modules", "__pycache__",
        "site-packages", "dist", "build", "target", "graphify-out", ".pytest_cache",
        "backups", ".agents", ".eos", ".opencode", ".claude", ".codex"}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def map_hash(value: dict) -> str:
    return hashlib.sha256(canonical({k: v for k, v in value.items() if k != "map_sha256"})).hexdigest().upper()


def sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def read_json(path: str):
    with ep.open_text(path, "utf-8-sig") as handle:
        return json.load(handle)


def write_json(path: str, value) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = ep.temp_name(path)
    with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, indent=2, ensure_ascii=True)
        handle.write("\n")
    ep.replace(tmp, path)


def registry_dir(workspace: str) -> str:
    local = os.path.join(workspace, ".agents", "registry")
    return local if os.path.isdir(local) else ep.REGISTRY


def resolve_root(project: str, workspace: str, explicit_path: str = "") -> tuple:
    """Find a project root for registered and discovered projects alike."""
    if explicit_path:
        root = os.path.normpath(os.path.join(workspace, explicit_path))
        if os.path.isdir(root):
            return root, {"id": project, "path": explicit_path}
        if project.startswith("auto-"):
            # Not created yet, or created under its real (non-ASCII) name.
            root = ep.auto_project_root(project, workspace)
            return root, {"id": project, "path": explicit_path, "discovered": True}
        raise SystemExit(f"BLOCKED: project path does not exist: {root}")
    path = os.path.join(registry_dir(workspace), "PROJECT_PROFILES.json")
    if os.path.isfile(path):
        data = read_json(path)
        for profile in data.get("profiles", []):
            if profile.get("id") == project:
                return os.path.normpath(os.path.join(workspace, profile.get("path", ""))), profile
    for candidate in (os.path.join(workspace, ".agents", "registry", "PROJECTS.local.json"),
                      os.path.join(workspace, ".eos", "projects.json")):
        if not os.path.isfile(candidate):
            continue
        try:
            data = read_json(candidate)
        except (OSError, json.JSONDecodeError):
            continue
        projects = data.get("projects") if isinstance(data, dict) else data
        for item in projects or []:
            if item.get("id") == project:
                root = os.path.normpath(os.path.join(workspace, item.get("path", "")))
                if os.path.isdir(root):
                    return root, item
    if project.startswith("auto-") and os.path.isdir(workspace):
        root = ep.auto_project_root(project, workspace)
        return root, {"id": project, "path": os.path.relpath(root, workspace).replace("\\", "/"),
                      "discovered": True}
    marker = os.path.join(workspace, ".eos", "project.json")
    if os.path.isfile(marker):
        try:
            data = read_json(marker)
        except (OSError, json.JSONDecodeError):
            data = {}
        if str(data.get("id") or "") == project:
            return os.path.abspath(workspace), {"id": project, "path": ".", "identity": True}
    raise SystemExit(f"BLOCKED: unknown project '{project}' (not registered or discovered)")


def project_root(project: str, workspace: str, explicit_path: str = "") -> tuple:
    return resolve_root(project, workspace, explicit_path)


def store_path(workspace: str, project: str) -> str:
    return os.path.join(workspace, ".agents", "evidence", "map", project, "PROJECT_MAP.json")


def git_state(root: str) -> dict:
    import subprocess
    def run(args):
        try:
            return subprocess.run(["git", "-C", root, *args], capture_output=True,
                                  text=True, timeout=15).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return ""
    head = run(["rev-parse", "HEAD"])
    branch = run(["rev-parse", "--abbrev-ref", "HEAD"])
    dirty = bool(run(["status", "--porcelain=v1"]))
    return {"head": head, "branch": branch, "dirty": dirty}


def skip_dir(name: str) -> bool:
    """Dependencies, build output, caches and tool state: never a project's own
    source. Dot folders (.next, .gradle, .dart_tool, .terraform ...) are tool state."""
    return name in SKIP or name.startswith((".", "_backup"))


def mappable(rel: str) -> bool:
    """One rule for the full walk and the incremental update. Two rules made a
    written file appear, or not, depending on which one saw it last, and the map
    then read STALE after the first write of a Go, Rust, Java, C or Vue file."""
    parts = rel.split("/")
    return (parts[-1].lower().endswith(SRC_EXT)
            and not any(part == ".." or skip_dir(part) for part in parts[:-1]))


# A file whose mtime is this old when hashed can be trusted by size and mtime.
# A younger one may change again inside the clock tick, so it is always hashed.
SETTLED_NS = 2_000_000_000


def fingerprint(path: str) -> dict:
    before = os.stat(path)
    value = {"sha256": sha256_file(path), "bytes": before.st_size}
    if time.time_ns() - before.st_mtime_ns > SETTLED_NS:
        value["mtime_ns"] = before.st_mtime_ns
    return value


def unchanged(path: str, meta: dict) -> bool:
    stat = os.stat(path)
    if meta.get("mtime_ns") == stat.st_mtime_ns and meta.get("bytes") == stat.st_size:
        return True
    return sha256_file(path) == meta.get("sha256")


def tail_index(module_to_file: dict) -> dict:
    """First module per last dotted segment. Scanning every module for every
    import was quadratic in the size of the project."""
    tails = {}
    for module, rel in module_to_file.items():
        tails.setdefault(module.rsplit(".", 1)[-1], rel)
    return tails


def source_files(root: str) -> list:
    found = []
    shallow = ep.is_hub(root)
    for base, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not skip_dir(d))
        if shallow:
            # The hub's own map is its top-level files. Every folder in it is
            # another project: walking them took longer than any gate may wait.
            dirs[:] = []
        for name in sorted(files):
            if name.lower().endswith(SRC_EXT):
                found.append(os.path.relpath(os.path.join(base, name), root).replace("\\", "/"))
                if len(found) >= MAX_FILES:
                    return sorted(found)
    return sorted(found)


JS_IMPORT_RE = re.compile(r"""(?:from\s+|require\s*\(\s*)["']([^"']+)["']""")
JS_DEF_RE = re.compile(r"^\s*(?:export\s+)?(?:async\s+)?(?:function|class|const|let)\s+([A-Za-z_$][\w$]*)", re.M)
MQL_INCLUDE_RE = re.compile(r'^\s*#include\s+[<"]([^>"]+)[>"]', re.M)
MQL_DEF_RE = re.compile(r"^\s*(?:void|int|uint|long|ulong|double|float|bool|string|datetime)\s+"
                        r"([A-Za-z_]\w*)\s*\(", re.M)


JS_EXT = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue", ".svelte")
MQL_EXT = (".mq4", ".mq5", ".mqh")


def parse_js(rel: str, text: str) -> dict:
    return {"module": rel, "parse": "OK" if text else "EMPTY",
            "imports": [{"module": spec, "names": []} for spec in sorted(set(JS_IMPORT_RE.findall(text)))],
            "defs": [{"name": name, "kind": "symbol"} for name in sorted(set(JS_DEF_RE.findall(text)))],
            "dynamic": "import(" in text or "require(" in text}


def parse_mql(rel: str, text: str) -> dict:
    return {"module": rel, "parse": "PARTIAL",
            "imports": [{"module": item, "names": []} for item in sorted(set(MQL_INCLUDE_RE.findall(text)))],
            "defs": [{"name": name, "kind": "function"} for name in sorted(set(MQL_DEF_RE.findall(text)))],
            "dynamic": False}


def parser_of(rel: str) -> str:
    low = rel.lower()
    return ("python-ast" if low.endswith(".py") else "js-regex-v1" if low.endswith(JS_EXT) else
            "mql-lexical-v1" if low.endswith(MQL_EXT) else "")


# Reading a file costs milliseconds on a machine with an on-access scanner, so a
# large tree is read in parallel, once per file, and never past this limit: the
# caller is a gate that will be killed. What was not reached is fingerprinted by
# size and mtime, reported, and read by later refreshes.
BUILD_BUDGET_S = 35


def scan_file(root: str, rel: str, old: dict, known_module: dict | None, deadline: float) -> tuple:
    """(fingerprint, parsed module or None)."""
    path = os.path.join(root, rel)
    try:
        stat = os.stat(path)
    except OSError:
        return {"sha256": "", "bytes": 0}, None
    parser = parser_of(rel)
    wanted = bool(parser) and not (parser == "python-ast" and impact_tool.excluded(rel))
    meta = old.get(rel) or {}
    if meta.get("sha256") and meta.get("mtime_ns") == stat.st_mtime_ns \
            and meta.get("bytes") == stat.st_size and (known_module or not wanted):
        return meta, known_module
    if time.monotonic() > deadline:
        return {"sha256": "", "bytes": stat.st_size, "mtime_ns": stat.st_mtime_ns}, None
    if not wanted or stat.st_size > impact_tool.MAX_FILE_BYTES:
        try:
            return fingerprint(path), (known_module if not wanted else
                                       None if parser == "python-ast" else
                                       (parse_js if parser == "js-regex-v1" else parse_mql)(rel, ""))
        except OSError:
            return {"sha256": "", "bytes": stat.st_size}, None
    try:
        with open(path, "rb") as handle:
            data = handle.read()
    except OSError:
        return {"sha256": "", "bytes": stat.st_size}, None
    value = {"sha256": hashlib.sha256(data).hexdigest().upper(), "bytes": len(data)}
    if time.time_ns() - stat.st_mtime_ns > SETTLED_NS and len(data) == stat.st_size:
        value["mtime_ns"] = stat.st_mtime_ns
    if known_module and value["sha256"] == meta.get("sha256"):
        return value, known_module
    text = data.decode("utf-8-sig", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    if parser == "python-ast":
        return value, impact_tool.parse_python(rel, text) if text else None
    return value, (parse_js if parser == "js-regex-v1" else parse_mql)(rel, text)


def resolve_js(root: str, from_rel: str, spec: str, known=None) -> str:
    if not spec.startswith("."):
        return ""
    base = os.path.dirname(from_rel)
    target = os.path.normpath(os.path.join(base, spec)).replace("\\", "/")
    for ext in ("", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", "/index.ts", "/index.js"):
        candidate = target + ext
        if candidate in known if known is not None else os.path.isfile(os.path.join(root, candidate)):
            return candidate
    return ""


def build(project: str, workspace: str, previous: dict | None = None,
          project_path: str = "") -> dict:
    root, profile = project_root(project, workspace, project_path)
    # A new project in a hub has no folder until its first write creates it.
    if not os.path.isdir(root) and not project.startswith("auto-"):
        raise SystemExit(f"BLOCKED: project path does not exist: {root}")
    files = source_files(root)
    # A refresh reads and parses only what changed.
    old, known_modules = {}, {}
    if previous:
        old = (previous.get("sources") or {}).get("files") or {}
        mark = "dynamic import/getattr: "
        dynamic = {str(item)[len(mark):] for item in previous.get("unknowns") or []
                   if str(item).startswith(mark)}
        for item in previous.get("modules") or []:
            rel = item.get("path")
            known_modules[rel] = {"module": item.get("module"), "parse": item.get("parse"),
                                  "imports": item.get("imports") or [],
                                  "defs": item.get("defs") or [], "dynamic": rel in dynamic}
    deadline = time.monotonic() + BUILD_BUDGET_S
    hashes, py, js, mql, unread = {}, {}, {}, {}, 0
    groups = {"python-ast": py, "js-regex-v1": js, "mql-lexical-v1": mql}

    def scan(rel):
        return scan_file(root, rel, old, known_modules.get(rel), deadline)

    with ThreadPoolExecutor(max_workers=min(32, 4 * (os.cpu_count() or 4))) as pool:
        for rel, (meta, info) in zip(files, pool.map(scan, files)):
            hashes[rel] = meta
            unread += not meta["sha256"]
            if info:
                groups[parser_of(rel)][rel] = info
    known = set(files)
    index = {**py, **js, **mql}
    modules = []
    module_to_file = {}
    for rel, info in index.items():
        module_to_file[info.get("module", rel)] = rel
    tails = tail_index(module_to_file)
    edges = []
    unknowns = []
    tests = []
    contracts = []
    for rel, info in sorted(index.items()):
        module = info.get("module", "")
        parser = ("python-ast" if rel in py else
                  "js-regex-v1" if rel in js else
                  "mql-lexical-v1" if rel in mql else "none")
        parse_state = info.get("parse")
        if parser != "python-ast" and parse_state in ("OK", "EMPTY"):
            # A regex/lexical adapter is not a parser: it must never be
            # reported as a complete parse.
            parse_state = "PARTIAL"
        modules.append({
            "path": rel, "module": module, "parser": parser, "parse": parse_state,
            "imports": [{"module": item.get("module"), "names": item.get("names") or []}
                        for item in (info.get("imports") or [])],
            "defs": [{"name": item.get("name"), "kind": item.get("kind")}
                     for item in (info.get("defs") or [])],
        })
        if parse_state == "PARTIAL":
            unknowns.append(f"lexical/partial parser only: {rel}")
        elif parse_state not in ("OK", "EMPTY"):
            unknowns.append(f"parse failed: {rel}")
        if info.get("dynamic"):
            unknowns.append(f"dynamic import/getattr: {rel}")
        tail = module.rsplit(".", 1)[-1] if module else ""
        for imp in info.get("imports") or []:
            target = imp.get("module") or ""
            target_file = module_to_file.get(target)
            if not target_file and target.startswith("."):
                target_file = resolve_js(root, rel, target, known)
            if not target_file and target:
                target_tail = target.replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[-1]
                target_file = tails.get(target_tail)
            if target_file and target_file != rel:
                edges.append({"from": rel, "to": target_file, "kind": "import",
                              "confidence": "HIGH" if target_file == module_to_file.get(target) else "MEDIUM",
                              "evidence": f"{rel}: imports {target}"})
        if impact_tool.testish(rel):
            tests.append({"path": rel, "reason": "test file"})
        api_ish = any(token in rel.lower() for token in
                      ("route", "schema", "contract", "api", "endpoint", "bridge", "protocol"))
        if api_ish:
            for item in info.get("defs") or []:
                if not str(item.get("name", "")).startswith("_"):
                    contracts.append({"path": rel, "symbol": item.get("name"),
                                      "kind": "exported_api", "confidence": "MEDIUM"})

    topology, topology_used = impact_tool.load_topology(project, "")
    components = []
    if topology:
        for component in topology.get("components", []):
            components.append({"id": component.get("id"), "kind": component.get("kind"),
                               "process": component.get("process"),
                               "confidence": component.get("confidence", "UNKNOWN")})
    else:
        unknowns.append("runtime topology is missing for this project")

    coverage = {
        "ast": "FULL" if py else "NONE",
        "js": "PARTIAL" if js else "NONE",
        "mql": "PARTIAL" if mql else "NONE",
        "lexical": "PARTIAL",
        "topology": "DECLARED" if topology else "MISSING",
        "graphify": "MISSING (provider not installed)",
    }
    supported = set(py) | set(js) | set(mql)
    unsupported = [rel for rel in files if rel not in supported]
    if unread:
        unknowns.append(f"{unread} source file(s) not read within {BUILD_BUDGET_S}s; a refresh continues")
    if unsupported:
        unknowns.append(f"{len(unsupported)} source file(s) have no parser adapter")
    if not files:
        coverage_state = "NONE"
    elif py and not js and not mql and not unsupported and not unknowns and topology:
        coverage_state = "FULL"
    else:
        coverage_state = "PARTIAL"
    if len(files) >= MAX_FILES:
        unknowns.append(f"source file list truncated at {MAX_FILES}")

    map_value = {
        "schema": SCHEMA, "kind": KIND, "project": project,
        "project_path": profile.get("path", ""),
        "generated_at": utc_now(),
        "mode": "incremental" if previous else "full",
        "previous_map_sha256": (previous or {}).get("map_sha256", ""),
        "git": git_state(root),
        "sources": {"count": len(files), "files": hashes},
        "modules": modules,
        "edges": edges,
        "tests": tests,
        "contracts": contracts,
        "components": components,
        "parsers": {
            "python-ast": len(py), "js-regex-v1": len(js), "mql-lexical-v1": len(mql),
            "unsupported": len(unsupported),
        },
        "coverage": coverage,
        "coverage_state": coverage_state,
        "unknowns": unknowns,
        "dirty_files": [],
        "dirty_at": "",
        "topology": {"used": bool(topology),
                     "path": ep.store_path(topology_used, workspace) if topology else ""},
    }
    if previous:
        # Keep the previous map identity for a traceable incremental update.
        map_value["created_at"] = previous.get("created_at") or map_value["generated_at"]
    else:
        map_value["created_at"] = map_value["generated_at"]
    map_value["map_sha256"] = map_hash(map_value)
    return map_value


def verify(project: str, workspace: str) -> dict:
    path = store_path(workspace, project)
    if not os.path.isfile(path):
        return {"state": "MISSING", "project": project, "path": path,
                "reasons": ["no project map has been created"]}
    try:
        value = read_json(path)
    except ValueError as exc:
        # Cut short by a crash or a full disk. The map is derived: build it again.
        return {"state": "MISSING", "project": project, "path": path,
                "reasons": [f"map is unreadable: {exc}"]}
    except OSError as exc:
        return {"state": "INVALID", "project": project, "path": path,
                "reasons": [f"map is unreadable: {exc}"]}
    if value.get("schema") != SCHEMA or value.get("kind") != KIND:
        return {"state": "INVALID", "project": project, "path": path,
                "reasons": ["wrong schema or kind"]}
    if map_hash(value) != value.get("map_sha256"):
        return {"state": "INVALID", "project": project, "path": path,
                "reasons": ["map hash mismatch (edited outside this tool)"]}
    root, _ = project_root(project, workspace, value.get("project_path", ""))
    try:
        current_git = git_state(root)
    except (OSError, SystemExit) as exc:
        return {"state": "INVALID", "project": project, "path": path,
                "reasons": [f"cannot read git state: {exc}"]}
    reasons = []
    recorded_git = value.get("git") or {}
    if recorded_git.get("head") != current_git.get("head"):
        reasons.append("git HEAD changed")
    if (recorded_git.get("branch") or "") != (current_git.get("branch") or ""):
        reasons.append("git branch changed")
    if bool(recorded_git.get("dirty")) != bool(current_git.get("dirty")):
        reasons.append("worktree dirty state changed")
    if value.get("dirty_files"):
        reasons.append(f"post-write dirty files: {', '.join(value['dirty_files'][:10])}")
    recorded_files = set((value.get("sources") or {}).get("files", {}))
    current_files = set(source_files(root))
    new_files = sorted(current_files - recorded_files)
    missing_files = sorted(recorded_files - current_files)
    if new_files:
        reasons.append(f"new files since the map: {', '.join(new_files[:10])}")
    if missing_files:
        reasons.append(f"deleted/renamed files since the map: {', '.join(missing_files[:10])}")
    changed = [f"new: {rel}" for rel in new_files[:20]] + \
              [f"missing: {rel}" for rel in missing_files[:20]]
    for rel, meta in (value.get("sources") or {}).get("files", {}).items():
        full = os.path.join(root, rel)
        if rel not in current_files:
            # A path the walk no longer lists was reported above.
            continue
        try:
            if not unchanged(full, meta):
                changed.append(f"changed: {rel}")
        except OSError:
            changed.append(f"unreadable: {rel}")
    if changed:
        reasons.extend(changed[:20])
    state = "CURRENT" if not reasons else "STALE"
    return {"state": state, "project": project, "path": path, "reasons": reasons,
            "changed_files": changed[:50], "map": value}


def excerpt(project: str, workspace: str, max_lines: int = 30) -> str:
    result = verify(project, workspace)
    lines = [f"map: {result['state']} ({result.get('path')})"]
    if result["state"] in ("MISSING", "INVALID", "STALE"):
        lines.extend(f"  reason: {reason}" for reason in result.get("reasons", [])[:5])
        return "\n".join(lines[:max_lines])
    value = result["map"]
    lines.append(f"  git: {value['git'].get('branch')} @ {value['git'].get('head', '')[:10]} "
                 f"dirty={value['git'].get('dirty')}")
    lines.append(f"  sources: {value['sources']['count']} files  modules={len(value['modules'])} "
                 f"edges={len(value['edges'])} tests={len(value['tests'])} "
                 f"contracts={len(value['contracts'])}")
    lines.append("  coverage: " + ", ".join(f"{k}={v}" for k, v in value["coverage"].items()))
    components = [f"{c['id']}({c.get('process')})" for c in value["components"][:6]]
    if components:
        lines.append("  components: " + ", ".join(components))
    if value["contracts"]:
        lines.append("  contracts: " + ", ".join(
            f"{c['path']}::{c['symbol']}" for c in value["contracts"][:6]))
    if value["unknowns"]:
        lines.append("  unknowns:")
        lines.extend(f"    - {item}" for item in value["unknowns"][:5])
    return "\n".join(lines[:max_lines])


def parse_entry(root: str, rel: str):
    parser = parser_of(rel)
    if not parser:
        return None
    text = impact_tool.read_text(os.path.join(root, rel))
    if parser == "js-regex-v1":
        return parse_js(rel, text)
    if parser == "mql-lexical-v1":
        return parse_mql(rel, text)
    if not text:
        return {"module": rel, "parse": "EMPTY", "imports": [], "defs": [], "dynamic": False}
    return impact_tool.parse_python(rel, text)


def update_files(project: str, workspace: str, files: list) -> dict:
    """Serialise incremental writers on one map. Without the lock two
    post-writes read the same base and the second silently drops the first
    change (lost update)."""
    path = store_path(workspace, project)
    try:
        handle = ep.acquire_file_lock(path + ".lock", timeout=15)
    except TimeoutError:
        return {"ok": False, "reason": "map is locked by another writer"}
    try:
        return _update_files(project, workspace, files)
    finally:
        ep.unlock_handle(handle)
        try:
            os.close(handle)
        except OSError:
            pass


def _update_files(project: str, workspace: str, files: list) -> dict:
    """File-level incremental update. Only the changed files are parsed; import
    edges are recomputed from the stored module table."""
    path = store_path(workspace, project)
    if not os.path.isfile(path):
        return {"ok": False, "reason": "map missing"}
    value = read_json(path)
    if map_hash(value) != value.get("map_sha256"):
        return {"ok": False, "reason": "map corrupt"}
    root, _ = project_root(project, workspace, value.get("project_path", ""))
    root_real = os.path.realpath(root)
    sources = dict((value.get("sources") or {}).get("files") or {})
    modules = {item["path"]: item for item in value.get("modules") or []}
    tests = {item["path"]: item for item in value.get("tests") or []}
    contracts = [item for item in value.get("contracts") or []]
    unknowns = list(value.get("unknowns") or [])
    changed, problems, skipped = [], [], []

    for raw in files:
        absolute = os.path.realpath(os.path.abspath(os.path.join(workspace, raw)))
        if not (absolute == root_real or absolute.startswith(root_real + os.sep)):
            problems.append(f"outside the project: {raw}")
            continue
        rel = os.path.relpath(absolute, root).replace("\\", "/")
        entry = parse_entry(root, rel) if os.path.isfile(absolute) else None
        if rel not in sources and (not mappable(rel) or not os.path.isfile(absolute)
                                   or len(sources) >= MAX_FILES
                                   or (ep.is_hub(root) and "/" in rel)):
            # Evidence, artifacts and logs live inside the project tree but are
            # not project sources. They dirty the tree; they must not pollute the
            # module table.
            skipped.append(rel)
            continue
        changed.append(rel)
        contracts = [item for item in contracts if item.get("path") != rel]
        tests.pop(rel, None)
        unknowns = [item for item in unknowns if rel not in item]
        if not os.path.isfile(absolute):
            sources.pop(rel, None)
            modules.pop(rel, None)
            continue
        sources[rel] = fingerprint(absolute)
        if entry:
            parser = ("python-ast" if rel.endswith(".py") else
                      "js-regex-v1" if rel.lower().endswith((".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue", ".svelte")) else
                      "mql-lexical-v1")
            parse_state = entry.get("parse")
            if parser != "python-ast" and parse_state in ("OK", "EMPTY"):
                parse_state = "PARTIAL"
            modules[rel] = {
                "path": rel, "module": entry.get("module") or rel,
                "parser": parser,
                "parse": parse_state,
                "imports": entry.get("imports") or [],
                "defs": entry.get("defs") or [],
            }
            if parse_state == "PARTIAL":
                unknowns.append(f"lexical/partial parser only: {rel}")
            elif parse_state not in ("OK", "EMPTY"):
                unknowns.append(f"parse failed: {rel}")
            if entry.get("dynamic"):
                unknowns.append(f"dynamic import/getattr: {rel}")
            if impact_tool.testish(rel):
                tests[rel] = {"path": rel, "reason": "test file"}
            if any(token in rel.lower() for token in
                   ("route", "schema", "contract", "api", "endpoint", "bridge", "protocol")):
                for item in entry.get("defs") or []:
                    if not str(item.get("name", "")).startswith("_"):
                        contracts.append({"path": rel, "symbol": item.get("name"),
                                          "kind": "exported_api", "confidence": "MEDIUM"})
        else:
            modules.pop(rel, None)

    module_to_file = {item.get("module", rel): rel for rel, item in modules.items()}
    tails = tail_index(module_to_file)
    known = set(sources)
    edges = []
    for rel, item in modules.items():
        module = item.get("module", rel)
        for imp in item.get("imports") or []:
            target = imp.get("module") or ""
            target_file = module_to_file.get(target)
            if not target_file and target.startswith("."):
                target_file = resolve_js(root, rel, target, known)
            if not target_file and target:
                target_tail = target.replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[-1]
                target_file = tails.get(target_tail)
            if target_file and target_file != rel:
                edges.append({"from": rel, "to": target_file, "kind": "import",
                              "confidence": "HIGH" if target_file == module_to_file.get(target) else "MEDIUM",
                              "evidence": f"{rel}: imports {target}"})

    parsers = {"python-ast": 0, "js-regex-v1": 0, "mql-lexical-v1": 0, "unsupported": 0}
    for item in modules.values():
        parsers[item.get("parser") or "unsupported"] = parsers.get(item.get("parser") or "unsupported", 0) + 1
    parsers["unsupported"] = len([rel for rel in sources if rel not in modules])
    coverage = dict(value.get("coverage") or {})
    coverage["ast"] = "FULL" if parsers["python-ast"] else "NONE"
    coverage["js"] = "PARTIAL" if parsers["js-regex-v1"] else "NONE"
    coverage["mql"] = "PARTIAL" if parsers["mql-lexical-v1"] else "NONE"
    if not sources:
        coverage_state = "NONE"
    elif parsers["python-ast"] and not parsers["js-regex-v1"] and not parsers["mql-lexical-v1"] \
            and not parsers["unsupported"] and not unknowns and (value.get("topology") or {}).get("used"):
        coverage_state = "FULL"
    else:
        coverage_state = "PARTIAL"

    value.update({
        "generated_at": utc_now(), "mode": "incremental",
        "git": git_state(root),
        "sources": {"count": len(sources), "files": dict(sorted(sources.items()))},
        "modules": list(modules.values()),
        "edges": edges,
        "tests": list(tests.values()),
        "contracts": contracts,
        "parsers": parsers,
        "coverage": coverage,
        "coverage_state": coverage_state,
        "unknowns": sorted(set(unknowns)),
        "dirty_files": [],
        "dirty_at": "",
    })
    value["map_sha256"] = map_hash(value)
    write_json(path, value)
    epoch = os.path.join(workspace, ".agents", "state", "context.epoch")
    os.makedirs(os.path.dirname(epoch), exist_ok=True)
    with open(epoch, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(utc_now() + " incremental " + str(len(changed)) + "\n")
    return {"ok": True, "changed": changed, "problems": problems,
            "skipped": skipped, "coverage_state": coverage_state,
            "edges": len(edges)}


def mark_dirty(project: str, workspace: str, files: list) -> dict:
    """Serialise dirty marking on the same map lock as the incremental update."""
    path = store_path(workspace, project)
    try:
        handle = ep.acquire_file_lock(path + ".lock", timeout=15)
    except TimeoutError:
        return {"ok": False, "reason": "map is locked by another writer"}
    try:
        return _mark_dirty(project, workspace, files)
    finally:
        ep.unlock_handle(handle)
        try:
            os.close(handle)
        except OSError:
            pass


def _mark_dirty(project: str, workspace: str, files: list) -> dict:
    """Mark changed files without a full rebuild. The next preflight/write gate
    sees a non-empty dirty set and refreshes before a risky write."""
    path = store_path(workspace, project)
    if not os.path.isfile(path):
        return {"ok": False, "reason": "map missing"}
    value = read_json(path)
    if map_hash(value) != value.get("map_sha256"):
        return {"ok": False, "reason": "map corrupt"}
    root, _ = project_root(project, workspace, value.get("project_path", ""))
    dirty = set(value.get("dirty_files") or [])
    for raw in files:
        absolute = os.path.realpath(os.path.abspath(os.path.join(workspace, raw)))
        if not (absolute == os.path.realpath(root) or
                absolute.startswith(os.path.realpath(root) + os.sep)):
            continue
        dirty.add(os.path.relpath(absolute, root).replace("\\", "/"))
    value["dirty_files"] = sorted(dirty)
    value["dirty_at"] = utc_now()
    value["map_sha256"] = map_hash(value)
    write_json(path, value)
    epoch = os.path.join(workspace, ".agents", "state", "context.epoch")
    os.makedirs(os.path.dirname(epoch), exist_ok=True)
    with open(epoch, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(utc_now() + " " + str(len(value["dirty_files"])) + "\n")
    return {"ok": True, "dirty_files": value["dirty_files"]}


def ensure(project: str, workspace: str, project_path: str = "") -> dict:
    """Bring the map up to the files. Writers of one map take turns, and a file
    that lands while it is being built is picked up by another round."""
    result = verify(project, workspace)
    for attempt in range(4):
        if result["state"] not in ("MISSING", "STALE"):
            return result
        try:
            handle = ep.acquire_file_lock(store_path(workspace, project) + ".lock", timeout=60)
        except TimeoutError:
            return result
        try:
            result = verify(project, workspace)
            if result["state"] in ("MISSING", "STALE"):
                value = build(project, workspace, result.get("map"), project_path)
                write_json(store_path(workspace, project), value)
                result = verify(project, workspace)
        finally:
            ep.unlock_handle(handle)
            try:
                os.close(handle)
            except OSError:
                pass
    return result


def cmd_ensure(args) -> int:
    workspace = ep.resolve_workspace(args.workspace)
    result = ensure(args.project, workspace, args.project_path)
    print(f"{result['state']}: {args.project} ({result.get('path')})")
    for reason in result.get("reasons", [])[:10]:
        print(f"  - {reason}")
    return 0 if result["state"] == "CURRENT" else 1


def cmd_touch(args) -> int:
    workspace = ep.resolve_workspace(args.workspace)
    result = mark_dirty(args.project, workspace, args.file or [])
    if not result.get("ok"):
        print(f"BLOCKED: {result.get('reason')}")
        return 1
    print(f"DIRTY: {args.project} ({len(result['dirty_files'])} file(s))")
    return 0


def cmd_create(args) -> int:
    workspace = ep.resolve_workspace(args.workspace)
    path = store_path(workspace, args.project)
    if os.path.isfile(path) and not args.force:
        result = verify(args.project, workspace)
        print(f"{result['state']}: map already exists at {path}")
        for reason in result.get("reasons", [])[:5]:
            print(f"  - {reason}")
        return 0 if result["state"] == "CURRENT" else 1
    value = build(args.project, workspace, None, getattr(args, "project_path", ""))
    write_json(path, value)
    print(f"MAP: {args.project} {value['mode']} ({value['sources']['count']} sources, "
          f"{len(value['edges'])} edges, {len(value['unknowns'])} unknowns)")
    print(f"  path: {path}")
    return 0


def cmd_update(args) -> int:
    workspace = ep.resolve_workspace(args.workspace)
    path = store_path(workspace, args.project)
    previous = None
    if os.path.isfile(path):
        try:
            previous = read_json(path)
            if map_hash(previous) != previous.get("map_sha256"):
                print("BLOCKED: existing map is corrupt; use create --force")
                return 1
        except (OSError, json.JSONDecodeError):
            print("BLOCKED: existing map is unreadable; use create --force")
            return 1
    value = build(args.project, workspace, previous, getattr(args, "project_path", ""))
    write_json(path, value)
    print(f"MAP: {args.project} updated ({value['mode']})")
    return 0


def cmd_verify(args) -> int:
    workspace = ep.resolve_workspace(args.workspace)
    result = verify(args.project, workspace)
    if args.json:
        print(json.dumps({k: result[k] for k in ("state", "project", "path", "reasons")},
                         ensure_ascii=True))
    else:
        print(f"{result['state']}: {args.project}")
        for reason in result.get("reasons", [])[:20]:
            print(f"  - {reason}")
    return 0 if result["state"] == "CURRENT" else 1


def cmd_excerpt(args) -> int:
    workspace = ep.resolve_workspace(args.workspace)
    print(excerpt(args.project, workspace, args.max_lines))
    return 0


def cmd_status(args) -> int:
    workspace = ep.resolve_workspace(args.workspace)
    result = verify(args.project, workspace)
    print(json.dumps({k: result[k] for k in ("state", "project", "path", "reasons")},
                     ensure_ascii=True) if args.json else
          f"{result['state']}: {args.project} ({result['path']})")
    return 0 if result["state"] == "CURRENT" else 1


def selftest() -> int:
    cases = []

    def case(name):
        def wrap(fn):
            cases.append((name, fn))
            return fn
        return wrap

    def fixture() -> str:
        root = tempfile.mkdtemp(prefix="eos-map-")
        registry = os.path.join(root, ".agents", "registry")
        os.makedirs(registry)
        with open(os.path.join(registry, "PROJECT_PROFILES.json"), "w",
                  encoding="utf-8", newline="\n") as handle:
            json.dump({"profiles": [{"id": "demo", "path": "proj"}]}, handle)
        project = os.path.join(root, "proj")
        os.makedirs(os.path.join(project, "tests"))
        with open(os.path.join(project, "b.py"), "w", encoding="utf-8", newline="\n") as handle:
            handle.write("def helper():\n    return 1\n")
        with open(os.path.join(project, "a.py"), "w", encoding="utf-8", newline="\n") as handle:
            handle.write("from b import helper\n\ndef run():\n    return helper()\n")
        with open(os.path.join(project, "tests", "test_a.py"), "w",
                  encoding="utf-8", newline="\n") as handle:
            handle.write("from a import run\n\ndef test_run():\n    assert run() == 1\n")
        return root

    @case("a missing map is created from real files")
    def _():
        root = fixture()
        assert cmd_create(argparse.Namespace(project="demo", workspace=root, force=False)) == 0
        result = verify("demo", root)
        assert result["state"] == "CURRENT", result
        assert result["map"]["sources"]["count"] == 3, result["map"]["sources"]
        assert len(result["map"]["edges"]) >= 1, result["map"]["edges"]
        return "created"

    @case("a changed source makes the map STALE")
    def _():
        root = fixture()
        cmd_create(argparse.Namespace(project="demo", workspace=root, force=False))
        with open(os.path.join(root, "proj", "a.py"), "a", encoding="utf-8") as handle:
            handle.write("\n# changed\n")
        result = verify("demo", root)
        assert result["state"] == "STALE", result
        return "stale"

    @case("an incremental update restores CURRENT")
    def _():
        root = fixture()
        cmd_create(argparse.Namespace(project="demo", workspace=root, force=False))
        with open(os.path.join(root, "proj", "a.py"), "a", encoding="utf-8") as handle:
            handle.write("\n# changed\n")
        assert cmd_update(argparse.Namespace(project="demo", workspace=root)) == 0
        assert verify("demo", root)["state"] == "CURRENT"
        return "current"

    @case("a JS adapter is reported PARTIAL, never a full parse")
    def _():
        root = fixture()
        with open(os.path.join(root, "proj", "app.js"), "w",
                  encoding="utf-8", newline="\n") as handle:
            handle.write("export function go() { return 1 }\n")
        assert cmd_create(argparse.Namespace(project="demo", workspace=root,
                                             force=False)) == 0
        value = read_json(store_path(root, "demo"))
        js = [item for item in value["modules"] if item["path"] == "app.js"][0]
        assert js["parse"] == "PARTIAL", js
        assert value["coverage"]["js"] == "PARTIAL", value["coverage"]
        assert value["coverage_state"] == "PARTIAL", value["coverage_state"]
        return "honest coverage"

    @case("a Git branch change makes the map STALE")
    def _():
        import subprocess

        root = fixture()
        project = os.path.join(root, "proj")

        def git(*args):
            return subprocess.run(["git", "-C", project, *args],
                                  capture_output=True, text=True, timeout=30)

        git("init")
        git("config", "user.email", "eos@test")
        git("config", "user.name", "eos")
        git("add", ".")
        git("commit", "-m", "init")
        assert cmd_create(argparse.Namespace(project="demo", workspace=root,
                                             force=False)) == 0
        assert verify("demo", root)["state"] == "CURRENT"
        git("checkout", "-b", "other")
        result = verify("demo", root)
        assert result["state"] == "STALE", result
        assert any("git branch changed" in reason for reason in result["reasons"]), result
        return "branch invalidated"

    @case("a held map lock serialises a second writer")
    def _():
        import subprocess
        import time as clock

        root = fixture()
        assert cmd_create(argparse.Namespace(project="demo", workspace=root,
                                             force=False)) == 0
        map_file = store_path(root, "demo")
        handle = ep.acquire_file_lock(map_file + ".lock", timeout=5)
        tools = os.path.dirname(os.path.abspath(__file__))
        script = (
            "import sys, time;"
            f"sys.path.insert(0, r'{tools}');"
            "import project_map as pm;"
            "t = time.time();"
            f"r = pm.update_files('demo', r'{root}', ['proj/a.py']);"
            "print('%.2f' % (time.time() - t), r.get('ok'))"
        )
        child = subprocess.Popen([sys.executable, "-c", script],
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 text=True)
        clock.sleep(1.2)
        assert child.poll() is None, "the second writer finished while the lock was held"
        ep.unlock_handle(handle)
        os.close(handle)
        out = child.communicate(timeout=120)[0]
        assert child.returncode == 0, out
        return "lock honoured"

    @case("two real writers do not lose each other's update")
    def _():
        import subprocess

        root = fixture()
        assert cmd_create(argparse.Namespace(project="demo", workspace=root,
                                             force=False)) == 0
        for index in range(10):
            with open(os.path.join(root, "proj", f"f{index}.py"), "w",
                      encoding="utf-8", newline="\n") as handle:
                handle.write(f"x = {index}\n")
        tools = os.path.dirname(os.path.abspath(__file__))

        def run(indices):
            files = ",".join(f"'proj/f{index}.py'" for index in indices)
            script = (
                "import sys;"
                f"sys.path.insert(0, r'{tools}');"
                "import project_map as pm;"
                f"files = [{files}];"
                f"results = [pm.update_files('demo', r'{root}', [item]) for item in files];"
                "print(all(item.get('ok') for item in results))"
            )
            return subprocess.Popen([sys.executable, "-c", script],
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True)

        first = run(range(0, 5))
        second = run(range(5, 10))
        outputs = [first.communicate(timeout=120)[0], second.communicate(timeout=120)[0]]
        assert first.returncode == 0 and second.returncode == 0, outputs
        value = read_json(store_path(root, "demo"))
        names = set(value["sources"]["files"])
        missing = [f"f{index}.py" for index in range(10)
                   if f"f{index}.py" not in names]
        assert not missing, missing
        return "no lost update"

    @case("an unregistered project is mapped from an explicit path")
    def _():
        root = fixture()
        assert cmd_create(argparse.Namespace(project="newproj", workspace=root, force=False,
                                            project_path="proj")) == 0
        result = verify("newproj", root)
        assert result["state"] == "CURRENT", result
        assert result["map"]["project_path"] == "proj"
        return "discovered"

    @case("a new file in a dirty tree makes the map STALE")
    def _():
        root = fixture()
        cmd_create(argparse.Namespace(project="demo", workspace=root, force=False,
                                      project_path=""))
        with open(os.path.join(root, "proj", "c.py"), "w", encoding="utf-8") as handle:
            handle.write("def new_one():\n    return 1\n")
        result = verify("demo", root)
        assert result["state"] == "STALE", result
        assert any("new files" in reason for reason in result["reasons"]), result["reasons"]
        return "new file"

    @case("post-write touch marks dirty and blocks CURRENT")
    def _():
        root = fixture()
        cmd_create(argparse.Namespace(project="demo", workspace=root, force=False,
                                      project_path=""))
        assert mark_dirty("demo", root, ["proj/a.py"])["ok"] is True
        result = verify("demo", root)
        assert result["state"] == "STALE", result
        assert any("dirty" in reason for reason in result["reasons"]), result["reasons"]
        return "dirty"

    @case("a tampered map is INVALID")
    def _():
        root = fixture()
        cmd_create(argparse.Namespace(project="demo", workspace=root, force=False))
        path = store_path(root, "demo")
        data = read_json(path)
        data["modules"].append({"path": "evil.py"})
        write_json(path, data)
        assert verify("demo", root)["state"] == "INVALID"
        return "rejected"

    @case("an unknown project is BLOCKED, not guessed")
    def _():
        root = fixture()
        try:
            build("nope", root)
        except SystemExit:
            return "blocked"
        raise AssertionError("unknown project was accepted")

    passed = failed = 0
    for name, fn in cases:
        try:
            detail = fn()
            passed += 1
            print(f"PASS  {name}  [{detail}]")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"FAIL  {name}: {type(exc).__name__}: {exc}")
    print(f"\n{passed}/{len(cases)} cases passed")
    return 0 if failed == 0 else 1


def main() -> int:
    parser = argparse.ArgumentParser(prog="project_map.py", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--workspace")
    p = sub.add_parser("create", parents=[common])
    p.add_argument("--project", required=True)
    p.add_argument("--project-path", default="")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_create)
    p = sub.add_parser("update", parents=[common])
    p.add_argument("--project", required=True)
    p.add_argument("--project-path", default="")
    p.set_defaults(func=cmd_update)
    p = sub.add_parser("ensure", parents=[common])
    p.add_argument("--project", required=True)
    p.add_argument("--project-path", default="")
    p.set_defaults(func=cmd_ensure)
    p = sub.add_parser("touch", parents=[common])
    p.add_argument("--project", required=True)
    p.add_argument("--file", action="append", default=[])
    p.set_defaults(func=cmd_touch)
    p = sub.add_parser("verify", parents=[common])
    p.add_argument("--project", required=True)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_verify)
    p = sub.add_parser("excerpt", parents=[common])
    p.add_argument("--project", required=True)
    p.add_argument("--max-lines", type=int, default=30)
    p.set_defaults(func=cmd_excerpt)
    p = sub.add_parser("status", parents=[common])
    p.add_argument("--project", required=True)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_status)
    p = sub.add_parser("selftest")
    p.set_defaults(func=lambda _args: selftest())
    args = parser.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
