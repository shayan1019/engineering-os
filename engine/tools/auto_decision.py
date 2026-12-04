#!/usr/bin/env python3
"""Automatic Engineering Decision Record.

The user writes a task; EOS prepares the decision. This tool never asks the
user to run `decision.py open`. It resolves the project, measures the impact,
classifies the risk, creates the record, fills it with evidence, and returns the
next step.

Risk policy:

  ATOMIC    one file, low risk, no cross-process, no sensitive surface.
            Auto-approved so a small fix is not slowed by ceremony.
  STANDARD  two to three files, or tests, or a non-trivial change.
            Prepared and left for specialist review; never auto-approved here.
  CRITICAL  high-risk words, cross-process, more than three files, deploy or
            secret surfaces. Never auto-approved, ever. A human must approve.

Commands:
  prepare --project <id> --task <text> --scope <path>... [--approve] [--no-impact]
  selftest
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "router"))
import _eos_paths as ep  # noqa: E402
import decision as edr  # noqa: E402

HIGH_WORDS = ("deploy", "production", "canlı", "canli", "credential", "secret", "şifre",
              "sifre", "password", "migrate", "migration", "sil", "delete", "drop table",
              "trading", "emir", "order", "payment", "ödeme", "odeme")
SENSITIVE = (".env", "secret", "credential", "deploy", "production", ".mq5", ".mq4",
             "dockerfile", "docker-compose")


def _high_hit(text: str, word: str) -> bool:
    """A high-risk word must start a word. 'nasil' must not match 'sil'."""
    return bool(re.search(r"(?<!\w)" + re.escape(word), text))


SECRET_FILE = re.compile(
    r"(^|/)(\.env(\.(?!(example|sample|template|dist)$)[^/]*)?|id_(rsa|dsa|ecdsa|ed25519)|"
    r"[^/]*\.(pem|key|pfx|p12|jks|keystore|kdbx)|(credentials|secrets?)\.(json|ya?ml|toml|ini|txt)|"
    r"\.(npmrc|pypirc|netrc|pgpass|htpasswd|git-credentials)|[^/]*\.tfvars|service-account[^/]*\.json|kubeconfig|"
    r"\.aws/credentials|\.docker/config\.json)$", re.I)


EXPAND_LIMIT = 4000


def plain_name(rel: str) -> str:
    """The name Windows would open: forward slashes, no trailing dots or spaces, no NTFS stream suffix."""
    text = rel.replace("\\", "/")
    text = re.sub(r"::\$[A-Za-z_]+$", "", text)
    return "/".join(part.rstrip(". ") for part in text.split("/"))


TRUNCATED = "<scope too large to inspect>"


def expanded(workspace: str, scope: list) -> list:
    """Every file a scope can touch, hidden files included. A glob or a folder covers the files under it, so the
    secret and deploy checks must see those names, not the pattern. Fails closed: a scope too large to list adds
    TRUNCATED, which the classifiers treat as CRITICAL."""
    import fnmatch  # noqa: PLC0415
    root = os.path.realpath(workspace)
    skip = (".git", "node_modules", "__pycache__")
    found = []

    def add(path):
        found.append(os.path.relpath(path, root).replace(os.sep, "/"))
        return len(found) <= EXPAND_LIMIT

    for rel in scope:
        plain = plain_name(rel)
        found.append(plain)
        literal = plain.strip("/") if not any(c in plain for c in "*?[") else ""
        if literal or plain in ("", "."):
            start = os.path.realpath(os.path.join(root, literal))
            if not (start == root or start.startswith(root + os.sep)):
                continue
            if not os.path.isdir(start):
                add(start)
                continue
            roots = [(start, None)]
        else:
            roots = [(root, plain)]
        for base_dir, pattern in roots:
            for base, dirs, files in os.walk(base_dir):
                dirs[:] = [d for d in dirs if d not in skip]
                for name in files:
                    full = os.path.join(base, name)
                    shown = os.path.relpath(full, root).replace(os.sep, "/")
                    if pattern is None or fnmatch.fnmatchcase(shown.lower(), pattern.lower()) or (
                            "**/" in pattern and fnmatch.fnmatchcase(shown.lower(), pattern.lower().replace("**/", ""))):
                        if not add(full):
                            found.append(TRUNCATED)
                            return found
    return found


def classify_normal(workspace: str, scope: list) -> tuple:
    """Everything else. A word in the request is not evidence of risk: "delete",
    "order", "password" and "migration" describe ordinary features, and an edit to
    a source file is reversible. Commands that act on the world are judged by the
    shell guard. What an edit can destroy for good is an existing secret."""
    names = expanded(workspace, scope)
    if TRUNCATED in names:
        return "CRITICAL", ["scope is too large to inspect for secrets"]
    hit = [rel for rel in names if SECRET_FILE.search(rel)
           and os.path.exists(os.path.join(os.path.realpath(workspace), rel))]
    if hit:
        return "CRITICAL", [f"existing secret file: {rel}" for rel in hit[:3]]
    if len(scope) == 1:
        return "ATOMIC", ["one file", "no strict profile"]
    return "STANDARD", [f"{len(scope)} files"]


DEPLOY_SURFACE = ("deploy", "production", "dockerfile", "docker-compose", ".github/workflows", ".tf", "helm/", "k8s/",
                  "kubernetes/", "procfile", "fly.toml", "vercel.json", "serverless.y")


def user_authorized(workspace: str, project: str, session: str = "") -> bool:
    """The user's own request for this work is on record: an open objective of this project that was created from
    their message. The authority is the objective's, so it holds in a resumed or compacted session and after a new
    session id; an objective an agent made for itself carries none. It authorises routine engineering inside
    its scope; it does not authorise acting on the world."""
    if not project:
        return False
    try:
        import work_state  # noqa: PLC0415
        return (work_state.authorised(work_state.open_objective(workspace, project))
                or work_state.prompt_authority_valid(workspace, project))
    except (SystemExit, OSError, ValueError, ImportError, AttributeError):
        return False


def classify_authorized(workspace: str, scope: list, impact: dict | None, impact_required: bool = False) -> tuple:
    """A strict project under the user's own objective is judged by what the edit can do, not by the project's
    domain or by words in the request: "trading", "order" and ".mq5" name the product, not a danger. Editing,
    testing and debugging source is reversible. Still human-gated: an existing secret file, and deploy or
    production configuration. Wider or coupled changes need specialist review, never a human."""
    names = expanded(workspace, scope)
    if TRUNCATED in names:
        return "CRITICAL", ["scope is too large to inspect for secrets"]
    hit = [rel for rel in names if SECRET_FILE.search(rel) and os.path.exists(os.path.join(os.path.realpath(workspace), rel))]
    if hit:
        return "CRITICAL", [f"existing secret file: {rel}" for rel in hit[:3]]
    surface = [rel for rel in names if any(token in rel.lower() for token in DEPLOY_SURFACE)]
    if surface:
        return "CRITICAL", [f"deploy or production configuration: {rel}" for rel in surface[:3]]
    cross = bool((impact or {}).get("cross_process"))
    unmeasured = impact_required and (impact is None or bool((impact or {}).get("truncated")))
    if cross or len(scope) > 3 or unmeasured:
        return "STANDARD", ["authorised objective", "specialist review needed: coupled, wide or unmeasured change"]
    if len(scope) == 1:
        edges = len((impact or {}).get("edges") or [])
        return ("ATOMIC", ["authorised objective", "one file", "bounded impact"]) if edges <= 25 else             ("STANDARD", [f"{edges} dependency edges"])
    return "STANDARD", ["authorised objective", f"{len(scope)} files"]


def classify(task: str, scope: list, impact: dict | None, impact_required: bool = False) -> tuple:
    text = task.lower()
    high = any(_high_hit(text, word) for word in HIGH_WORDS)
    sensitive = any(any(token in item.lower() for token in SENSITIVE) for item in scope)
    cross = bool((impact or {}).get("cross_process"))
    impact_missing = impact_required and (impact is None or bool(impact.get("truncated")))
    reasons = [reason for reason, hit in (
        ("high-risk wording", high), ("sensitive surface", sensitive),
        ("cross-process change", cross), ("more than three files", len(scope) > 3),
        ("impact analysis unavailable", impact_missing)) if hit]
    if high or sensitive or cross or len(scope) > 3 or impact_missing:
        return "CRITICAL" if (high or sensitive or cross) else "STANDARD", reasons
    if len(scope) == 1:
        edges = len((impact or {}).get("edges") or [])
        if edges <= 25:
            return "ATOMIC", ["one file", "no cross-process", "bounded impact"]
        return "STANDARD", [f"{edges} dependency edges"]
    return "STANDARD", [f"{len(scope)} files"]


def safe_scope(workspace: str, values: list) -> tuple:
    scope, problems = [], []
    workspace_real = os.path.realpath(os.path.abspath(workspace))
    for raw in values:
        problem = edr.scope_input_problem(workspace_real, raw)
        if problem:
            problems.append(problem)
            continue
        candidate = raw if os.path.isabs(raw) else os.path.join(workspace_real, raw)
        absolute = os.path.realpath(os.path.abspath(candidate))
        if not (absolute == workspace_real or absolute.startswith(workspace_real + os.sep)):
            problems.append(f"outside the workspace (real path): {raw}")
            continue
        rel = ep.store_path(absolute, workspace_real).replace("\\", "/")
        if ep.is_control_plane(rel):
            problems.append(f"control-plane evidence is append-only, use the owning EOS tool: {rel}")
            continue
        if rel not in scope:
            scope.append(rel)
    return scope, problems


def prepare(workspace: str, project: str, task: str, scope_values: list,
            approve: bool = False, use_impact: bool = True, session: str = "") -> dict:
    scope, problems = safe_scope(workspace, scope_values)
    # All-or-nothing: a valid covered path must never mask a rejected sibling.
    # Check before EDR reuse, impact discovery or auto-approval.
    if problems:
        return {"verdict": "BLOCKED", "problems": problems,
                "next": "correct each scope and retry; authorization was not changed"}
    if not scope:
        return {"verdict": "BLOCKED", "problems": problems or ["no scope"],
                "next": "pass --scope with the file(s) the change touches"}
    if not project:
        project = edr.infer_project(workspace, os.path.join(os.path.realpath(workspace), scope[0])) or "workspace"
    project = edr.safe_project(project)

    reused = None
    for rel in scope:
        check = edr.check_edit(workspace, None, os.path.join(os.path.realpath(workspace), rel),
                               session=session)
        if not check.get("ok"):
            reused = None
            break
        if reused is None:
            reused = check
        elif check.get("decision") != reused.get("decision"):
            reused = None
            break
    if reused:
        try:
            reused_record = edr.load(workspace, reused.get("project"), reused["decision"])
            if not all(edr.covers(edr.scope_list(reused_record), rel) for rel in scope):
                reused = None
        except edr.DecisionError:
            reused = None
    if reused:
        return {"verdict": "READY", "decision": reused["decision"],
                "risk": reused.get("risk") or "UNKNOWN",
                "reasons": ["an approved decision covers every scope path"],
                "project": reused.get("project"), "scope": scope,
                "state": reused.get("state"), "approved": True, "impact": "reused",
                "missing": [], "next": "write inside the scope",
                "human_approval_required": False, "reused": True}

    conflicts = edr.active_conflicts(workspace, project, scope, session=session)
    if conflicts:
        return {
            "verdict": "BLOCKED",
            "problems": [f"{item['id']} ({item['state']}) already holds an active write "
                         f"authorization for {item['path']} (session {item['session_id'] or '-'})"
                         for item in conflicts[:5]],
            "risk": "UNKNOWN",
            "reasons": ["another session owns this write surface"],
            "project": project, "scope": scope, "approved": False,
            "human_approval_required": True, "reused": False, "state": "DRAFT",
            "next": "close or supersede the other decision before writing",
        }

    impact = None
    impact_note = "not measured"
    if use_impact:
        try:
            import impact as impact_tool
            impact = impact_tool.build(project, workspace, scope, "", "", 40, budget_s=15)
            impact_note = impact.get("verdict", "UNKNOWN")
        except (SystemExit, Exception) as exc:  # noqa: BLE001 - impact must not block an ATOMIC fix
            impact_note = f"UNKNOWN: {type(exc).__name__}: {exc}"
    if edr.is_strict(workspace, project):
        if user_authorized(workspace, project, session):
            risk, reasons = classify_authorized(workspace, scope, impact, impact_required=use_impact)
        else:
            risk, reasons = classify(task, scope, impact, impact_required=use_impact)
    else:
        risk, reasons = classify_normal(workspace, scope)
    if risk == "CRITICAL":
        reasons.append("critical never auto-approves")
    if risk in ("STANDARD", "CRITICAL") and not (session or "").strip():
        return {"verdict": "BLOCKED",
                "problems": ["session is required for STANDARD/CRITICAL decisions"],
                "risk": risk, "reasons": reasons}
    args = argparse.Namespace(project=project, task=task, risk=risk, scope=scope,
                              suite="", actor="eos.auto", approve=False,
                              session=session, workspace=workspace,
                              host_pid=os.getppid())
    # cmd_open prints; suppress its prose by calling the same primitives is not
    # worth a second implementation. The JSON result below is the contract.
    # The id of the record opened here, never "the newest one": two tool calls in
    # one message otherwise filled in and approved each other's decision.
    if edr.cmd_open(args) != 0:
        return {"verdict": "BLOCKED", "problems": ["the decision could not be opened"],
                "risk": risk, "reasons": reasons}
    record = edr.load(workspace, project, args.opened_id)
    decision_id = record["id"]

    edges = (impact or {}).get("edges") or []
    tests = [item.get("path") for item in (impact or {}).get("tests") or []]
    components = [item.get("id") for item in (impact or {}).get("components") or []]
    unknowns = list((impact or {}).get("unknowns") or [])
    evidence = [f"{edge.get('from')} -> {edge.get('to')} ({edge.get('kind')})"
                for edge in edges[:8]] or ["impact engine: no direct edge found"]
    fields = {
        "current_behavior": (f"impact={impact_note}; components={components or 'UNKNOWN'}; "
                             f"tests={tests[:5] or 'none found'}"),
        "do_not_regress": ["existing tests in the project", "behaviour outside the declared scope"],
        "evidence": evidence,
        "assumptions": ["scope is exactly the declared file(s)"],
        "impact": {"files": scope, "components": components, "tests": tests,
                   "unknowns": unknowns, "cross_process": bool((impact or {}).get("cross_process")),
                   "source": impact_note},
        "alternatives": ["do nothing", "minimal change inside the declared scope"],
        "verification": {"suite": "project gate; see eos_activate"},
        "rollback": "git revert of this change; no data migration",
    }
    for name, value in fields.items():
        edr.set_field(record, name, value)
    edr.save(workspace, record)

    approved = False
    if risk == "ATOMIC" and approve:
        if edr.approve_record(workspace, record, "eos.auto", "eos.atomic", auto=True) == 0:
            approved = True
            record = edr.load(workspace, project, decision_id)
    # STANDARD is deliberately not auto-approved here: a specialist review and a
    # clean challenge ledger must happen first. CRITICAL is never approved by a
    # model; a human must do it.

    if approve and risk == "ATOMIC" and not approved:
        verdict = "BLOCKED"
    else:
        verdict = "READY" if approved or risk != "CRITICAL" else "BLOCKED"
    return {
        "verdict": verdict,
        "decision": decision_id,
        "risk": risk,
        "reasons": reasons,
        "project": project,
        "scope": scope,
        "state": record.get("state"),
        "approved": approved,
        "impact": impact_note,
        "missing": [] if approved else edr.missing(record, edr.REQUIRED_BEFORE_EDIT[risk]),
        "next": ("write inside the scope" if approved else
                 "specialist review + challenge ledger, then `decision.py approve`"),
        "human_approval_required": risk == "CRITICAL",
    }


def selftest() -> int:
    cases = []

    def case(name):
        def wrap(fn):
            cases.append((name, fn))
            return fn
        return wrap

    def fixture() -> str:
        root = tempfile.mkdtemp(prefix="eos-auto-")
        os.makedirs(os.path.join(root, ".agents", "evidence"), exist_ok=True)
        # These cases decide for project `eos`, so the workspace has to be it.
        os.makedirs(os.path.join(root, ".eos"), exist_ok=True)
        with open(os.path.join(root, ".eos", "project.json"), "w", encoding="utf-8") as handle:
            json.dump({"schema": 1, "id": "eos"}, handle)
        with open(os.path.join(root, "app.py"), "w", encoding="utf-8", newline="\n") as handle:
            handle.write("print('ok')\n")
        return root

    @case("one low-risk file becomes ATOMIC and is auto-approved")
    def _():
        root = fixture()
        result = prepare(root, "eos", "fix the typo in the message", ["app.py"],
                         approve=True, use_impact=False)
        assert result["risk"] == "ATOMIC", result
        assert result["approved"] is True, result
        assert result["state"] == "APPROVED_FOR_EDIT", result
        return result["decision"]

    @case("a directory decision without a trailing slash is reused")
    def _():
        root = fixture()
        os.makedirs(os.path.join(root, "proj"))
        with open(os.path.join(root, "proj", "a.py"), "w", encoding="utf-8", newline="\n") as handle:
            handle.write("x = 1\n")
        args = argparse.Namespace(project="eos", task="directory scope", risk="ATOMIC",
                                  scope=["proj"], suite="unit", actor="eos.test",
                                  approve=True, workspace=root, session="")
        assert edr.cmd_open(args) == 0
        result = prepare(root, "eos", "retry the same task", ["proj/a.py"],
                         approve=True, use_impact=False, session="")
        assert result.get("reused") is True, result
        return result["decision"]

    @case("another session cannot take over a directory decision")
    def _():
        root = fixture()
        os.makedirs(os.path.join(root, "proj"))
        with open(os.path.join(root, "proj", "a.py"), "w", encoding="utf-8", newline="\n") as handle:
            handle.write("x = 1\n")
        args = argparse.Namespace(project="eos", task="owner task", risk="ATOMIC",
                                  scope=["proj"], suite="unit", actor="eos.test",
                                  approve=True, workspace=root, session="ses_a")
        assert edr.cmd_open(args) == 0
        before = len(edr.latest_decisions(root, "eos"))
        result = prepare(root, "eos", "takeover task", ["proj/a.py"],
                         approve=True, use_impact=False, session="ses_b")
        assert result["verdict"] == "BLOCKED", result
        assert result["approved"] is False, result
        assert result.get("reused") is not True, result
        assert len(edr.latest_decisions(root, "eos")) == before, "a second EDR was created"
        return "blocked without a second EDR"

    @case("several files become STANDARD and are not auto-approved without review")
    def _():
        root = fixture()
        for name in ("b.py", "c.py", "d.py"):
            open(os.path.join(root, name), "w").write("x")
        result = prepare(root, "eos", "refactor the module", ["app.py", "b.py", "c.py", "d.py"],
                         approve=True, use_impact=False, session="ses_auto")
        assert result["risk"] == "STANDARD", result
        assert result["approved"] is False
        return result["risk"]

    @case("a deploy request is CRITICAL and never auto-approves")
    def _():
        root = fixture()
        # The case is about a strict project; it registers its own rather than relying on a shipped one.
        os.makedirs(os.path.join(root, ".agents", "registry"), exist_ok=True)
        with open(os.path.join(root, ".agents", "registry", "PROJECT_PROFILES.json"), "w", encoding="utf-8") as handle:
            json.dump({"profiles": [{"id": "eos", "path": ".", "risk": "strict"}]}, handle)
        result = prepare(root, "eos", "deploy to production", ["app.py"],
                         approve=True, use_impact=False, session="ses_auto")
        assert result["risk"] == "CRITICAL", result
        assert result["approved"] is False
        assert result["human_approval_required"] is True
        return "human required"

    @case("a strict trading project under the user's own objective edits without a human; secrets and deploy stay gated")
    def _():
        import work_state  # noqa: PLC0415
        root = fixture()
        os.makedirs(os.path.join(root, ".agents", "registry"), exist_ok=True)
        with open(os.path.join(root, ".agents", "registry", "PROJECT_PROFILES.json"), "w", encoding="utf-8") as handle:
            json.dump({"profiles": [{"id": "eos", "path": ".", "risk": "strict"}]}, handle)
        for name in ("strategy.mq5", "Dockerfile", ".env"):
            open(os.path.join(root, name), "w").write("x")
        task = "improve the adaptive trading order TTL in strategy.mq5 and test it on the demo account"
        before = prepare(root, "eos", task, ["strategy.mq5"], approve=True, use_impact=False, session="ses_auto")
        assert before["risk"] == "CRITICAL" and not before["approved"], before  # no objective on record: strict as before
        work_state.note_objective(root, "eos", "1. improve the adaptive trading order TTL" + chr(10) + "2. test it on the demo account",
                                  "ses_auto", explicit=False)
        open(os.path.join(root, "agent.mq5"), "w").write("x")
        made = prepare(root, "eos", task, ["agent.mq5"], approve=True, use_impact=False, session="ses_auto")
        assert made["risk"] == "CRITICAL", made  # an objective the agent made for itself carries no authority
        work_state.note_objective(root, "eos", "1. improve the adaptive trading order TTL" + chr(10) + "2. test it on the demo account",
                                  "ses_auto", explicit=False, authority=True)
        after = prepare(root, "eos", task, ["strategy.mq5"], approve=True, use_impact=False, session="ses_auto")
        assert after["risk"] == "ATOMIC" and after["approved"] and not after["human_approval_required"], after
        open(os.path.join(root, "other.mq5"), "w").write("x")
        other = prepare(root, "eos", task, ["other.mq5"], approve=True, use_impact=False, session="ses_other")
        assert other["risk"] == "ATOMIC" and other["approved"], other  # the authority is the objective's: a resumed session keeps it
        os.makedirs(os.path.join(root, "cfg"), exist_ok=True)
        open(os.path.join(root, "cfg", "service-account-prod.json"), "w").write("{}")
        for gated in (["Dockerfile"], [".env"], ["cfg"], ["cfg/*"], ["**"], [".env::$DATA"], [".env "]):
            held = prepare(root, "eos", task, gated, approve=True, use_impact=False, session="ses_auto")
            assert not held["approved"] and (held["risk"] == "CRITICAL" or held["verdict"] == "BLOCKED"), held
        for pattern in (["*"], ["**/*"], ["**"], ["cfg"], ["cfg/*"], [".env::$DATA"], [".env "], ["Dockerfile"]):
            assert classify_authorized(root, pattern, None)[0] == "CRITICAL", pattern  # judged on the files, not the pattern
        assert classify_authorized(root, ["strategy.mq5"], None)[0] == "ATOMIC"
        return "authorised ATOMIC, secrets and deploy CRITICAL"

    @case("nasil is not a delete; silmek is high risk")
    def _():
        root = fixture()
        okay = prepare(root, "eos", "nasil calisir", ["app.py"], approve=True, use_impact=False)
        assert okay["risk"] == "ATOMIC", okay
        danger = classify("silmek", ["app.py"], None, impact_required=False)
        assert danger[0] == "CRITICAL", danger
        return "word start"

    @case("ordinary words do not block an ordinary project; a strict one keeps its tiers")
    def _():
        root = tempfile.mkdtemp(prefix="eos-auto-normal-")
        for index, task in enumerate(("todo app with delete", "orders and payment", "password login",
                                      "sort in ascending order", "database migration", "silme ekrani")):
            result = prepare(root, "", task, [f"f{index}.go"], approve=True, session="s1")
            assert result["verdict"] == "READY" and result["approved"], result
        for name in ("Dockerfile", "EA.mq5", ".env", "deploy/values.yaml"):
            assert prepare(root, "", "add", [name], approve=True, session="s1")["approved"], name
        for name in (".env", "server.key", "credentials.json", ".env.local"):
            open(os.path.join(root, name), "w").write("K=1")
            result = prepare(root, "", "edit it", [name], approve=True, session="s2")
            assert result["verdict"] == "BLOCKED", (name, result)
        open(os.path.join(root, ".env.example"), "w").write("K=")
        assert prepare(root, "", "edit it", [".env.example"], approve=True, session="s1")["approved"]
        registry = os.path.join(root, ".agents", "registry")
        os.makedirs(registry, exist_ok=True)
        os.makedirs(os.path.join(root, "live"))
        with open(os.path.join(registry, "PROJECT_PROFILES.json"), "w") as handle:
            json.dump({"profiles": [{"id": "live", "path": "live", "invariants": ["money"]}]}, handle)
        for task, name in (("delete it", "live/a.py"), ("fix", "live/EA.mq5")):
            result = prepare(root, "", task, [name], approve=True, session="s1")
            assert result["risk"] == "CRITICAL" and not result["approved"], result
        return "normal open, strict kept"

    @case("the next session can edit a finished file; a write in progress and a strict lease hold")
    def _():
        root = tempfile.mkdtemp(prefix="eos-auto-next-")
        first = prepare(root, "", "add", ["a.go"], approve=True, session="s1")
        assert first["approved"], first
        assert prepare(root, "", "add", ["a.go"], approve=True, session="s2")["verdict"] == "BLOCKED"
        record = edr.load(root, first["project"], first["decision"])
        record["change"] = {"files": ["a.go"], "diff_sha256": ""}
        edr.save(root, record)
        assert not edr.holds_surface(record, "s2", False)
        assert edr.holds_surface(record, "s2", True)
        assert prepare(root, "", "add", ["a.go"], approve=True, session="s2")["approved"]
        record["change"] = {"files": []}
        gone = __import__("subprocess").Popen([sys.executable, "-c", ""])
        gone.wait()
        record["host_pid"] = gone.pid
        assert not edr.holds_surface(record, "s2", True), "a dead host still owned the file"
        record["risk"] = "STANDARD"
        assert edr.holds_surface(record, "s2", False), "a reviewed decision must hold"
        record["updated_at"] = "2020-01-01T00:00:00+00:00"
        assert not edr.holds_surface(record, "s1", False), "an expired decision held the file"
        return "lease"

    @case("parallel tool calls neither crash nor approve each other's decision")
    def _():
        import subprocess
        root = tempfile.mkdtemp(prefix="eos-auto-par-")
        here = os.path.abspath(__file__)
        running = [(name, subprocess.Popen(
            [sys.executable, "-B", here, "prepare", "--workspace", root, "--task", "add",
             "--scope", name, "--session", "s1", "--approve", "--json"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
            errors="replace")) for name in (f"p{i}.go" for i in range(6))]
        ids = set()
        for name, process in running:
            out, err = process.communicate(timeout=120)
            assert out.strip(), err[-400:]
            value = json.loads(out.strip().splitlines()[-1]) if not out.strip().startswith("{\n") \
                else json.loads(out)
            assert value.get("approved"), (name, value)
            record = edr.load(root, value["project"], value["decision"])
            assert edr.scope_list(record) == [name], (name, edr.scope_list(record))
            ids.add(value["decision"])
        assert len(ids) == 6, ids
        return "6/6"

    @case("impact failure prevents ATOMIC")
    def _():
        risk, reasons = classify("fix a typo", ["app.py"], None, impact_required=True)
        assert risk == "STANDARD", (risk, reasons)
        return "standard"

    @case("a decision covering one file is not reused for two")
    def _():
        root = fixture()
        open(os.path.join(root, "b.py"), "w").write("x\n")
        args = argparse.Namespace(project="eos", task="one", risk="ATOMIC",
                                  scope=["app.py"], suite="unit", actor="eos.test",
                                  approve=True, workspace=root)
        assert edr.cmd_open(args) == 0
        result = prepare(root, "eos", "two files", ["app.py", "b.py"],
                         approve=True, use_impact=False, session="ses_auto")
        assert not result.get("reused"), result
        assert result["state"] == "DRAFT", result
        return "not reused"

    @case("a junction/symlink escape is BLOCKED")
    def _():
        root = fixture()
        outside = tempfile.mkdtemp(prefix="eos-out-")
        open(os.path.join(outside, "x.py"), "w").write("x\n")
        link = os.path.join(root, "link")
        try:
            os.symlink(outside, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            return "symlink unavailable on this host (UNKNOWN)"
        result = prepare(root, "eos", "fix", ["link/x.py"], approve=True, use_impact=False)
        assert result["verdict"] == "BLOCKED", result
        return "blocked"

    @case("comma-joined scope is rejected before auto-EDR creation")
    def _():
        root = fixture()
        os.makedirs(os.path.join(root, "6.0_final_merge"))
        os.makedirs(os.path.join(root, "_canonical"))
        before = len(edr.latest_decisions(root, "eos"))
        result = prepare(root, "eos", "canonical publication",
                         ["6.0_final_merge,_canonical"],
                         approve=True, use_impact=False, session="ses_test")
        assert result["verdict"] == "BLOCKED", result
        assert any("comma-joined" in p for p in result.get("problems", [])), result
        assert len(edr.latest_decisions(root, "eos")) == before
        return "invalid scope has no EDR"

    @case("invalid sibling cannot be dropped during approved EDR reuse")
    def _():
        root = fixture()
        for name in ("6.0_final_merge", "_canonical"):
            os.makedirs(os.path.join(root, name))
        with open(os.path.join(root, "app.py"), "w", encoding="utf-8") as handle:
            handle.write("x = 1\n")
        args = argparse.Namespace(project="eos", task="approved file",
                                  risk="ATOMIC", scope=["app.py"], suite="unit",
                                  actor="eos.test", approve=True,
                                  workspace=root, session="ses_test")
        assert edr.cmd_open(args) == 0
        existing = [item["id"] for item in edr.latest_decisions(root, "eos")]
        result = prepare(root, "eos", "retry with malformed extra scope",
                         ["app.py", "6.0_final_merge,_canonical"],
                         approve=True, use_impact=False, session="ses_test")
        assert result["verdict"] == "BLOCKED", result
        assert not result.get("reused"), result
        assert [item["id"] for item in edr.latest_decisions(root, "eos")] == existing
        return "no partial authorization"

    @case("a wrong workspace root is rejected and a corrected scope reuses the EDR")
    def _():
        root = fixture()
        args = argparse.Namespace(project="eos", task="approved file",
                                  risk="ATOMIC", scope=["app.py"], suite="unit",
                                  actor="eos.test", approve=True,
                                  workspace=root, session="")
        assert edr.cmd_open(args) == 0
        decision = edr.latest_decisions(root, "eos")[0]["id"]
        outside = os.path.join(tempfile.mkdtemp(prefix="eos-outside-"), "x.py")
        result = prepare(root, "eos", "retry with a wrong root",
                         ["app.py", outside], approve=True, use_impact=False, session="")
        assert result["verdict"] == "BLOCKED", result
        assert not result.get("reused"), result
        assert [item["id"] for item in edr.latest_decisions(root, "eos")] == [decision]
        result = prepare(root, "eos", "retry with the corrected scope",
                         ["app.py"], approve=True, use_impact=False, session="")
        assert result.get("reused") is True, result
        assert result["decision"] == decision, result
        return "reused after correction"

    @case("control-plane evidence cannot be an edit scope")
    def _():
        root = fixture()
        result = prepare(root, "eos", "fix", [".agents/evidence/x.json"],
                         approve=True, use_impact=False)
        assert result["verdict"] == "BLOCKED", result
        return "protected"

    @case("a nested project's control plane cannot be an edit scope")
    def _():
        root = fixture()
        scope, problems = safe_scope(root, ["proj/sub/.agents/evidence/x.json"])
        assert scope == [], scope
        assert problems, "a nested control-plane path was accepted"
        return "nested protected"

    @case("an outside path is BLOCKED")
    def _():
        root = fixture()
        result = prepare(root, "eos", "fix", ["../outside.py"], approve=True, use_impact=False)
        assert result["verdict"] == "BLOCKED"
        return "blocked"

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
    parser = argparse.ArgumentParser(prog="auto_decision.py", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("--workspace")
    p.add_argument("--project", default="")
    p.add_argument("--task", required=True)
    p.add_argument("--scope", action="append", default=[])
    p.add_argument("--approve", action="store_true")
    p.add_argument("--no-impact", action="store_true")
    p.add_argument("--session", default="")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=lambda args: _cmd_prepare(args))
    p = sub.add_parser("selftest")
    p.set_defaults(func=lambda _args: selftest())
    args = parser.parse_args()
    return int(args.func(args))


def _cmd_prepare(args) -> int:
    workspace = ep.resolve_workspace(args.workspace)
    result = prepare(workspace, args.project, args.task, list(args.scope or []),
                     args.approve, not args.no_impact, args.session)
    if args.json:
        print(json.dumps(result, ensure_ascii=True))
    else:
        print(f"{result['verdict']}: {result.get('decision')} "
              f"risk={result.get('risk')} state={result.get('state')}")
        for reason in result.get("reasons") or []:
            print(f"  reason: {reason}")
        for problem in result.get("problems") or []:
            print(f"  - {problem}")
        if result.get("next"):
            print(f"  next: {result['next']}")
    return 0 if result["verdict"] != "BLOCKED" else 1


if __name__ == "__main__":
    sys.exit(main())
