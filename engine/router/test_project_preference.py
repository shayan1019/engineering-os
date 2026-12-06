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


_HOME = tempfile.mkdtemp(prefix="eos-pref-home-")
Path(_HOME, "library.json").write_text('{"roots": []}', encoding="utf-8")  # hermetic: no shared user library


def route(workspace, task):
    run = subprocess.run([sys.executable, "-B", str(ROUTER), "--task", task, "--root", workspace, "--cwd", workspace],
                         capture_output=True, text=True, encoding="utf-8", timeout=60,
                         env={**os.environ, "PYTHONIOENCODING": "utf-8", "EOS_WORKSPACE": workspace, "EOS_HOME": _HOME})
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


class NegatedMentionsAreNotIntent(unittest.TestCase):
    """"do not touch <project>/<domain>" must not select that project's skills."""

    def test_prohibition_clause_does_not_route(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("route_task_under_test", ROUTER)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        task = "Finish the NEXUS panel. BigHeroAI, MT5, VPS veya trading sureclerine dokunma. Do not run a backtest."
        stripped = module.strip_negated(task).lower()
        self.assertIn("nexus", stripped)
        for word in ("bighero", "mt5", "backtest", "trading"):
            self.assertNotIn(word, stripped)

    def test_positive_mentions_survive(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("route_task_under_test2", ROUTER)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertIn("mt5", module.strip_negated("Fix the MT5 EA lot calculation").lower())
        self.assertIn("fix y", module.strip_negated("Do not touch X, fix Y").lower())


class AliasesMatchWholeWordsOnly(unittest.TestCase):
    def test_alias_inside_longer_word_does_not_resolve(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("route_task_alias_test", ROUTER)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory(prefix="eos-alias-") as tmp:
            registry = Path(tmp) / ".agents" / "registry"
            registry.mkdir(parents=True)
            profiles = {"profiles": [{"id": "qa", "display": "QA", "path": "./qa", "aliases": ["panel", "ups"]}]}
            (registry / "PROJECT_PROFILES.json").write_text(json.dumps(profiles), encoding="utf-8")
            self.assertIsNone(module.resolve_project("Skill Intelligence paneli ve groups", None, tmp)[0])
            self.assertEqual(module.resolve_project("fix the panel layout", None, tmp)[0]["id"], "qa")


class TaskNeedsAreProjectIndependent(unittest.TestCase):
    """The request's own needs pick skills, whatever the project is called and however a skill is named."""

    def needs(self, text):
        sys.path.insert(0, str(ROUTER.parent))
        import route_task
        return [need for need, _ in route_task.task_needs(text)]

    def test_needs_follow_the_request(self):
        self.assertEqual(self.needs("Fix a Python KeyError bug in the pandas data loader"), ["debug"])
        self.assertIn("api", self.needs("Build a REST API for orders"))
        self.assertIn("database", self.needs("Design a Postgres schema migration with indexes"))
        self.assertIn("security", self.needs("Security audit the login flow for SQL injection"))
        self.assertIn("docs", self.needs("Write documentation and an ADR"))
        self.assertIn("ui", self.needs("Design a responsive dashboard UI"))
        self.assertEqual(self.needs("hello"), [])

    def test_ordinary_words_are_not_needs(self):
        self.assertEqual(self.needs("read the rest of the file"), [])
        self.assertEqual(self.needs("open index.html"), [])
        self.assertNotIn("api", self.needs("futures contract size"))
        self.assertNotIn("continuation", self.needs("update my resume"))
        self.assertNotIn("performance", self.needs("profile the PROJECT_PROFILES file"))
        self.assertNotIn("debug", self.needs("fix typo in README"))
        self.assertNotIn("delivery", self.needs("cd into the folder and merge the branches"))
        self.assertNotIn("testing", self.needs("chase unit and lot unit"))
        self.assertIn("debug", self.needs("please fix the login bug"))
        self.assertIn("api", self.needs("design the REST API contract"))

    def test_needs_never_take_the_last_task_slot(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("frontend-ui-engineering", "debugging-and-error-recovery", "security-and-hardening",
                         "documentation-and-adrs", "test-driven-development", "api-and-interface-design"):
                skill = Path(tmp) / ".agents" / "skills" / name
                skill.mkdir(parents=True)
                (skill / "SKILL.md").write_text(f"---\nname: {name}\ndescription: fixture\n---\n", encoding="utf-8")
            picked = [x for x in route(tmp, "fix the login bug, security audit, write documentation, unit tests, REST API UI dashboard")
                      if x != "fable-5-1"]
            self.assertLessEqual(len([x for x in picked]), 4, picked)

    def test_only_loadable_skills_are_picked(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("frontend-ui-engineering", "tdd"):
                skill = Path(tmp) / ".agents" / "skills" / name
                skill.mkdir(parents=True)
                text = "\n".join(["---", f"name: {name}", f"description: fixture {name}", "---", ""])
                (skill / "SKILL.md").write_text(text, encoding="utf-8")
            picked = route(tmp, "Design a responsive dashboard UI and fix the bug")
            self.assertIn("frontend-ui-engineering", picked)
            self.assertNotIn("debugging-and-error-recovery", picked)  # not installed here: never suggested

    def test_a_skill_the_router_has_never_heard_of_is_found_by_its_name_and_description(self):
        with tempfile.TemporaryDirectory() as tmp:
            skill = Path(tmp) / ".agents" / "skills" / "csv-profiling"
            skill.mkdir(parents=True)
            text = "---\nname: csv-profiling\ndescription: Profile a CSV file: missing values, column statistics and outliers.\n---\n"
            (skill / "SKILL.md").write_text(text, encoding="utf-8")
            picked = route(tmp, "Analyse and profile sales.csv: missing values, statistics, outliers")
            self.assertIn("csv-profiling", picked)
            self.assertNotIn("api-and-interface-design", picked)  # "and" in a name is not evidence


class NameCoincidenceIsNotRelevance(unittest.TestCase):
    """A name sharing one ordinary word with the request is not a reason to load the skill."""

    def fixture(self, tmp, skills):
        for name, description in skills.items():
            folder = Path(tmp) / ".agents" / "skills" / name
            folder.mkdir(parents=True)
            text = "---\nname: %s\ndescription: %s\n---\n" % (name, description)
            (folder / "SKILL.md").write_text(text, encoding="utf-8")

    def test_meeting_notes_is_not_a_notes_application(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.fixture(tmp, {"meeting-notes": "Turn a meeting transcript into tight scannable summaries"})
            picked = route(tmp, "Write a command line notes application with add, list and delete")
            self.assertNotIn("meeting-notes", picked)

    def test_a_product_api_reference_is_not_every_api_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            skills = {"claude-api": "Reference for the Claude model endpoints, SDK parameters and streaming"}
            skills.update({"alpaca-orders-%d" % i: "Place orders through the broker api %d" % i for i in range(45)})
            self.fixture(tmp, skills)
            picked = route(tmp, "Write a todo service with a small REST api and tests")
            self.assertNotIn("claude-api", picked)

    def test_a_small_catalog_gets_the_same_protection(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.fixture(tmp, {"claude-api": "Reference for the Claude model endpoints, SDK parameters and streaming",
                               "csv-profiling": "Profile a CSV file: missing values, column statistics and outliers"})
            self.assertNotIn("claude-api", route(tmp, "Write a todo service with a small REST api and tests"))
            self.assertIn("csv-profiling", route(tmp, "Profile sales.csv: missing values and outliers"))

    def test_a_rare_word_the_description_supports_still_selects(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.fixture(tmp, {"csv-profiling": "Profile a CSV file: missing values, column statistics and outliers"})
            self.assertIn("csv-profiling", route(tmp, "Profile sales.csv: missing values and outliers"))


if __name__ == "__main__":
    unittest.main()
