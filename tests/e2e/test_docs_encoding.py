"""E2E test for --docs when stdout cannot encode everything in the README."""

import os
import subprocess
import sys
import unittest
from pathlib import Path

USER_README = Path(__file__).parents[2] / "src" / "tasktree" / "README.md"


class TestDocsEncoding(unittest.TestCase):
    """
    Piped output on Windows is cp1252 by default, which cannot encode some of
    the README's characters. PYTHONIOENCODING reproduces that on any platform.
    """

    def test_readme_needs_more_than_cp1252(self):
        """Without this, the test below could pass while proving nothing."""
        with self.assertRaises(UnicodeEncodeError):
            USER_README.read_text(encoding="utf-8").encode("cp1252")

    def test_prints_utf8_when_stdout_is_cp1252(self):
        result = subprocess.run(
            [sys.executable, "-m", "tasktree.cli", "--docs"],
            capture_output=True,
            env={**os.environ, "PYTHONIOENCODING": "cp1252"},
            timeout=30,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, USER_README.read_bytes())


if __name__ == "__main__":
    unittest.main()
