"""The product version is one value in four places; a bump that misses one breaks the locked installer build."""
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class VersionConsistency(unittest.TestCase):
    def read(self, relative):
        return (ROOT / relative).read_bytes()

    def test_version_file_is_one_line_with_a_newline(self):
        raw = self.read("VERSION")
        self.assertTrue(raw.endswith(b"\n"), "VERSION must keep its trailing newline")
        self.assertEqual(raw.count(b"\n"), 1)
        self.assertRegex(raw.decode().strip(), r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?$")

    def test_cargo_manifest_and_lock_carry_the_same_version(self):
        version = self.read("VERSION").decode().strip()
        toml = self.read("cli/Cargo.toml").decode()
        lock = self.read("cli/Cargo.lock").decode()
        self.assertEqual(re.search(r'(?m)^version = "([^"]+)"', toml).group(1), version)
        self.assertEqual(re.search(r'name = "eos"\nversion = "([^"]+)"', lock).group(1), version)

    def test_byte_exact_storage_has_no_carriage_returns(self):
        for relative in ("VERSION", "cli/Cargo.toml", "cli/Cargo.lock"):
            self.assertNotIn(b"\r", self.read(relative), relative)


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]])
