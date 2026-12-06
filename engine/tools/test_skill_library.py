"""One skill library contract: a new project sees the user's other registered workspaces' skills, never copies them."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _eos_paths as ep  # noqa: E402


def skill(base, name, extra=""):
    folder = Path(base) / ".agents" / "skills" / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {name} skill\n{extra}---\nbody\n", encoding="utf-8")
    return folder


class LibraryRoots(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.home = self.base / "home"
        self.home.mkdir()
        self.hub, self.fresh = self.base / "hub", self.base / "fresh"
        skill(self.hub, "debugging")
        self.fresh.mkdir()
        patch = mock.patch.object(ep, "EOS_HOME", str(self.home))
        patch.start()
        self.addCleanup(patch.stop)

    def register(self, *paths, missing=(), library=None):
        rows = [{"path": str(p), "missing": str(p) in missing, "library": library is None or str(p) in library}
                for p in paths]
        (self.home / "workspaces.json").write_text(json.dumps({"workspaces": rows}), encoding="utf-8")

    def test_a_new_project_sees_the_registered_hub_library(self):
        self.register(self.hub, self.fresh)
        roots = [Path(p) for _id, p in ep.library_roots(str(self.fresh))]
        self.assertEqual(roots, [self.hub / ".agents" / "skills"])

    def test_an_unmarked_workspace_shares_nothing(self):
        self.register(self.hub, self.fresh, library=())
        self.assertEqual(ep.library_roots(str(self.fresh)), [])

    def test_a_workspace_never_lists_its_own_library_twice(self):
        self.register(self.hub, self.fresh)
        self.assertEqual(ep.library_roots(str(self.hub)), [])

    def test_missing_workspaces_are_ignored(self):
        self.register(self.hub, missing=(str(self.hub),))
        self.assertEqual(ep.library_roots(str(self.fresh)), [])

    def test_declared_roots_replace_the_automatic_list_and_empty_turns_sharing_off(self):
        other = self.base / "other"
        skill(other, "design")
        self.register(self.hub)
        (self.home / "library.json").write_text(json.dumps({"roots": [str(other / ".agents" / "skills")]}))
        self.assertEqual([Path(p) for _i, p in ep.library_roots(str(self.fresh))], [other / ".agents" / "skills"])
        (self.home / "library.json").write_text(json.dumps({"roots": []}))
        self.assertEqual(ep.library_roots(str(self.fresh)), [])


class IndexUsesTheLibrary(unittest.TestCase):
    def test_private_library_skills_are_skipped_and_nothing_is_copied(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home, hub, fresh = base / "home", base / "hub", base / "fresh"
            home.mkdir()
            fresh.mkdir()
            skill(hub, "debugging")
            skill(hub, "secret-ops", "visibility: private\n")
            (home / "workspaces.json").write_text(json.dumps({"workspaces": [{"path": str(hub), "library": True}, {"path": str(fresh)}]}))
            import os
            import subprocess
            env = dict(os.environ, EOS_HOME=str(home), EOS_WORKSPACE=str(fresh), HOME=str(base), USERPROFILE=str(base))
            code = ("import sys; sys.path.insert(0, %r); import skill_index; "
                    "print(','.join(sorted(e['name'] + ':' + e['scope'] for e in skill_index.collect_entries())))"
                    % str(Path(__file__).resolve().parent))
            out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=120)
            self.assertIn("debugging:library", out.stdout, out.stderr)
            self.assertNotIn("secret-ops", out.stdout)
            self.assertFalse((fresh / ".agents" / "skills").exists())


class Frontmatter(unittest.TestCase):
    def test_bom_and_folded_description_are_read(self):
        import skill_index
        text = "﻿---\nname: a\ndescription: >\n  Use when x\n  and y\nmetadata:\n  k: v\n---\nbody"
        data = skill_index.parse_frontmatter(text)[0]
        self.assertEqual((data["name"], data["description"], data["metadata"]), ("a", "Use when x and y", {"k": "v"}))
        self.assertEqual(skill_index.parse_frontmatter("---\nname: b\ndescription: plain\n---\n")[0]["description"], "plain")


if __name__ == "__main__":
    unittest.main()
