"""Selected is not loaded: the Stop hook asks once per request for skills that were neither loaded nor skipped."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import eos_host_hooks as hooks  # noqa: E402


def write(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


class SkillGate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.stream = self.root / "claude-abc.jsonl"
        patcher = mock.patch.object(hooks, "events_file", lambda root, host, session: [str(self.stream)])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)

    def rows(self, *extra, ts="2026-12-05T10:00:00.000Z"):
        base = [{"kind": "query.routed", "ts": ts}, {"kind": "skill.selected", "skill": "fable-5-1"},
                {"kind": "skill.selected", "skill": "tdd"}, {"kind": "skill.selected", "skill": "code-review"}]
        write(self.stream, base + list(extra))

    def test_selected_only_is_a_gap(self):
        self.rows()
        missing, asked = hooks.skill_load_gap(self.root, "claude", "s")
        self.assertEqual(missing, ["tdd", "code-review"])
        self.assertFalse(asked)

    def test_loaded_skill_is_not_missing(self):
        self.rows({"kind": "skill.loaded", "skill": "tdd"})
        self.assertEqual(hooks.skill_load_gap(self.root, "claude", "s")[0], ["code-review"])

    def test_methodology_skill_never_counts(self):
        write(self.stream, [{"kind": "query.routed"}, {"kind": "skill.selected", "skill": "fable-5-1"}])
        self.assertEqual(hooks.skill_load_gap(self.root, "claude", "s")[0], [])

    def test_skip_with_reason_counts(self):
        self.rows()
        write(self.root / ".agents" / "evidence" / "skills" / "s.jsonl",
              [{"verdict": "SKIPPED", "skill": "tdd", "reason": "no code", "ts": "2026-12-05T10:00:05Z"},
               {"verdict": "USED", "skill": "code-review", "ts": "2026-12-05T10:00:06Z"}])
        self.assertEqual(hooks.skill_load_gap(self.root, "claude", "s")[0], [])

    def test_old_skip_from_an_earlier_request_does_not_count(self):
        self.rows()
        write(self.root / ".agents" / "evidence" / "skills" / "s.jsonl",
              [{"verdict": "SKIPPED", "skill": "tdd", "reason": "x", "ts": "2026-12-05T09:00:00Z"}])
        self.assertIn("tdd", hooks.skill_load_gap(self.root, "claude", "s")[0])

    def test_asked_once_is_remembered_for_this_request_only(self):
        self.rows({"kind": "skill.load_requested"})
        self.assertTrue(hooks.skill_load_gap(self.root, "claude", "s")[1])
        write(self.stream, [{"kind": "skill.load_requested"}, {"kind": "query.routed"},
                            {"kind": "skill.selected", "skill": "tdd"}])
        self.assertFalse(hooks.skill_load_gap(self.root, "claude", "s")[1])

    def test_reason_names_skills_and_the_skip_command(self):
        text = hooks.skill_gate_reason(["tdd"], self.root)
        self.assertIn("tdd", text)
        self.assertIn("skills skipped", text)
        self.assertNotIn("versions", text)
        self.assertIn("Read that skill's SKILL.md", text)
        self.assertIn("once per request", text)


class ReadFallback(unittest.TestCase):
    def run_hook(self, tool, path):
        import nexus_event
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as ws:
            with mock.patch.object(nexus_event.ep, "EOS_HOME", home),                  mock.patch.object(nexus_event, "hook_workspace", lambda payload: Path(ws)),                  mock.patch.object(nexus_event, "auto_open", lambda *a: None):
                nexus_event.observe_hook("claude", {"hook_event_name": "PostToolUse", "session_id": "abc",
                                                    "tool_name": tool, "tool_use_id": "t1",
                                                    "tool_input": {"file_path": path}})
                found = list(Path(home).rglob("claude-*.jsonl"))
                rows = [json.loads(l) for f in found for l in f.read_text().splitlines()]
        return [r for r in rows if r["kind"] == "skill.loaded"]

    def test_reading_a_skill_file_records_a_labelled_load(self):
        for path in (r"C:\p\.agents\skills\tdd\SKILL.md", "/p/.agents/skills/tdd/SKILL.md"):
            rows = self.run_hook("Read", path)
            self.assertEqual([(r["skill"], r["mechanism"]) for r in rows], [("tdd", "read-fallback")])

    def test_other_reads_record_nothing(self):
        self.assertEqual(self.run_hook("Read", "/p/.agents/skills/tdd/references/x.md"), [])
        self.assertEqual(self.run_hook("Read", "/p/docs/SKILL.md"), [])


if __name__ == "__main__":
    unittest.main()
