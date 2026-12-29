"""Integration tests for arguments of the types that YAML does not know."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from typer.testing import CliRunner

from tasktree.cli import app

RECIPE = """
variables:
  admin: someone@example.com
  nobody: no-one
tasks:
  notify:
    args:
      - who: { type: email, default: "%s" }
      - folder: { type: path, default: "." }
    outputs: [sent.txt]
    cmd: echo "{{ arg.who }} {{ arg.folder }}" > sent.txt
  release:
    deps: [notify]
    cmd: echo released
"""


class TestDefaults(unittest.TestCase):
    def setUp(self):
        tmpdir = TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        self.root = Path(tmpdir.name)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)

    def _run(self, task: str, who: str):
        (self.root / "tasktree.yaml").write_text(RECIPE % who)
        with patch.dict(os.environ, {"NO_COLOR": "1"}):
            return CliRunner().invoke(app, ["--force", task])

    def test_a_default_is_used(self):
        for task in ("notify", "release"):
            for who in ("someone@example.com", "{{ var.admin }}"):
                with self.subTest(task=task, who=who):
                    (self.root / "sent.txt").unlink(missing_ok=True)
                    result = self._run(task, who)
                    self.assertEqual(result.exit_code, 0, result.output)
                    self.assertEqual(
                        (self.root / "sent.txt").read_text().split(),
                        ["someone@example.com", "."],
                    )

    def test_a_default_is_checked_once_its_template_is_filled_in(self):
        for task in ("notify", "release"):
            with self.subTest(task=task):
                result = self._run(task, "{{ var.nobody }}")
                self.assertNotEqual(result.exit_code, 0)
                self.assertIn("'no-one' is not a valid email", result.output)
                self.assertFalse((self.root / "sent.txt").exists())


if __name__ == "__main__":
    unittest.main()
