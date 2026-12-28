"""Integration test for recipe names that Python's dictionaries use for methods."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from typer.testing import CliRunner

from tasktree.cli import app

RECIPE = """
variables: { values: from-var }
tasks:
  main:
    desc: Uses {{ var.values }}
    args: [{ items: { default: from-arg } }]
    deps: [{ write: ["{{ arg.items }}-{{ var.values }}"] }]
    outputs: ["{{ arg.items }}.txt"]
    cmd: echo x > "{{ arg.items }}.txt"
  write:
    args: [keys]
    cmd: echo x > "{{ arg.keys }}.txt"
"""


class TestNamesLikePythonMethods(unittest.TestCase):
    def setUp(self):
        tmpdir = TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        self.root = Path(tmpdir.name)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)
        (self.root / "tasktree.yaml").write_text(RECIPE)

    def _run(self, *args: str) -> str:
        result = CliRunner().invoke(app, list(args), env={"NO_COLOR": "1"})
        self.assertEqual(result.exit_code, 0, result.output)
        return " ".join(result.output.split())

    def test_they_are_filled_in_when_a_task_runs(self):
        self._run("main")

        made = sorted(path.name for path in self.root.glob("*.txt"))
        self.assertEqual(made, ["from-arg-from-var.txt", "from-arg.txt"])

    def test_they_are_filled_in_for_display(self):
        self.assertIn("Uses from-var", self._run("--list"))
        self.assertIn("Uses from-var", self._run("--show", "main"))


if __name__ == "__main__":
    unittest.main()
