"""graph_freshness resolves projects that are not in the profile registry (general software projects)."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


class GeneralProjectResolution(unittest.TestCase):
    def setUp(self):
        import graph_freshness
        self.module = graph_freshness
        self.tmp = tempfile.TemporaryDirectory(prefix="eos-graph-")
        self.root = Path(self.tmp.name) / "My Service"
        self.root.mkdir()
        self.saved = {key: os.environ.get(key) for key in ("EOS_WORKSPACE", "EOS_NEXUS_WORKSPACE")}
        os.environ["EOS_WORKSPACE"] = str(self.root)
        os.environ.pop("EOS_NEXUS_WORKSPACE", None)

    def tearDown(self):
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.tmp.cleanup()

    def test_auto_id_of_the_workspace_in_scope(self):
        self.assertEqual(os.path.normcase(self.module.project_root("auto-my-service")), os.path.normcase(str(self.root)))

    def test_directory_path(self):
        self.assertEqual(os.path.normcase(self.module.project_root(str(self.root))), os.path.normcase(str(self.root)))

    def test_report_without_a_graph_is_honest(self):
        self.assertEqual(self.module.report("auto-my-service")["verdict"], "NO_GRAPH")

    def test_unknown_project_is_still_blocked(self):
        with self.assertRaises(SystemExit):
            self.module.project_root("auto-does-not-exist-anywhere")


if __name__ == "__main__":
    unittest.main()
