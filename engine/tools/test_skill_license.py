"""A skill's own license claim is only as good as the repository evidence behind it."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import skill_acquire as sa  # noqa: E402


def staged(root, declared, repo_license="", readme_license=""):
    folder = sa._fixture(Path(root), name="demo-skill")
    text = "---\nname: demo-skill\ndescription: Formats tables\n"
    if declared:
        text += f"license: {declared}\n"
    (folder / "SKILL.md").write_text(text + "---\nUse this skill to format tables.\n", encoding="utf-8")
    sa.write_record(folder, {**sa.PINNED, "repo_license": repo_license, "readme_license": readme_license})
    return folder


class LicenseCorroboration(unittest.TestCase):
    def verdict(self, **kw):
        with tempfile.TemporaryDirectory() as root:
            result = sa.vet_directory(staged(root, **kw))
            return result["verdict"], result["license"]

    def test_declared_only_is_not_enough(self):
        verdict, licence = self.verdict(declared="MIT")
        self.assertEqual(verdict, "NEEDS_APPROVAL")
        self.assertIn("declared by the skill only", licence)

    def test_readme_statement_corroborates_the_declaration(self):
        self.assertEqual(self.verdict(declared="MIT", readme_license="MIT"), ("PASS", "MIT"))

    def test_license_file_corroborates_the_declaration(self):
        self.assertEqual(self.verdict(declared="MIT", repo_license="MIT"), ("PASS", "MIT"))

    def test_conflicting_declarations_need_a_person(self):
        verdict, licence = self.verdict(declared="MIT", readme_license="Apache-2.0")
        self.assertEqual(verdict, "NEEDS_APPROVAL")
        self.assertIn("conflicting", licence)

    def test_unrecognised_readme_text_is_no_evidence(self):
        self.assertEqual(self.verdict(declared="MIT", readme_license="UNRECOGNISED")[0], "NEEDS_APPROVAL")

    def test_the_repository_license_covers_a_skill_that_declares_nothing(self):
        self.assertEqual(self.verdict(declared="", repo_license="MIT"), ("PASS", "MIT"))

    def test_readme_parser(self):
        self.assertEqual(sa.readme_license_id("# X\n\n## License\n\nMIT\n"), "MIT")
        self.assertEqual(sa.readme_license_id("## License\n\nApache-2.0"), "Apache-2.0")
        self.assertEqual(sa.readme_license_id("# no license heading"), "")
        self.assertEqual(sa.readme_license_id("## License\n\nCustom terms"), "UNRECOGNISED")


if __name__ == "__main__":
    unittest.main()
