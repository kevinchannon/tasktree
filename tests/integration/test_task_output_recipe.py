"""Integration tests: recipe-level task_output and CLI override precedence."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tasktree.cli import app
from typer.testing import CliRunner


class TestRecipeTaskOutput(unittest.TestCase):
    def setUp(self):
        self.runner = CliRunner()
        self.original_cwd = os.getcwd()

    def tearDown(self):
        os.chdir(self.original_cwd)

    def _invoke(self, *extra):
        with TemporaryDirectory() as tmp:
            Path(tmp, "tasktree.yaml").write_text(
                "tasks:\n  t:\n    task_output: none\n    cmd: echo marker-text\n"
            )
            os.chdir(tmp)
            try:
                return self.runner.invoke(app, [*extra, "t"])
            finally:
                os.chdir(self.original_cwd)

    def test_recipe_value_suppresses_output(self):
        result = self._invoke()
        self.assertEqual(0, result.exit_code, result.output)
        self.assertNotIn("marker-text", result.output)

    def test_cli_option_overrides_recipe_value(self):
        result = self._invoke("--task-output", "all")
        self.assertEqual(0, result.exit_code, result.output)
        self.assertIn("marker-text", result.output)


if __name__ == "__main__":
    unittest.main()
