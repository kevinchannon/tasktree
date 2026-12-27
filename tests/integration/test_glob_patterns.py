"""Integration tests for glob patterns in a task's inputs and outputs."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from typer.testing import CliRunner

from tasktree.cli import app

RECIPE = """\
tasks:
  build:
    inputs: ["src/**"]
    outputs: ["out/**/*.log"]
    cmd: python -c "import pathlib, uuid; p = pathlib.Path('out/a/b'); p.mkdir(parents=True, exist_ok=True); (p / 'run.log').write_text(uuid.uuid4().hex)"
"""


class TestRecursivePatterns(unittest.TestCase):
    """
    Test that files at any depth decide whether a task runs.
    """

    def setUp(self):
        self._tmpdir = TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        self.root = Path(self._tmpdir.name)
        (self.root / "src" / "x" / "y").mkdir(parents=True)
        (self.root / "src" / "x" / "y" / "deep.c").write_text("1")
        (self.root / "tasktree.yaml").write_text(RECIPE)
        os.chdir(self.root)

    def _build(self) -> str:
        """Run the task, and return what the run that made its output wrote."""
        result = CliRunner().invoke(app, ["build"], env={"NO_COLOR": "1"})
        self.assertEqual(result.exit_code, 0, result.output)
        return (self.root / "out" / "a" / "b" / "run.log").read_text()

    def test_unchanged_files_do_not_rerun_the_task(self):
        self.assertEqual(self._build(), self._build())

    def test_a_deep_input_reruns_the_task(self):
        first = self._build()
        deep = self.root / "src" / "x" / "y" / "deep.c"
        later = deep.stat().st_mtime + 10
        os.utime(deep, (later, later))

        self.assertNotEqual(self._build(), first)

    def test_a_new_deep_input_reruns_the_task(self):
        first = self._build()
        (self.root / "src" / "x" / "new.c").write_text("2")

        self.assertNotEqual(self._build(), first)

    def test_a_deleted_deep_output_reruns_the_task(self):
        first = self._build()
        (self.root / "out" / "a" / "b" / "run.log").unlink()

        self.assertNotEqual(self._build(), first)


if __name__ == "__main__":
    unittest.main()
