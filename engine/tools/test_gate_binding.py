#!/usr/bin/env python3
"""A workspace cannot grant itself gate authority, and a gate record cannot be
reused for anything but what it attested."""
from __future__ import annotations

import json
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

TOOLS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, TOOLS)
SESSION_VARIABLES = ("EOS_SESSION_ID", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID")


def fresh_modules():
    """Engine modules read EOS_HOME when they are imported; each test has its own."""
    for name, module in list(sys.modules.items()):
        path = getattr(module, "__file__", None)
        if path and os.path.dirname(os.path.abspath(path)) == TOOLS and name != "test_gate_binding":
            del sys.modules[name]


class GateBinding(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.mkdtemp(prefix="eos-bind-")
        self.addCleanup(shutil.rmtree, self.temp, True)
        self.workspace = os.path.join(self.temp, "ws")
        os.makedirs(os.path.join(self.workspace, ".agents", "registry"))
        os.makedirs(os.path.join(self.temp, "baselines", "baseline_t"))
        with open(os.path.join(self.temp, "baselines", "baseline_t", "HASHES.txt"), "w") as handle:
            handle.write("0 x\n")
        self.write("app.py", "print(1)\n")
        self.gates({"check": ["python", "-c", "pass"],
                    "rewrites": ["python", "-c", "open('app.py','a').write('#\\n')"]})
        self.env = {k: v for k, v in os.environ.items() if k not in SESSION_VARIABLES}
        self.env.update(EOS_HOME=os.path.join(self.temp, "home"), EOS_WORKSPACE=self.workspace,
                        EOS_BASELINES=os.path.join(self.temp, "baselines"),
                        EOS_EVIDENCE_DIR=os.path.join(self.temp, "home", "evidence"),
                        PYTHONDONTWRITEBYTECODE="1")

    def write(self, name, text):
        with open(os.path.join(self.workspace, name), "w") as handle:
            handle.write(text)

    def gates(self, suites):
        value = {"projects": {"demo": {"path": ".", "suites": {
            name: {"commands": [{"name": name, "cmd": cmd}]} for name, cmd in suites.items()}}}}
        with open(os.path.join(self.workspace, ".agents", "registry", "GATES.json"), "w") as handle:
            json.dump(value, handle)

    def tool(self, name, *args):
        return subprocess.run([sys.executable, "-B", os.path.join(TOOLS, name), *args], cwd=self.workspace,
                              env=self.env, capture_output=True, text=True, stdin=subprocess.DEVNULL)

    def approve(self):
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import workspace_trust as t; "
                "t.approve(sys.argv[2])")
        subprocess.run([sys.executable, "-B", "-c", code, TOOLS, self.workspace], env=self.env, check=True)

    def artifacts(self):
        folder = os.path.join(self.temp, "home", "evidence", "gates", "demo")
        names = sorted(os.listdir(folder)) if os.path.isdir(folder) else []
        found = [os.path.join(folder, n) for n in names if n.endswith(".json")]
        return sorted(found, key=os.path.getmtime)

    def passed(self, suite="check", session="s1"):
        self.approve()
        result = self.tool("quality_gate.py", "run", "--project", "demo", "--suite", suite, "--session", session)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return self.artifacts()[-1]

    def verify(self, path, *args):
        return self.tool("quality_gate.py", "verify", "--file", path, *args)

    def test_unapproved_workspace_gates_never_run(self):
        result = self.tool("quality_gate.py", "run", "--project", "demo", "--suite", "check")
        self.assertEqual(result.returncode, 2)
        self.assertIn("not approved", result.stdout)
        self.assertEqual(self.artifacts(), [])

    def test_changing_an_approved_registry_removes_the_approval(self):
        self.approve()
        self.gates({"check": ["python", "-c", "print(2)"]})
        result = self.tool("quality_gate.py", "run", "--project", "demo", "--suite", "check")
        self.assertIn("not approved", result.stdout)

    def test_an_agent_shell_cannot_approve(self):
        result = self.tool("workspace_trust.py", "approve", "--workspace", self.workspace)
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.temp, "home", "state", "trust.json")))

    def test_a_fresh_artifact_verifies(self):
        artifact = self.passed()
        result = self.verify(artifact, "--session", "s1")
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_verified_gate_reaches_only_the_bound_host_stream(self):
        workspace = Path(self.workspace).resolve().as_posix()
        project_hash = hashlib.sha256((workspace.lower() if os.name == "nt" else workspace).encode()).hexdigest()[:24]
        directory = Path(self.env["EOS_HOME"]) / "evidence" / "nexus" / project_hash
        directory.mkdir(parents=True)
        for session in ("s1", "s2"):
            (directory / f"{session}.jsonl").write_text('{"host":"opencode","kind":"session.started"}\n',
                                                         encoding="utf-8")
        artifact = self.passed()
        self.assertEqual(self.verify(artifact, "--session", "s2").returncode, 1)
        self.assertEqual(self.verify(artifact, "--session", "s1").returncode, 0)
        first = [json.loads(line) for line in (directory / "s1.jsonl").read_text(encoding="utf-8").splitlines()]
        second = (directory / "s2.jsonl").read_text(encoding="utf-8")
        self.assertEqual([item["kind"] for item in first], ["session.started", "gate.verified"])
        self.assertEqual(first[-1]["artifact_sha256"], hashlib.sha256(Path(artifact).read_bytes()).hexdigest().upper())
        self.assertNotIn("gate.verified", second)

    def test_a_later_change_invalidates_the_artifact(self):
        artifact = self.passed()
        self.write("app.py", "print(2)\n")
        self.assertIn("changed since the gate ran", self.verify(artifact).stdout)

    def test_an_edited_artifact_is_rejected(self):
        artifact = self.passed()
        with open(artifact) as handle:
            value = json.load(handle)
        value["suite"] = "other"
        with open(artifact, "w") as handle:
            json.dump(value, handle)
        self.assertIn("signature does not match", self.verify(artifact).stdout)

    def test_a_record_signed_elsewhere_is_rejected(self):
        artifact = self.passed()
        with open(os.path.join(self.temp, "home", "state", "gate.key"), "wb") as handle:
            handle.write(os.urandom(32))
        self.assertIn("signature does not match", self.verify(artifact).stdout)

    def test_another_session_is_rejected(self):
        artifact = self.passed()
        self.assertIn("bound to session s1", self.verify(artifact, "--session", "s2").stdout)

    def test_the_host_session_variable_is_recorded(self):
        self.env["CLAUDE_CODE_SESSION_ID"] = "host-7"
        artifact = self.passed(session="")
        with open(artifact) as handle:
            session = json.load(handle)["binding"]["session"]
        self.assertEqual(session, {"id": "host-7", "source": "CLAUDE_CODE_SESSION_ID"})

    def test_a_different_objective_is_rejected(self):
        artifact = self.passed()
        opened = self.tool("work_state.py", "objective", "open", "--project", "demo", "--session", "s1",
                           "--task", "1. first\n2. second")
        self.assertEqual(opened.returncode, 0, opened.stdout + opened.stderr)
        self.assertIn("open objective", self.verify(artifact).stdout)

    def test_an_ignored_project_folder_is_still_bound(self):
        parent = os.path.join(self.temp, "hub")
        child = os.path.join(parent, "proj")
        os.makedirs(child)
        subprocess.run(["git", "init", "-q", parent], check=True, capture_output=True)
        with open(os.path.join(parent, ".gitignore"), "w") as handle:
            handle.write("proj/\n")
        with open(os.path.join(child, "a.py"), "w") as handle:
            handle.write("1\n")
        value = {"projects": {"demo": {"path": "../hub/proj", "suites": {
            "check": {"commands": [{"name": "c", "cmd": ["python", "-c", "pass"]}]}}}}}
        with open(os.path.join(self.workspace, ".agents", "registry", "GATES.json"), "w") as handle:
            json.dump(value, handle)
        artifact = self.passed()
        with open(artifact) as handle:
            self.assertGreater(json.load(handle)["binding"]["tree"]["files"], 0)
        with open(os.path.join(child, "a.py"), "w") as handle:
            handle.write("2\n")
        self.assertIn("changed since the gate ran", self.verify(artifact).stdout)

    def test_a_suite_may_declare_files_that_change_while_it_runs(self):
        value = {"projects": {"demo": {"path": ".", "suites": {"check": {
            "bind_exclude": ["out.log"],
            "commands": [{"name": "c", "cmd": ["python", "-c", "open('out.log','a').write('x')"]}]}}}}}
        with open(os.path.join(self.workspace, ".agents", "registry", "GATES.json"), "w") as handle:
            json.dump(value, handle)
        artifact = self.passed()
        self.assertEqual(self.verify(artifact).returncode, 0, self.verify(artifact).stdout)

    def test_a_record_from_before_signing_still_verifies_as_history(self):
        sys.path.insert(0, TOOLS)
        import quality_gate as qg
        result = qg.binding_problems({"schema": 1, "kind": "quality_gate"}, "", current=False)
        self.assertEqual(result, [])
        self.assertTrue(qg.binding_problems({"schema": 1, "kind": "quality_gate"}, "", current=True))

    def test_a_decision_and_a_promotion_keep_the_session_of_their_gate(self):
        import argparse
        sys.path.insert(0, TOOLS)
        for key, value in self.env.items():
            os.environ[key] = value
        fresh_modules()
        import decision as edr
        args = argparse.Namespace(project="demo", task="t", risk="ATOMIC", scope=["app.py"], suite="check",
                                  actor="eos.test", approve=True, workspace=self.workspace)
        self.assertEqual(edr.cmd_open(args), 0)
        decision_id = edr.latest_decisions(self.workspace, "demo")[0]["id"]
        record = edr.load(self.workspace, "demo", decision_id)
        record["change"] = {"files": ["app.py"], "diff_sha256": ""}
        edr.save(self.workspace, record)
        self.assertEqual(edr.transition(self.workspace, record, "IMPLEMENTED", "implementer"), 0)
        time.sleep(1.1)  # a gate is evidence of a change only when it ran after it
        first = self.passed(session="s1")
        wrong = argparse.Namespace(project="demo", id=decision_id, gate=first, max_age_min=None, actor="v",
                                   workspace=self.workspace, session="other")
        self.assertEqual(edr.cmd_verify(wrong), 1)
        right = argparse.Namespace(project="demo", id=decision_id, gate=first, max_age_min=None, actor="v",
                                   workspace=self.workspace, session="s1")
        self.assertEqual(edr.cmd_verify(right), 0)
        record = edr.load(self.workspace, "demo", decision_id)
        self.assertEqual(record["gate"]["session"], "s1")
        self.assertEqual(edr.transition(self.workspace, record, "CLOSED", "verifier", "done"), 0)
        # a different session's gate for the same tree cannot stand in for it
        second = self.passed(session="s2")
        promote = self.tool("promote.py", "promote", "--project", "demo", "--decision", decision_id,
                            "--gate", second, "--artifact", "app.py", "--label", "x")
        self.assertEqual(promote.returncode, 1, promote.stdout)
        self.assertIn("not the gate artifact the decision was verified against", promote.stdout)
        ok = self.tool("promote.py", "promote", "--project", "demo", "--decision", decision_id,
                       "--gate", first, "--artifact", "app.py", "--label", "x", "--session", "s1")
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)

    def test_a_reviewer_who_only_ran_shell_commands_has_evidence(self):
        sys.path.insert(0, TOOLS)
        fresh_modules()
        import review_contract as rc
        folder = os.path.join(self.workspace, ".agents", "evidence", "tools")
        os.makedirs(folder)
        with open(os.path.join(folder, "ses_rev.jsonl"), "w") as handle:
            for verdict in ("NO_OBJECTION", "ALLOW", "DENY"):
                handle.write(json.dumps({"kind": "permission", "action": "shell", "verdict": verdict,
                                         "resource": "git diff"}) + "\n")
        self.assertEqual(rc._session_events(self.workspace, "ses_rev"), 2)

    def test_completion_holds_a_gate_to_the_decision_chain_not_to_the_evidence_session(self):
        # a verifier in another session produced the gate; the owner's session asks for completion
        import argparse
        sys.path.insert(0, TOOLS)
        for key, value in self.env.items():
            os.environ[key] = value
        fresh_modules()
        import completion
        import decision as edr
        args = argparse.Namespace(project="demo", task="t", risk="ATOMIC", scope=["app.py"], suite="check",
                                  actor="eos.test", approve=True, workspace=self.workspace)
        self.assertEqual(edr.cmd_open(args), 0)
        decision_id = edr.latest_decisions(self.workspace, "demo")[0]["id"]
        record = edr.load(self.workspace, "demo", decision_id)
        record["change"] = {"files": ["app.py"], "diff_sha256": ""}
        edr.save(self.workspace, record)
        edr.transition(self.workspace, record, "IMPLEMENTED", "implementer")
        time.sleep(1.1)
        gate = self.passed(session="verifier-session")
        self.assertEqual(edr.cmd_verify(argparse.Namespace(project="demo", id=decision_id, gate=gate, max_age_min=None,
                                                           actor="v", workspace=self.workspace, session="")), 0)
        record = edr.load(self.workspace, "demo", decision_id)
        self.assertEqual(record["gate"]["session"], "verifier-session")
        edr.transition(self.workspace, record, "CLOSED", "verifier", "done")
        result = completion.check(self.workspace, "demo", "t", "ATOMIC", decision_id, "owner-session")
        gate_problems = [item for item in result["problems"] if item.startswith("gate:")]
        self.assertEqual(gate_problems, [], gate_problems)

    def test_two_gate_runs_in_one_second_keep_both_records(self):
        self.approve()
        for session in ("a", "b", "c"):
            result = self.tool("quality_gate.py", "run", "--project", "demo", "--suite", "check", "--session", session)
            self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(len(self.artifacts()), 3)

    def test_a_suite_that_rewrites_the_project_does_not_attest_it(self):
        self.approve()
        self.tool("quality_gate.py", "run", "--project", "demo", "--suite", "rewrites")
        self.assertIn("while the gate ran", self.verify(self.artifacts()[-1]).stdout)


if __name__ == "__main__":
    unittest.main()
