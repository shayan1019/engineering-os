import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import skill_index  # noqa: E402


class CommandOnlySkills(unittest.TestCase):
    def test_disable_model_invocation_is_not_autoinvoked(self):
        with tempfile.TemporaryDirectory() as base:
            for name, extra in (("slash-only", "disable-model-invocation: true\n"), ("normal", "")):
                os.makedirs(os.path.join(base, name))
                with open(os.path.join(base, name, "SKILL.md"), "w", encoding="utf-8") as handle:
                    handle.write(f"---\nname: {name}\ndescription: demo\n{extra}---\nbody\n")
            old = skill_index.SOURCES
            skill_index.SOURCES = [("project-agents", base, "project")]
            try:
                entries = {e["name"]: e for e in skill_index.collect_entries()}
            finally:
                skill_index.SOURCES = old
        self.assertFalse(entries["slash-only"]["autoinvoke"])
        self.assertTrue(entries["slash-only"]["slash"])
        self.assertTrue(entries["normal"]["autoinvoke"])
        self.assertFalse(entries["normal"]["slash"])


if __name__ == "__main__":
    unittest.main()
