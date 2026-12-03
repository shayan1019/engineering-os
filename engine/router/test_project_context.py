"""A project name in the conversation is a reference until the working context says otherwise."""
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path

ROUTER = Path(__file__).resolve().parent / "route_task.py"


def load():
    spec = importlib.util.spec_from_file_location("route_task_ctx", ROUTER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def profile(pid, path, alias):
    return {"id": pid, "display": pid, "path": path, "aliases": [alias], "domains": [], "tech": [],
            "preferred_skills": [], "conditional_skills": [], "invariants": [], "verify": [],
            "confidence": "HIGH"}


class ProjectContext(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="eos-ctx-")
        root = Path(cls.tmp.name)
        for name in ("alpha", "beta"):
            (root / name).mkdir()
        registry = root / ".agents" / "registry"
        registry.mkdir(parents=True)
        (registry / "PROJECT_PROFILES.json").write_text(json.dumps({
            "version": 1, "workspace_index": {},
            "profiles": [profile("alpha", "./alpha", "alphaproj"), profile("beta", "./beta", "betaproj")]}),
            encoding="utf-8")
        cls.root = str(root)
        cls.mod = load()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def resolve(self, task, cwd=None):
        return self.mod.resolve_project(task, cwd, self.root)

    def test_cwd_project_outranks_a_name_mentioned_in_text(self):
        prof, source = self.resolve("compare this with betaproj behaviour", os.path.join(self.root, "alpha"))
        self.assertEqual((prof["id"], source), ("alpha", "cwd"))

    def test_report_about_another_project_is_not_a_project_instruction(self):
        task = "Bir ajan betaproj üzerinde çalışırken şu raporu verdi: kilit başka oturuma ait. Kök nedeni bul."
        prof, source = self.resolve(task, self.root)
        self.assertIsNone(prof, source)

    def test_english_report_is_not_a_project_instruction(self):
        task = "The agent working on betaproj reported that the lock belongs to another session. Find the root cause."
        prof, _ = self.resolve(task, self.root)
        self.assertIsNone(prof)

    def test_prohibition_still_excludes_the_named_project(self):
        prof, _ = self.resolve("fix the parser. betaproj ve alphaproj dosyalarına dokunma", self.root)
        self.assertIsNone(prof)

    def test_two_projects_named_without_a_working_context_is_ambiguous(self):
        prof, source = self.resolve("sync settings between alphaproj and betaproj", self.root)
        self.assertIsNone(prof)
        self.assertEqual(source, "ambiguous")

    def test_single_direct_instruction_still_resolves_by_name(self):
        prof, source = self.resolve("fix the login bug in betaproj", self.root)
        self.assertEqual((prof["id"], source), ("beta", "alias"))


if __name__ == "__main__":
    unittest.main()
