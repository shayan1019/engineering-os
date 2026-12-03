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

    def test_all_done_allows(self):
        self.assertEqual(hooks.stop_reason(objective(done=(True, True)), "s1"), "")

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
        raw = io.BytesIO(json.dumps(event).encode())
        stdin = mock.Mock(buffer=raw)
        out = io.StringIO()
        with mock.patch.object(sys, "stdin", stdin), \
                mock.patch.object(hooks.nexus_event, "hook_workspace", return_value=Path(".")), \
                mock.patch.object(hooks, "owned_objective",
                                  return_value=(project, value if project else None)), \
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
    def test_stop_gate_is_first_stop_hook_on_both_hosts(self):
        for host in ("claude", "codex"):
            stop = hooks.config(host, "bash")["hooks"]["Stop"][0]["hooks"]
            self.assertIn("eos_host_hooks.py", stop[0]["command"])
            self.assertIn(" stop ", stop[0]["command"])
            self.assertNotIn("async", stop[0])


if __name__ == "__main__":
    unittest.main()
