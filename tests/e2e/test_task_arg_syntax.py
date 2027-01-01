"""E2E test for setting a task's arguments with the syntax of other tools."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from . import run_tasktree_cli

RECIPE = """
tasks:
  build:
    args:
      - f|file
      - out-dir
      - quiet: { default: true }
      - extra
    cmd: echo {{ arg.file }} {{ arg.out_dir }} {{ arg.quiet }} {{ arg.extra }} > out.txt
"""


class TestTaskArgSyntax(unittest.TestCase):
    """
    Test that a real command line reaches the task as it was typed.
    """

    def test_every_way_of_setting_an_argument(self):
        """
        Test them in one command, as they must not get in each other's way.
        """
        with TemporaryDirectory() as folder:
            project = Path(folder)
            (project / "tasktree.yaml").write_text(RECIPE)

            result = run_tasktree_cli(
                ["build", "-f", "a.txt", "--out-dir=b", "--no-quiet", "extra=--c"],
                cwd=project,
            )

            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(
                (project / "out.txt").read_text().strip(), "a.txt b false --c"
            )
