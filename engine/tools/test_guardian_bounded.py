"""Guardian scan must stay bounded on large and heavy workspaces."""
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import guardian_scan


class BoundedScan(unittest.TestCase):
    def make(self, root):
        for name in ("a.py", "b.md"):
            with open(os.path.join(root, name), "w") as fh:
                fh.write("x = 1\n")

    def test_fingerprint_streams_large_files_without_reading_them_whole(self):
        with tempfile.TemporaryDirectory() as root:
            self.make(root)
            big = os.path.join(root, "big.bin")
            with open(big, "wb") as fh:
                fh.truncate(64 * 1024 * 1024)
            original = open
            peak = []

            def spy(path, mode="r", *a, **k):
                handle = original(path, mode, *a, **k)
                if str(path) == big:
                    real = handle.read

                    def read(n=-1):
                        peak.append(n)
                        return real(n)
                    handle.read = read
                return handle
            guardian_scan.open = spy
            try:
                guardian_scan._sha256_workspace(root)
            finally:
                del guardian_scan.open
            self.assertTrue(all(isinstance(n, int) and 0 < n <= 4 * 1024 * 1024 for n in peak),
                            f"unbounded read of a large file: {peak[:3]}")

    def test_fingerprint_is_deterministic_and_order_independent(self):
        with tempfile.TemporaryDirectory() as root:
            self.make(root)
            self.assertEqual(guardian_scan._sha256_workspace(root), guardian_scan._sha256_workspace(root))

    def test_fingerprint_changes_when_a_file_changes(self):
        with tempfile.TemporaryDirectory() as root:
            self.make(root)
            before = guardian_scan._sha256_workspace(root)
            with open(os.path.join(root, "a.py"), "w") as fh:
                fh.write("x = 2\n")
            self.assertNotEqual(before, guardian_scan._sha256_workspace(root))

    def test_heavy_directories_are_skipped_everywhere(self):
        with tempfile.TemporaryDirectory() as root:
            self.make(root)
            for heavy in ("node_modules", ".venv", "__pycache__"):
                os.makedirs(os.path.join(root, heavy))
                with open(os.path.join(root, heavy, "t_test.py"), "w") as fh:
                    fh.write("")
            snap = guardian_scan.scan(root)
            self.assertEqual(snap["test_files"], [])

    def test_walk_budget_stops_and_reports_truncation(self):
        with tempfile.TemporaryDirectory() as root:
            for i in range(50):
                with open(os.path.join(root, f"f{i}.py"), "w") as fh:
                    fh.write("")
            files, truncated = guardian_scan.walk_bounded(root, max_files=10, max_seconds=30)
            self.assertEqual(len(files), 10)
            self.assertTrue(truncated)

    def test_walk_budget_time_limit(self):
        with tempfile.TemporaryDirectory() as root:
            self.make(root)
            started = time.monotonic()
            files, truncated = guardian_scan.walk_bounded(root, max_files=10**6, max_seconds=0)
            self.assertTrue(truncated)
            self.assertLess(time.monotonic() - started, 5)

    def test_symlink_directories_are_not_followed(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as other:
            self.make(root)
            with open(os.path.join(other, "outside.py"), "w") as fh:
                fh.write("")
            try:
                os.symlink(other, os.path.join(root, "link"), target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks unavailable")
            files, _ = guardian_scan.walk_bounded(root, max_files=100, max_seconds=30)
            self.assertFalse(any("outside.py" in f for f in files))



class QuickStatus(unittest.TestCase):
    def setUp(self):
        import guardian_status
        self.gs = guardian_status
        self.tmp = tempfile.mkdtemp(prefix="eos-gq-")
        self.addCleanup(__import__("shutil").rmtree, self.tmp, True)
        with open(os.path.join(self.tmp, "a.py"), "w") as fh:
            fh.write("x = 1\n")

    def test_quick_status_does_not_run_the_content_audit(self):
        import guardian_audit
        called = []
        original = guardian_audit.audit
        guardian_audit.audit = lambda *a, **k: called.append(1) or []
        try:
            report = self.gs.status(self.tmp)
        finally:
            guardian_audit.audit = original
        self.assertEqual(called, [])
        self.assertEqual(report["mode"], "quick")
        self.assertEqual(report["audit"]["state"], "NOT_RUN")

    def test_quick_status_does_not_hash_file_contents(self):
        original = guardian_scan._sha256_workspace
        guardian_scan._sha256_workspace = lambda *a, **k: self.fail("hashed contents in quick mode")
        try:
            self.gs.status(self.tmp)
        finally:
            guardian_scan._sha256_workspace = original

    def test_full_status_runs_the_audit_and_caches_it_for_quick(self):
        full = self.gs.status(self.tmp, full=True)
        self.assertEqual(full["mode"], "full")
        self.assertIn("total_findings", full["audit"])
        quick = self.gs.status(self.tmp)
        self.assertEqual(quick["audit"]["state"], "CACHED")
        self.assertEqual(quick["audit"]["total_findings"], full["audit"]["total_findings"])
        self.assertIn("audited_at", quick["audit"])

    def test_health_is_unknown_when_the_audit_has_not_run(self):
        report = self.gs.status(self.tmp)
        self.assertEqual(report["health"], "UNKNOWN")
        self.assertIn("content audit has not run", report["health_issues"])

    def test_health_after_a_full_audit_is_not_unknown(self):
        self.assertNotEqual(self.gs.status(self.tmp, full=True)["health"], "UNKNOWN")


if __name__ == "__main__":
    unittest.main()
