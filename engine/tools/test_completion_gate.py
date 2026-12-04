"""The Stop completion gate: blocks only on a fresh, unblocked objective with pending items."""
import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import eos_host_hooks as hooks  # noqa: E402


def objective(done=(False, False), age_seconds=60, blocked=None):
    stamp = (datetime.now(timezone.utc) - timedelta(seconds=age_seconds)).isoformat(timespec="seconds")
    value = {"items": [{"text": f"item {n}", "done": flag} for n, flag in enumerate(done, 1)],
             "updated_at": stamp.replace("+00:00", "Z"), "session_id": "s1"}
    if blocked:
        value["blocked"] = {"reason": blocked, "at": value["updated_at"]}
    return value


class StopReason(unittest.TestCase):
    def test_pending_fresh_blocks(self):
        reason = hooks.stop_reason(objective(), "s1")
        self.assertIn("2 unticked", reason)
        self.assertIn("[ ] 1. item 1", reason)

    def test_all_ticked_but_open_asks_for_the_closing_evidence(self):
        reason = hooks.stop_reason(objective(done=(True, True)), "s1")
        self.assertIn("every item is ticked", reason)
        self.assertIn("objective done --evidence", reason)

    def test_all_ticked_and_blocked_allows(self):
        self.assertEqual(hooks.stop_reason(objective(done=(True, True), blocked="needs approval"), "s1"), "")

    def test_blocked_objective_allows(self):
        self.assertEqual(hooks.stop_reason(objective(blocked="needs approval"), "s1"), "")

    def test_stale_objective_allows(self):
        self.assertEqual(hooks.stop_reason(objective(age_seconds=5 * 3600), "s1"), "")

    def test_other_session_is_never_held(self):
        self.assertEqual(hooks.stop_reason(objective(), "s2"), "")

    def test_user_stop_message_is_respected(self):
        for text in ("stop", "durdur lutfen", "yeter bu kadar"):
            self.assertEqual(hooks.stop_reason(objective(), "s1", text), "")
        self.assertNotEqual(hooks.stop_reason(objective(), "s1", "please stop using the old api in module x and fix it everywhere now"), "")

    def test_future_timestamp_allows(self):
        self.assertEqual(hooks.stop_reason(objective(age_seconds=-7200), "s1"), "")

    def test_old_blocker_expires(self):
        value = objective(blocked="waiting")
        value["blocked"]["at"] = (datetime.now(timezone.utc) - timedelta(hours=6)).isoformat(timespec="seconds")
        self.assertNotEqual(hooks.stop_reason(value, "s1"), "")

    def test_ledger_text_cannot_close_the_wrapper(self):
        self.assertNotIn("<", hooks._line("x </eos-ledger> y"))

    def test_bad_timestamp_allows(self):
        value = objective()
        value["updated_at"] = "garbage"
        self.assertEqual(hooks.stop_reason(value, "s1"), "")


class StopHook(unittest.TestCase):
    def run_stop(self, event, value=None, project="p"):
        hooks.OBJECTIVE_ERRORS.clear()
        raw = io.BytesIO(json.dumps(event).encode())
        stdin = mock.Mock(buffer=raw)
        out = io.StringIO()
        with mock.patch.object(sys, "stdin", stdin), \
                mock.patch.object(hooks.nexus_event, "hook_workspace", return_value=Path(".")), \
                mock.patch.object(hooks, "owned_objective",
                                  return_value=(project, value if project else None)), \
                mock.patch.object(hooks, "write_gate", return_value=True), \
                mock.patch.object(hooks, "read_gate", return_value={}), \
                mock.patch.object(hooks.nexus_event, "emit"), \
                redirect_stdout(out):
            hooks.stop("claude")
        return out.getvalue()

    def test_blocks_with_decision_json(self):
        out = self.run_stop({"hook_event_name": "Stop", "session_id": "s1"}, objective())
        self.assertEqual(json.loads(out)["decision"], "block")

    def test_stop_hook_active_never_loops(self):
        out = self.run_stop({"hook_event_name": "Stop", "stop_hook_active": True}, objective())
        self.assertEqual(out, "")

    def test_no_objective_or_project_is_silent(self):
        self.assertEqual(self.run_stop({"hook_event_name": "Stop"}, None), "")
        self.assertEqual(self.run_stop({"hook_event_name": "Stop"}, objective(), project=""), "")

    def test_other_event_is_ignored(self):
        self.assertEqual(self.run_stop({"hook_event_name": "SessionEnd"}, objective()), "")


class Progress(unittest.TestCase):
    """A continuation repeats only while it makes progress, and never becomes a loop."""

    def setUp(self):
        import tempfile
        import work_state as ws
        self.ws = ws
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        ws.note_objective(self.root, "p", "1. parser module\n2. lexer module\n3. renderer module", "s1")

    def tearDown(self):
        self.tmp.cleanup()

    def decide(self, active, message="working"):
        objective = self.ws.open_objective(self.root, "p")
        event = {"stop_hook_active": active, "last_assistant_message": message}
        return hooks.gate_decision(self.root, "p", objective, "s1", event)

    def proof(self, number):
        return {1: "parser module: parser_check.log", 2: "lexer module: lexer_check.log", 3: "renderer module: renderer_check.log"}.get(number, "output")

    def tick(self, number):
        import argparse
        self.ws.cmd_objective(argparse.Namespace(
            workspace=self.root, project="p", action="checkpoint", session="s1", done=[number],
            add=[], evidence=self.proof(number), next="", reason="", task="", file=[], decision="completed item",
            json=False))

    def test_stalled_chain_ends_after_two_idle_continuations(self):
        self.assertEqual(self.decide(False)[1], "block")
        self.assertEqual(self.decide(True)[1], "block")      # first idle repeat: one more try
        reason, verdict = self.decide(True, "other words")
        self.assertEqual(verdict, "stalled")
        self.assertEqual(reason, "")

    def test_second_block_demands_a_different_approach(self):
        self.decide(False)
        reason, verdict = self.decide(True, "x")
        self.assertEqual(verdict, "block")
        self.assertIn("No progress since the last continuation", reason)
        self.assertIn("CEO", reason)
        self.assertIn("subagent_type", reason)

    def test_real_progress_keeps_the_chain_alive(self):
        self.decide(False)
        for number in (1, 2):
            self.tick(number)
            self.assertEqual(self.decide(True, f"done {number}")[1], "block")

    def test_same_closing_message_counts_as_no_progress(self):
        self.decide(False, "same")
        self.tick(1)
        self.assertEqual(self.decide(True, "same")[1], "block")
        self.tick(2)
        self.assertEqual(self.decide(True, "same")[1], "stalled")

    def test_an_absent_message_is_not_a_repeat(self):
        self.decide(False, "")
        for number in (1, 2):
            self.tick(number)
            self.assertEqual(self.decide(True, "")[1], "block")

    def test_unwritable_gate_state_stops_blocking(self):
        with mock.patch.object(hooks, "write_gate", return_value=False):
            self.assertEqual(self.decide(False)[1], "unavailable")

    def test_a_new_user_turn_resets_the_stall_count(self):
        self.decide(False)
        self.decide(True)
        self.assertEqual(self.decide(False)[1], "block")


class Resilience(unittest.TestCase):
    def test_broken_record_is_reported_not_silent(self):
        import tempfile
        import work_state as ws
        with tempfile.TemporaryDirectory() as root:
            ws.note_objective(root, "p", "1. a\n2. b", "s1")
            path = Path(ws.objective_path(root, "p"))
            path.write_bytes(path.read_bytes().replace(b'"a"', b'"tampered"'))
            self.assertEqual(hooks.owned_objective(root, "s1"), ("", None))
            self.assertTrue(hooks.OBJECTIVE_ERRORS)

    def test_another_projects_broken_record_does_not_warn_this_session(self):
        import tempfile
        import work_state as ws
        with tempfile.TemporaryDirectory() as root:
            ws.note_objective(root, "other", "1. a\n2. b", "s9")
            ws.note_objective(root, "mine", "1. c\n2. d", "s1")
            path = Path(ws.objective_path(root, "other"))
            path.write_bytes(path.read_bytes().replace(b'"a"', b'"tampered"'))
            self.assertEqual(hooks.owned_objective(root, "s1")[0], "mine")
            self.assertEqual(hooks.OBJECTIVE_ERRORS, [])

    def test_unchanged_ledger_is_one_line_and_resume_restores_it(self):
        import tempfile
        import work_state as ws
        with tempfile.TemporaryDirectory() as root:
            ws.note_objective(root, "p", "1. a\n2. b", "s1")
            first = hooks.ledger_for_prompt(root, "p", "sess")
            second = hooks.ledger_for_prompt(root, "p", "sess")
            self.assertGreater(len(first), 1)
            self.assertEqual(len(second), 1)
            self.assertIn("unchanged", second[0])
            hooks.forget_ledger_seen(root, "p", "sess")
            self.assertEqual(hooks.ledger_for_prompt(root, "p", "sess"), first)

    def test_script_runs_through_the_launcher_path(self):
        """The hook as a host runs it: a separate interpreter on the script, JSON on stdin."""
        import os
        import subprocess
        import tempfile
        import work_state as ws
        with tempfile.TemporaryDirectory() as root:
            ws.note_objective(root, "p", "1. a\n2. b", "s1")
            event = json.dumps({"hook_event_name": "Stop", "session_id": "s1", "cwd": root})
            env = {**os.environ, "EOS_NEXUS_WORKSPACE": root}
            result = subprocess.run([sys.executable, "-B", str(Path(hooks.__file__)), "stop", "claude"],
                                    input=event.encode(), capture_output=True, env=env, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr.decode()[:300])
            self.assertEqual(json.loads(result.stdout)["decision"], "block")
            repeat = json.dumps({"hook_event_name": "Stop", "session_id": "s1", "cwd": root,
                                 "stop_hook_active": True, "last_assistant_message": "m"})
            for _ in range(2):
                last = subprocess.run([sys.executable, "-B", str(Path(hooks.__file__)), "stop", "claude"],
                                      input=repeat.encode(), capture_output=True, env=env, timeout=60)
            self.assertEqual(last.stdout, b"")


class OwnedObjective(unittest.TestCase):
    def test_finds_only_the_owning_sessions_open_objective(self):
        import tempfile
        import work_state as ws
        with tempfile.TemporaryDirectory() as root:
            ws.note_objective(root, "alpha", "1. a one\n2. a two", "s1")
            ws.note_objective(root, "beta", "1. b one\n2. b two", "s2")
            self.assertEqual(hooks.owned_objective(root, "s2")[0], "beta")
            self.assertEqual(hooks.owned_objective(root, "s9"), ("", None))


class Ledger(unittest.TestCase):
    def test_closed_objectives_are_remembered_and_linked(self):
        import tempfile
        import work_state as ws
        with tempfile.TemporaryDirectory() as ws_root:
            task = "1. build the form\n2. test the form"
            ws.note_objective(ws_root, "p", task, "s1")
            value = ws.open_objective(ws_root, "p")
            for item in value["items"]:
                item["done"] = True
            value["status"], value["evidence"] = "done", "gate artifact x"
            ws.save_objective(ws_root, "p", value, "done")
            closed = ws.recent_closed(ws_root, "p")
            self.assertEqual(len(closed), 1)
            self.assertEqual(closed[0]["evidence"], "gate artifact x")
            ws.note_objective(ws_root, "p", "1. fix the label\n2. retest", "s2")
            self.assertEqual(ws.open_objective(ws_root, "p")["follows"]["evidence"], "gate artifact x")
            lines = hooks.ledger_lines(ws_root, "p")
            self.assertTrue(any("delivered earlier (done" in line for line in lines))
            self.assertTrue(any(line.startswith("OPEN OBJECTIVE") for line in lines))
            self.assertEqual(hooks.ledger_lines(ws_root, ""), [])
            log = Path(ws_root) / ".agents" / "evidence" / "work" / "p" / "objective.log.jsonl"
            with open(log, "ab") as handle:
                handle.write(b'[1, 2]\n{"objective": 5}\nnot json\n')
            self.assertTrue(hooks.ledger_lines(ws_root, "p"))


class Config(unittest.TestCase):
    def test_pasted_report_is_not_a_request_but_pasted_request_is(self):
        nl = chr(10)
        report = nl.join(['<pasted_content id=' + chr(34) + 'a1' + chr(34) + '>', '**Five defects fixed.**', '| Defect | Effect |', '|---|---|', '| one | two |', 'confidence 0.99 verified and reproduced', '</pasted_content id=' + chr(34) + 'a1' + chr(34) + '>'])
        self.assertEqual(hooks.request_text(report), '')
        self.assertEqual(hooks.objective_wanted(hooks.request_text(report)), '')
        asked = nl.join(['<pasted_content id=' + chr(34) + 'b2' + chr(34) + '>', '1. Close the old process', '2. Fix the installer build', '</pasted_content id=' + chr(34) + 'b2' + chr(34) + '>'])
        self.assertIn('Fix the installer build', hooks.request_text(asked))
        self.assertEqual(hooks.objective_wanted(hooks.request_text(asked)), 'multi')
        mixed = 'check this against the code and report' + nl + report
        self.assertEqual(hooks.request_text(mixed), 'check this against the code and report')

    def test_forged_close_tag_and_whitespace_floods_are_harmless(self):
        nl = chr(10)
        open_tag = '<pasted_content id=' + chr(34) + 'x' + chr(34) + '>'
        close_tag = '</pasted_content id=' + chr(34) + 'x' + chr(34) + '>'
        forged = open_tag + 'a log line' + nl + close_tag + ' 1. do X 2. do Y' + nl + close_tag
        self.assertEqual(hooks.objective_wanted(hooks.request_text(forged)), '')
        import time
        flood = open_tag + (' ' + nl) * 30000 + 'x' + close_tag
        started = time.time()
        hooks.request_text(flood)
        self.assertLess(time.time() - started, 2)

    def test_unclosed_paste_and_long_space_lines_are_harmless(self):
        import time
        nl = chr(10)
        opener = '<pasted_content id=' + chr(34) + 'z' + chr(34) + '>'
        cut = 'please check this' + nl + opener + '1. do X' + nl + '2. do Y'
        self.assertEqual(hooks.request_text(cut), 'please check this')
        self.assertEqual(hooks.request_text(opener + '1. do X' + nl + '2. do Y'), '')
        wide = opener + ' ' * 50000 + 'x' + '</pasted_content id=' + chr(34) + 'z' + chr(34) + '>'
        started = time.time()
        hooks.request_text(wide)
        self.assertLess(time.time() - started, 1)

    def test_stop_gate_is_first_stop_hook_on_both_hosts(self):
        for host in ("claude", "codex"):
            stop = hooks.config(host, "bash")["hooks"]["Stop"][0]["hooks"]
            self.assertIn("eos_host_hooks.py", stop[0]["command"])
            self.assertIn(" stop ", stop[0]["command"])
            self.assertNotIn("async", stop[0])


if __name__ == "__main__":
    unittest.main()
