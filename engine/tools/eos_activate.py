#!/usr/bin/env python3
"""Build the EOS context block for a host session.

Why this exists
---------------
The user should be able to work in the host's own Plan or Build mode and still
get EOS intelligence: the project, the applicable rules, the relevant skills,
the smallest competent specialist set, the gate that will judge the result and
the host's permission boundaries. Selecting "Chief Architect" by hand for every
task was the thing this replaces.

The block is deliberately *lazy*: names, paths and one-line reasons only. The
full instruction text of hundreds of skills never enters the model context; a skill is
read when the task actually needs it.

Usage
-----
    python eos_activate.py --task "the demo project has an entry bug" [--project id]
                            [--host opencode] [--max-skills 6] [--json]

Exit codes: 0 = context produced, 1 = the task could not be routed,
2 = the engine could not produce a context block at all.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _eos_paths as ep  # noqa: E402
import eos_discipline  # noqa: E402

# Roles that may be selected for a task, in the order EOS prefers them. The
# list is the *candidate* set; the router decides which of them are needed.
ROLE_HINTS = [
    ("architect", "design, structure, blast radius, approach comparison"),
    ("implementer", "code change inside the authorised workspace"),
    ("reviewer", "independent adversarial review of a change"),
    ("verifier", "run the quality gate and report the artifact"),
    ("security-auditor", "secret, dependency, installer and release security"),
    ("test-engineer", "test design and test execution"),
    ("performance-engineer", "profiling and measured performance work"),
    ("evidence-analyst", "provenance and evidence-chain claims"),
]

MAX_BLOCK_CHARS = 6000


def load_json(path: str, default=None):
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        return default


def route(task: str) -> dict:
    """Route the task with the project's own router."""
    import subprocess

    router = os.path.join(ep.ENGINE_ROOT, "router", "route_task.py")
    if not os.path.isfile(router):
        return {}
    workspace = ep.resolve_workspace()
    cwd = Path.cwd().resolve()
    if not cwd.is_relative_to(Path(workspace).resolve()):
        cwd = workspace
    try:
        proc = subprocess.run(
            [sys.executable, router, "--task-stdin", "--root", workspace, "--cwd", str(cwd)],
            input=task, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=120, cwd=workspace,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    if proc.returncode != 0:
        return {}
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError:
        return {}


def skills_for(task: str, project: str, limit: int) -> list:
    """The skill names that are relevant to this task, with their reason."""
    import subprocess

    tool = os.path.join(ep.ENGINE_ROOT, "tools", "skill_index.py")
    if not os.path.isfile(tool):
        return []
    cmd = [sys.executable, tool, "resolve", "--task", task, "-k", str(limit)]
    if project:
        cmd += ["--project", project]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0:
        return []
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return []
    out = []
    for entry in data.get("chosen", []):
        out.append({
            "name": entry.get("name"),
            "path": entry.get("path"),
            "trust": entry.get("trust"),
            "score": entry.get("score"),
            "reason": "skill-index-ranking",
        })
    return out


def gate_for(project: str) -> dict:
    """The gate suite that will judge a change in this project.

    Prefer a real suite over a self-test fixture. `blocked`, `pass`, `fail` and
    their siblings exist to test the gate itself; suggesting one as the project
    gate would be a false instruction.
    """
    import workspace_trust as trust  # noqa: PLC0415
    state, path = trust.registry_file(ep.resolve_workspace(), "GATES.json")
    if state == "unapproved":
        return {"suite": "", "description": "workspace GATES.json is not approved; "
                                            "a person runs: eos trust approve"}
    gates = load_json(path, {}) or {}
    suites = ((gates.get("projects") or {}).get(project) or {}).get("suites") or {}
    fixtures = {"pass", "fail", "mixed", "timeout", "blocked", "missing_binary",
                "optional_failure"}
    preferred = {
        "eos": ("vnext", "engine", "regression", "security"),
    }.get(project, ())
    for name in preferred:
        suite = suites.get(name) or {}
        if (suite.get("commands") or []) and suite.get("status") != "NOT_CONFIGURED":
            return {"suite": name, "description": (suite.get("description") or "")[:160]}
    for name, suite in sorted(suites.items()):
        if name in fixtures:
            continue
        if (suite.get("commands") or []) and suite.get("status") != "NOT_CONFIGURED":
            return {"suite": name, "description": (suite.get("description") or "")[:160]}
    for name, suite in sorted(suites.items()):
        if suite.get("status") == "NOT_CONFIGURED":
            return {"suite": name, "status": "NOT_CONFIGURED",
                    "description": (suite.get("description") or "")[:160]}
    return {}


def rules_files(workspace: str) -> list:
    """The rule files the host will read for this project."""
    found = []
    for name in ("AGENTS.md", "CLAUDE.md", "GEMINI.md"):
        path = os.path.join(workspace, name)
        if os.path.isfile(path):
            found.append(name)
    return found


def nexus_metadata(ctx):
    project_path = ctx.get("project_path")
    resolved = bool(ctx.get("project") and project_path and os.path.isdir(os.path.join(ctx["workspace"], project_path)))
    return {"routed": ctx["route_available"], "resolved": resolved,
            "skills": [{"name": skill["name"], "reason": skill.get("reason")}
                       for skill in ctx["skills"] if skill.get("name")],
            "agents": list(ctx.get("specialists") or [])}


def build(task: str, project: str, host: str, max_skills: int, session: str = "") -> dict:
    workspace = ep.resolve_workspace()
    discipline = eos_discipline.describe(ep.ENGINE_ROOT)
    routed = route(task)
    resolved = routed.get("resolved") or {}
    resolved_project = project or resolved.get("project_id") or ""
    risk = routed.get("risk") or {}
    kg = bool(routed.get("kg_required"))

    # The router already resolves the skills for the task, with the trust label
    # and the reason. A second ranking pass would only produce a second answer
    # to the same question.
    router_skills = routed.get("skills") or {}
    primary = [s for s in (router_skills.get("primary") or [])][:max_skills]
    ranked = {e.get("name"): e for e in (router_skills.get("ranked") or []) if isinstance(e, dict)}
    skill_list = [
        {
            "name": name,
            "trust": (ranked.get(name) or {}).get("trust"),
            "path": (ranked.get(name) or {}).get("path"),
            "reason": (router_skills.get("selection_reasons") or {}).get(name),
            "reasons": (ranked.get(name) or {}).get("reasons"),
        }
        for name in primary
    ]
    if not routed:
        skill_list = skills_for(task, resolved_project, max_skills)

    agents = routed.get("agents") or {}
    selected = [a for a in (agents.get("specialists") or [])]
    not_needed = [a for a in (agents.get("not_needed") or [])]
    orchestrator = agents.get("orchestrator") or "host-session"
    rationale = agents.get("rationale") or {}

    gate = gate_for(resolved_project) if resolved_project else {}

    preflight_ctx = {}
    try:
        import preflight as pf
        project_path = resolved.get("path") or ""
        cwd = os.path.join(workspace, project_path) if project_path else workspace
        preflight_ctx = pf.run(task, workspace, resolved_project, cwd, session, use_route=False)
    except Exception as exc:  # noqa: BLE001 - activation must not crash the host
        preflight_ctx = {"verdict": "UNKNOWN",
                         "error": f"{type(exc).__name__}: {exc}"}

    return {
        "task": task,
        "workspace": workspace,
        "project": resolved_project or None,
        "project_path": resolved.get("path"),
        "project_source": resolved.get("source"),
        "tech": resolved.get("tech") or [],
        "confidence": resolved.get("confidence") or "UNKNOWN",
        "risk": risk.get("level") or "unknown",
        "risk_gate": (risk.get("policy") or {}).get("gate"),
        "kg_required": kg,
        "kg_reason": routed.get("kg_reason"),
        "domains": routed.get("domains") or [],
        "rules": rules_files(workspace),
        "skills": skill_list,
        "suppressed_skills": router_skills.get("suppressed") or [],
        "orchestrator": orchestrator,
        "specialists": selected,
        "not_needed": not_needed,
        "rationale": rationale,
        "roles": [{"name": n, "purpose": p} for n, p in ROLE_HINTS],
        "gate": gate,
        "session": session,
        "preflight": preflight_ctx,
        "session": session,
        "route_available": bool(routed),
        "discipline": discipline,
        "host": host,
        "engine": ep.ENGINE_ROOT,
    }


def render(ctx: dict) -> str:
    """The block that is injected into the host session.

    Bounded on purpose: a context block that grows with the skill library is
    how an agent framework becomes unusable.
    """
    lines = ["<eos-context>"]
    engine_tools = os.path.join(str(ctx.get("engine") or ""), "tools")
    project = ctx.get("project")
    if project:
        lines.append(f"project: {project} (matched by {ctx.get('project_source') or 'unknown'})"
                     + f" | risk: {ctx.get('risk')}"
                     + (f" | gate policy: {ctx.get('risk_gate')}" if ctx.get("risk_gate") else "")
                     + (" | knowledge-graph work required" if ctx.get("kg_required") else ""))
    else:
        lines.append(f"project: unresolved (routing did not match a known project) | risk: {ctx.get('risk')}")
    if ctx.get("domains"):
        lines.append("domains: " + ", ".join(ctx["domains"][:8]))
    if ctx.get("tech"):
        lines.append("tech: " + ", ".join(str(item) for item in ctx["tech"][:8]))
    preflight = ctx.get("preflight") or {}
    if preflight:
        map_state = (preflight.get("map") or {}).get("state", "UNKNOWN")
        work = preflight.get("work") or {}
        edr_ctx = preflight.get("edr") or {}
        lines.append(f"preflight: {preflight.get('verdict')} | map={map_state} | "
                     f"work={work.get('state', 'UNKNOWN')} | edr={edr_ctx.get('state', 'UNKNOWN')}")
        if work.get("task"):
            # Bounded: a long earlier request must not push everything else out.
            lines.append(f"work: {str(work.get('task'))[:300]} [{work.get('state')}] "
                         f"next: {work.get('next_action') or 'UNKNOWN'}")
        if work.get("objective"):
            # The workspace-relative form is the one the guard recognises unprompted.
            local = os.path.basename(str(ctx.get("engine") or "")) == ".agents"
            work_state = ("python .agents/tools/work_state.py" if local
                          else 'python "' + os.path.join(engine_tools, "work_state.py") + '"')
            lines.extend(work["objective"])
            lines.append(
                "  if the user's message continues this objective, work through its items in the same "
                "turn; a different explicit request, a stop instruction, a risk gate or a human "
                "approval always comes first. An unticked item may already be done: check before "
                "redoing it. Valid reasons to stop: all items done, a human decision is required, or "
                "a concrete blocker with its error text. Estimated session capacity, context size or "
                "'next block' is not one: the host compacts context. After each item run "
                f"{work_state} objective checkpoint --project {project} "
                f"--session {ctx.get('session') or '<id>'} --done <N> --next <text>; "
                "split work you discover into items with objective checkpoint --add <item>; "
                "end with objective done --evidence <gate artifact, closed decision or test output>, "
                "or abandon --reason when the user drops it.")
        for blocker in (preflight.get("blockers") or [])[:3]:
            lines.append(f"preflight blocker: {blocker}")
        excerpt = (preflight.get("map") or {}).get("excerpt") or ""
        if excerpt:
            lines.extend("  " + row for row in excerpt.splitlines()[:12])
    if ctx.get("rules"):
        lines.append("rules in effect: " + ", ".join(ctx["rules"]))
    if ctx.get("skills"):
        names = ", ".join(
            s["name"] + (f" ({s['trust']})" if s.get("trust") else "")
            for s in ctx["skills"][:8]
        )
        lines.append("relevant skills: " + names)
        lines.append("  selection is not usage: if a skill is required, read only its SKILL.md "
                     "with the host read/skill tool; the guard records the read. If not required, "
                     "record an explicit SKIPPED reason with "
                     f'python "{engine_tools}\\skill_usage.py" skipped --skill <name> --reason <why>. '
                     "Do not load every skill.")
        for skill in ctx["skills"][:3]:
            if skill.get("path"):
                lines.append(f"  skill source: {skill['name']} -> {skill['path']}")
    if ctx.get("specialists"):
        lines.append("orchestrator: host session (EOS Core coordinates; no Chief mode required)")
        lines.append("specialists to use: " + ", ".join(ctx["specialists"]))
        purposes = {r["name"]: r["purpose"] for r in ctx["roles"]}
        rationale = ctx.get("rationale") or {}
        lines.append("why: " + "; ".join(
            f"{name}={rationale.get(name) or purposes.get(name) or 'needed for this task'}"
            for name in ctx["specialists"]
        ))
    if ctx.get("not_needed"):
        lines.append("not needed for this task: " + ", ".join(ctx["not_needed"]))
    if ctx.get("gate"):
        if ctx["gate"].get("status") == "NOT_CONFIGURED":
            lines.append(f"gate: {ctx['gate']['suite']} is NOT_CONFIGURED - report BLOCKED, never PASS")
        else:
            if ctx["gate"].get("suite"):
                lines.append(f"gate for this project: eos gate run --project {ctx['project']} "
                             f"--suite {ctx['gate']['suite']} --session <your session id>")
            else:
                lines.append(f"gate: {ctx['gate'].get('description') or 'no suite available'}")
    lines.append("scope input: every approved path must be workspace-relative; "
                 "pass multiple paths as repeated --scope arguments or a JSON scope array, "
                 "never as a comma-joined string")
    lines.append("recovery after BLOCKED: run "
                 f'python "{engine_tools}\\recovery.py" diagnose --path <path> --task <task>; '
                 "apply only the returned safe next step, retry at most twice, preserve sealed "
                 "EDR history, and never bypass another session's ownership, a reviewer, or a "
                 "CRITICAL human gate")
    lines.append("permissions: only the implementer may write; the others are read-only")
    lines.append("write gate: EOS prepares the EDR automatically; ATOMIC is auto-approved, "
                 "STANDARD needs specialist review, CRITICAL needs a human")
    lines.append("completion: `completion.py check --project <id> --task <text> --decision <edr-id>`; the id "
                 "names a decision record whose status is closed (CLOSED is a status, not an id), plus a "
                 "PASS gate and tool/skill evidence")
    lines.append("review: STANDARD/CRITICAL must record inspected and not-inspected surfaces, "
                 "falsification tests and unknown dispositions (`review_contract.py check`); "
                 "zero open blockers alone is not completion")
    if "implementer" in (ctx.get("specialists") or []):
        lines.append("procedure: use the specialists above, delegate the change to the implementer, "
                     "review it, then verify with the gate")
    lines.append("a PASS claim requires a gate artifact; an agent's own statement is never evidence")
    if not {"implementer", "test-engineer"} & set(ctx.get("specialists") or []):
        lines.append("no writer was selected for this request; the write gate still applies to any edit")
    lines.append("</eos-context>")
    block = "\n".join(lines)
    if len(block) > MAX_BLOCK_CHARS:
        block = block[: MAX_BLOCK_CHARS - 20] + "\n...(truncated)</eos-context>"
    return eos_discipline.render(ctx.get("discipline") or {}) + "\n" + block


def main() -> int:
    ap = argparse.ArgumentParser(prog="eos_activate.py")
    ap.add_argument("--task", default="")
    ap.add_argument("--task-file", default="",
                    help="read the task from a file (the host plugin uses this so that a "
                         "task with quotes or shell characters never reaches a command line)")
    ap.add_argument("--project", default="")
    ap.add_argument("--host", default="opencode")
    ap.add_argument("--session", default="")
    ap.add_argument("--max-skills", type=int, default=6)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--nexus-metadata", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args()

    task = args.task
    if not task and args.task_file:
        try:
            with open(args.task_file, "r", encoding="utf-8", errors="replace") as fh:
                task = fh.read()
        except OSError as exc:
            print(f"BLOCKED: cannot read the task file: {exc}")
            return 2
    task = (task or "").strip()

    if not task:
        print("BLOCKED: empty task")
        return 1
    ctx = build(task, args.project, args.host, max(1, args.max_skills), args.session)
    if args.json:
        print(json.dumps(ctx, indent=2, ensure_ascii=False))
    else:
        if args.nexus_metadata:
            print("EOS_NEXUS_V1 " + json.dumps(nexus_metadata(ctx)))
        print(render(ctx))
    return 0


if __name__ == "__main__":
    sys.exit(main())
