"""Integration tests for listing tasks from imported recipe files."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from typer.testing import CliRunner

from tasktree.cli import app


class ListTestCase(unittest.TestCase):
    """
    Base class running `tt` against a recipe tree written to a temp dir.
    """

    FILES: dict[str, str] = {}

    def setUp(self):
        tmpdir = TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        for name, content in self.FILES.items():
            (Path(tmpdir.name) / name).write_text(content)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmpdir.name)

    def tt(self, *args: str):
        return CliRunner().invoke(app, list(args), env={"NO_COLOR": "1"})


class TestListLabelArgument(ListTestCase):
    """
    Test the optional import label after --list.
    """

    FILES = {"tasktree.yaml": "tasks:\\n  build:\\n    cmd: echo build\\n"}

    def test_more_than_one_label_is_rejected(self):
        result = self.tt("-l", "foo", "bar")

        self.assertEqual(result.exit_code, 1)
        self.assertIn("at most one import label", result.stdout)


if __name__ == "__main__":
    unittest.main()
