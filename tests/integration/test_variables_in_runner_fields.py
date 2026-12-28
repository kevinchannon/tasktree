"""Integration tests for ``{{ var.* }}`` in runner and interpreter definitions."""

import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml
from typer.testing import CliRunner

from tasktree.cli import app

# Python rather than a shell, so that these run on every platform
WRITE_VALUE = "open('out.txt', 'w').write(value)"


class TestVariablesInRunnerFields(unittest.TestCase):
    def setUp(self):
        tmpdir = TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        self.root = Path(tmpdir.name)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)

    def _interpreter(self, value: str) -> dict:
        python = Path(sys.executable).as_posix()
        return {"cmd": f'"{python}"', "ext": ".py", "preamble": f"value = '{value}'"}

    def _value_seen_by(self, task: dict, **recipe) -> str:
        """Run a task, and return the value that its interpreter was given."""
        recipe = {
            "variables": {"greeting": "hello"},
            "tasks": {"main": {"cmd": WRITE_VALUE, **task}},
            **recipe,
        }
        (self.root / "tasktree.yaml").write_text(yaml.safe_dump(recipe))
        result = CliRunner().invoke(app, ["--force", "main"], env={"NO_COLOR": "1"})
        self.assertEqual(result.exit_code, 0, result.output)
        return (self.root / "out.txt").read_text()

    def test_a_runners_interpreter_can_use_any_template(self):
        for template, expected in (
            ("{{ var.greeting }}", "hello"),
            ("{{ var.greeting | upper }}", "HELLO"),
            ("{% if var.greeting == \"hello\" %}yes{% endif %}", "yes"),
        ):
            with self.subTest(template=template):
                value = self._value_seen_by(
                    {"runner": "r"},
                    runners={"r": {"interpreter": self._interpreter(template)}},
                )
                self.assertEqual(value, expected)

    def test_a_tasks_own_interpreter_can_use_variables(self):
        interpreter = self._interpreter("{{ var.greeting | upper }}")
        self.assertEqual(self._value_seen_by({"interpreter": interpreter}), "HELLO")


if __name__ == "__main__":
    unittest.main()
