"""CEO coordination: decisions from evidence, specialist rotation, delegation checked against host events."""
import argparse
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ceo  # noqa: E402
import eos_host_hooks as hooks  # noqa: E402
import work_state as ws  # noqa: E402


def transcript(path, *outputs):
    rows = []
    for number, body in enumerate(outputs):
        rows.append({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": str(number),
                                                              "content": body}]}})
    Path(path).write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")


class Evidence(unittest.TestCase):
    def test_failing_then_passing_is_read_from_the_latest_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "t.jsonl"
            transcript(file, "Ran 3 tests in 0.1s\n\nFAILED (failures=1)")
            self.assertEqual(ceo.test_state(ceo.tail_entries(str(file)))[0], "failing")
            transcript(file, "Ran 3 tests in 0.1s\n\nFAILED (failures=1)", "Ran 3 tests in 0.1s\n\nOK")
            self.assertEqual(ceo.test_state(ceo.tail_entries(str(file)))[0], "passing")
            transcript(file, "nothing relevant here")
            self.assertEqual(ceo.test_state(ceo.tail_entries(str(file)))[0], "unknown")
        self.assertEqual(ceo.tail_entries("/no/such/file"), [])

    def test_a_repeated_diagnosis_is_recognised_even_when_short(self):
        self.assertGreaterEqual(ceo.similarity("same", "same"), 0.8)
        self.assertGreaterEqual(ceo.similarity("The root cause is the lock ordering in the worker pool again",
                                               "the root cause is the lock ordering in the worker pool"), 0.6)
        self.assertLess(ceo.similarity("fix the parser", "write the documentation now please"), 0.2)

    def test_formatting_is_not_a_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "a.py"
            file.write_text("def f():\n    return 1\n", encoding="utf-8")
            before = ceo.normalised_digest(tmp, [str(file)])
            file.write_text("def f():\n\n        return    1\n\n\n", encoding="utf-8")
            self.assertEqual(ceo.normalised_digest(tmp, [str(file)]), before)
            file.write_text("def f():\n    return 2\n", encoding="utf-8")
            self.assertNotEqual(ceo.normalised_digest(tmp, [str(file)]), before)


class Choice(unittest.TestCase):
    def test_class_priority_and_specialist(self):
        self.assertEqual(ceo.classify({"tests": "failing", "repeated": True}), "failing_tests")
        self.assertEqual(ceo.classify({"repeated": True}), "repeated_diagnosis")
        self.assertEqual(ceo.classify({"claimed_done": True}), "claimed_done")
        self.assertEqual(ceo.classify({"cosmetic": True}), "cosmetic_changes")
        self.assertEqual(ceo.classify({}), "no_progress")
        self.assertEqual(ceo.choose("failing_tests", [])[1], "bug-hunter")

    def test_a_specialist_already_tried_is_never_repeated(self):
        tried = ["bug-hunter"]
        klass, name, _ = ceo.choose("failing_tests", tried)
        self.assertNotEqual(name, "bug-hunter")
        every = [s for s, _ in ceo.SPECIALIST.values()]
        self.assertEqual(ceo.choose("no_progress", every)[1], "")

    def test_delegation_is_checked_against_host_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = Path(tmp) / "s.jsonl"
            rows = [{"kind": "agent.started", "agent": "reviewer", "ts": "2026-12-04T10:00:00.000Z"},
                    {"kind": "agent.started", "agent": "bug-hunter", "ts": "2026-12-04T09:00:00.000Z"}]
            events.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
            self.assertTrue(ceo.delegation_ran(str(events), "reviewer", "2026-12-04T09:30:00Z"))
            self.assertFalse(ceo.delegation_ran(str(events), "bug-hunter", "2026-12-04T09:30:00Z"))
            self.assertFalse(ceo.delegation_ran(str(events), "architect", "2026-12-04T00:00:00Z"))
            self.assertFalse(ceo.delegation_ran(str(Path(tmp) / "missing"), "reviewer", ""))


class GateCoordination(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        ws.note_objective(self.root, "p", "1. build it\n2. test it", "s1", files=["code.py"])
        self.code = Path(self.root) / "code.py"
        self.code.write_text("x = 1\n", encoding="utf-8")
        self.events = Path(self.root) / "events.jsonl"
        self._events = hooks.events_file
        hooks.events_file = lambda *a: str(self.events)

    def tearDown(self):
        hooks.events_file = self._events
        self.tmp.cleanup()

    def decide(self, active=False, message="working", path=""):
        objective = ws.open_objective(self.root, "p")
        event = {"stop_hook_active": active, "last_assistant_message": message}
        if path:
            event["transcript_path"] = path
        return hooks.gate_decision(self.root, "p", objective, "s1", event)

    def test_a_failing_test_run_delegates_to_bug_hunter_at_once(self):
        trace = Path(self.root) / "t.jsonl"
        transcript(trace, "Ran 2 tests\n\nFAILED (failures=1)")
        reason, verdict = self.decide(path=str(trace))
        self.assertEqual(verdict, "block")
        self.assertIn('subagent_type "bug-hunter"', reason)
        self.assertIn("FAILED", reason)

    def test_a_cosmetic_edit_is_not_progress_and_changes_the_advice(self):
        self.decide(message="first")
        self.code.write_text("x   =   1\n\n\n", encoding="utf-8")
        reason, verdict = self.decide(active=True, message="reformatted")
        self.assertEqual(verdict, "block")
        self.assertIn("cosmetic changes", reason)
        self.assertIn("No progress", reason)

    def test_every_block_carries_the_literal_recording_commands(self):
        reason, _ = self.decide(message="first")
        self.assertIn("objective checkpoint --project p --session s1 --done 1 --done 2", reason)
        self.assertIn("objective done --project p --session s1 --evidence", reason)
        self.assertIn("no shell variables", reason)

    def test_a_real_edit_is_progress(self):
        self.decide(message="first")
        self.code.write_text("x = 2\n", encoding="utf-8")
        reason, verdict = self.decide(active=True, message="changed the value")
        self.assertEqual(verdict, "block")
        self.assertNotIn("No progress", reason)

    def test_a_requested_specialist_that_never_started_is_called_out_and_escalated(self):
        self.decide(message="one")
        reason, _ = self.decide(active=True, message="two")          # idle round: delegation issued
        self.assertIn("CEO", reason)
        self.assertEqual(hooks.LAST_DECISION.get("specialist"), "researcher")
        reason, verdict = self.decide(active=True, message="three")  # still idle: chain ends
        self.assertEqual(verdict, "stalled")

    def test_a_specialist_that_ran_is_reported_and_merged(self):
        self.decide(message="one")
        self.decide(active=True, message="two")
        state = hooks.read_gate(self.root, "p")
        since = state["delegation"]["since"]
        row = {"kind": "agent.started", "agent": state["delegation"]["specialist"], "ts": "2999-01-01T00:00:00.000Z"}
        self.events.write_text(json.dumps(row) + "\n", encoding="utf-8")
        ws.cmd_objective(argparse.Namespace(workspace=self.root, project="p", action="checkpoint", session="s1",
                                            done=[1], add=[], evidence="", next="", reason="", task="", file=[],
                                            decision="", json=False))
        reason, verdict = self.decide(active=True, message="merged the finding and fixed item one")
        self.assertEqual(verdict, "block")
        self.assertIn("ran; merge its finding", reason)
        self.assertEqual(hooks.LAST_DECISION.get("delegation"), "ran")
        self.assertTrue(since)


class SkillIntelligence(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        self._dir, self._popen, self._poll = hooks.skill_job_dir, hooks.subprocess.Popen, hooks.SKILL_JOB_POLL_SECONDS
        hooks.skill_job_dir = lambda: self.folder
        hooks.SKILL_JOB_POLL_SECONDS = 0.0
        self.launched = []

        class Pipe:
            def __init__(self, sink):
                self.sink = sink

            def write(self, data):
                self.sink.append(data)

            def close(self):
                pass

        def fake_popen(argv, **kwargs):
            self.launched.append(argv)
            stdin = []

            class Child:
                pass
            child = Child()
            child.stdin = Pipe(stdin)
            self.stdin = stdin
            return child

        hooks.subprocess.Popen = fake_popen

    def tearDown(self):
        hooks.skill_job_dir, hooks.subprocess.Popen, hooks.SKILL_JOB_POLL_SECONDS = self._dir, self._popen, self._poll
        self.tmp.cleanup()

    def job(self, task="make a docx report of the todo list"):
        import hashlib
        return hashlib.sha256(f"C:/ws|{task}".encode()).hexdigest()[:16]

    def finish(self, result):
        (self.folder / f"{self.job()}.json").write_text(json.dumps({"finished_at": __import__("time").time(),
                                                                    "result": result}), encoding="utf-8")

    def ask(self):
        return hooks.skill_intelligence("C:/ws", "make a docx report of the todo list", "s1")

    def test_a_slow_discovery_returns_at_once_and_runs_detached(self):
        lines = self.ask()
        self.assertIn("running in the background", lines[0])
        self.assertEqual(len(self.launched), 1)
        self.assertIn("--job", self.launched[0])
        self.assertIn(b"make a docx report", b"".join(self.stdin))  # the task text goes on stdin
        self.assertNotIn("make a docx report", " ".join(self.launched[0]))
        self.ask()
        self.assertEqual(len(self.launched), 1)  # a running job is not started twice

    def test_a_finished_pass_is_reported_once_with_the_read_fallback(self):
        self.finish({"status": "installed", "skill": "demo", "source": "o/r@abc", "path": "C:/ws/.agents/skills/demo"})
        lines = self.ask()
        self.assertIn("installed", lines[0])
        self.assertIn("Skill tool", lines[0])
        self.assertIn("/SKILL.md", lines[0])
        self.assertEqual(self.ask(), [])
        self.assertEqual(self.launched, [])

    def test_needs_approval_never_installs_and_asks_the_user(self):
        self.finish({"status": "needs_approval", "skill": "docx", "source": "o/r@abc", "reasons": ["script: a.py"],
                     "staged": "C:/x/staging/docx"})
        line = self.ask()[0]
        self.assertIn("needs the user's approval", line)
        self.assertIn("do not install without a yes", line)
        self.assertIn("--approved", line)

    def test_rejected_and_unavailable_continue_without_the_skill(self):
        self.finish({"status": "rejected", "skill": "x", "reasons": ["secret"]})
        self.assertIn("rejected", self.ask()[0])
        (self.folder / f"{self.job()}.seen.json").unlink()
        self.finish({"status": "unavailable", "detail": ["rate limited"]})
        self.assertIn("unavailable", self.ask()[0])

    def test_covered_adds_nothing_and_the_gate_picks_up_a_late_result(self):
        self.finish({"status": "covered"})
        self.assertEqual(self.ask(), [])
        self.assertEqual(hooks.pending_skill_lines("C:/ws"), [])
        job = self.folder / "aaaaaaaaaaaaaaaa"
        (self.folder / "aaaaaaaaaaaaaaaa.run").write_text(json.dumps({"workspace": "C:/ws", "session": "s1"}))
        (self.folder / "aaaaaaaaaaaaaaaa.json").write_text(json.dumps({
            "finished_at": __import__("time").time(),
            "result": {"status": "installed", "skill": "late", "source": "o/r@abc", "path": "C:/ws/.agents/skills/late"}}))
        self.assertIn("late", hooks.pending_skill_lines("C:/ws")[0])
        self.assertEqual(hooks.pending_skill_lines("C:/ws"), [])
        self.assertTrue(job.with_suffix(".x").name)


class Identity(unittest.TestCase):
    def test_workspace_identity_is_the_project_and_opens_an_objective_from_the_prompt(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".eos").mkdir()
            (Path(tmp) / ".eos" / "project.json").write_text(json.dumps({"id": "11111111-2222-3333-4444-555555555555"}))
            self.assertEqual(hooks.identity_project(tmp, tmp), "11111111-2222-3333-4444-555555555555")
            sub = Path(tmp) / "src"
            sub.mkdir()
            self.assertEqual(hooks.identity_project(tmp, str(sub)), "11111111-2222-3333-4444-555555555555")
            self.assertEqual(hooks.identity_project(tmp, str(Path(tmp).parent)), "")
            hooks.open_objective_for_prompt(tmp, "p", "1. build it\n2. test it", "s1")
            self.assertIsNotNone(ws.open_objective(tmp, "p"))
            hooks.open_objective_for_prompt(tmp, "q", "what time is it", "s1")
            self.assertIsNone(ws.open_objective(tmp, "q"))
            hooks.abandon_on_stop(tmp, "p", "Dur, bu işi bırak.", "other-session")
            self.assertIsNotNone(ws.open_objective(tmp, "p"))  # only the owning session's stop counts
            hooks.abandon_on_stop(tmp, "p", "Dur, bu işi bırak.", "s1")
            self.assertIsNone(ws.open_objective(tmp, "p"))


if __name__ == "__main__":
    unittest.main()
