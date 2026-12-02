"""A project's preferred skills are a bias, not relevance: they must not flood unrelated prompts.

Regression for: in a trading project "read the panel file" selected backtest, mt5-trading,
mql-developer, qc-audit and risk-management. Hermetic: builds a temp workspace and fixture skills.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROUTER = Path(__file__).resolve().parent / "route_task.py"
PREFERRED = ["backtest", "backtesting", "mt5-trading", "mql-developer", "qc-audit", "risk-management"]
OTHER = ["review-changes", "debugging-and-error-recovery", "tdd"]


def route(workspace, task):
    run = subprocess.run([sys.executable, "-B", str(ROUTER), "--task", task, "--root", workspace, "--cwd", workspace],
                         capture_output=True, text=True, encoding="utf-8", timeout=60,
                         env={**os.environ, "PYTHONIOENCODING": "utf-8", "EOS_WORKSPACE": workspace})
    return json.loads(run.stdout)["skills"]["primary"]


class ProjectPreferenceIsNotRelevance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="eos-pref-")
        root = Path(cls.tmp.name)
        for name in PREFERRED + OTHER:
            folder = root / ".agents" / "skills" / name
            folder.mkdir(parents=True)
            metadata = "domains: [trading]\n" if name in PREFERRED else ""
            (folder / "SKILL.md").write_text(
                f"---\nname: {name}\ndescription: fixture\n{metadata}---\n", encoding="utf-8")
        registry = root / ".agents" / "registry"
        registry.mkdir(parents=True)
        profile = {"id": "tradingapp", "display": "TradingApp", "path": ".", "aliases": ["tradingapp"],
                   "domains": ["trading"], "tech": ["python"], "preferred_skills": PREFERRED,
                   "conditional_skills": [], "invariants": [], "verify": [], "confidence": "HIGH"}
        (registry / "PROJECT_PROFILES.json").write_text(
            json.dumps({"version": 1, "profiles": [profile], "workspace_index": {}}), encoding="utf-8")
        cls.root = str(root)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_unrelated_prompts_load_no_preferred_skill(self):
        for task in ("tradingapp panel dosyasini oku", "tradingapp python modulunu incele", "tradingapp hook hatasini coz"):
            chosen = set(route(self.root, task))
            self.assertFalse(chosen & set(PREFERRED), f"{task!r} selected {sorted(chosen & set(PREFERRED))}")

    def test_related_prompts_still_load_the_matching_preferred_skill(self):
        self.assertIn("mt5-trading", route(self.root, "tradingapp MT5 EA lot hesabini duzelt"))
        self.assertIn("risk-management", route(self.root, "tradingapp risk yonetimi kurallarini denetle"))
        self.assertIn("backtest", route(self.root, "tradingapp backtest sonucunu karsilastir"))

    def test_explicit_skill_name_is_always_honoured(self):
        self.assertIn("qc-audit", route(self.root, "tradingapp qc-audit calistir"))


if __name__ == "__main__":
    unittest.main()
