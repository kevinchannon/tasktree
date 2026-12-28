"""Integration tests that a variable can use another, however it is defined."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml
from typer.testing import CliRunner

from tasktree.cli import app


class TestVariablesUsedByVariables(unittest.TestCase):
    def setUp(self):
        tmpdir = TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        self.root = Path(tmpdir.name)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)

    def _write(self, name: str, recipe: dict) -> None:
        # In the order given: a variable is defined before it is used
        (self.root / name).write_text(yaml.safe_dump(recipe, sort_keys=False))

    def _assert_writes(self, expected: str, *args: str) -> None:
        """Run tt, and check what the task wrote to out.txt in the root."""
        result = CliRunner().invoke(app, list(args), env={"NO_COLOR": "1"})
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual((self.root / "out.txt").read_text().strip(), expected)

    def test_a_command_uses_a_variable(self):
        recipe = {
            "variables": {
                "base": "hello",
                "derived": {"eval": "echo {{ var.base }}-world"},
            },
            "tasks": {"main": {"cmd": "echo {{ var.derived }}> out.txt"}},
        }
        self._write("tasktree.yaml", recipe)
        self._assert_writes("hello-world", "main")

        self._write("lib.yaml", recipe)
        self._write(
            "tasktree.yaml", {"imports": [{"file": "lib.yaml", "as": "lib"}]}
        )
        (self.root / "out.txt").unlink()
        self._assert_writes("hello-world", "lib.main")


if __name__ == "__main__":
    unittest.main()
