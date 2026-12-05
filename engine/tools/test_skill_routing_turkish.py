#!/usr/bin/env python3
"""A Turkish or English website-design request reaches the design skills, not debugging, review or test plumbing."""
import json
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROUTER = os.path.join(os.path.dirname(HERE), "router", "route_task.py")
sys.path.insert(0, HERE)
import skill_index  # noqa: E402


def _has_design_skills():
    try:
        names = {e.get("name") for e in skill_index.load_index().get("entries") or []}
    except Exception:  # noqa: BLE001
        return False
    return {"frontend-design", "frontend-ui-engineering"} <= names


NEEDS_SKILLS = unittest.skipUnless(_has_design_skills(), "the design skills are not installed on this machine")


class TurkishRouting(unittest.TestCase):
    def test_turkish_stems_reach_english_skill_descriptions(self):
        tokens = skill_index.tokens("web sitesi tasarımı animasyonlu tipografi renk sistemi mobil uyumlu")
        for word in ("design", "animation", "typography", "color", "responsive", "website"):
            self.assertIn(word, tokens, word)

    def test_dotless_i_is_ascii(self):
        self.assertEqual(skill_index.normalize("TASARIMI sırası"), "tasarimi sirasi")

    @NEEDS_SKILLS
    def test_a_ui_request_ranks_front_end_skills_above_code_plumbing(self):
        task = "Lüks bir restoran için web sitesi tasarımı yap, hero bölümü, galeri, mobil uyumlu"
        names = [c["name"] for c in skill_index.resolve(task, "", k=3)["chosen"]]
        self.assertTrue({"frontend-design", "frontend-ui-engineering", "visual-design", "ui-ux-pro-max"} & set(names), names)
        self.assertNotIn("api-and-interface-design", names)

    @NEEDS_SKILLS
    def test_the_route_picks_build_and_design_skills_for_a_site(self):
        for task in ("Bir web sitesi tasarla: modern, premium, animasyonlu landing page, responsive",
                     "Create a premium website for a bakery with a landing page"):
            out = subprocess.run([sys.executable, ROUTER, "--task", task], capture_output=True, text=True,
                                 encoding="utf-8", cwd=os.path.dirname(HERE), timeout=120)
            primary = json.loads(out.stdout)["skills"]["primary"]
            self.assertIn("frontend-design", primary, task)
            self.assertIn("frontend-ui-engineering", primary, task)
            self.assertNotIn("debugging-and-error-recovery", primary, task)
            self.assertNotIn("code-review", primary, task)


if __name__ == "__main__":
    unittest.main()
