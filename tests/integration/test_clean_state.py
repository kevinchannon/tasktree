"""Integration tests for --clean option and its aliases."""

import os
import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from typer.testing import CliRunner

from tasktree.cli import app
from fixture_utils import copy_fixture_files


def strip_ansi_codes(text: str) -> str:
    """
    Remove ANSI escape sequences from text.
    """
    ansi_escape = re.compile(r"\x1b\[[0-9;]*m")
    return ansi_escape.sub("", text)


class TestCleanState(unittest.TestCase):
    """
    Test that --clean and its aliases work correctly.
    """

    def setUp(self):
        """
        Set up test fixtures.
        """
        self.runner = CliRunner()
        self.env = {"NO_COLOR": "1"}  # Disable color output for consistent assertions

    def test_clean_removes_state_file(self):
        """
        Test that --clean removes the state file.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            copy_fixture_files("clean_removes_state_file", project_root)

            # Run a task to create state file
            original_cwd = os.getcwd()
            try:
                os.chdir(project_root)
                result = self.runner.invoke(app, ["build"], env=self.env)
                self.assertEqual(result.exit_code, 0)

                # Verify state file was created
                state_file = project_root / ".tasktree/state/tasktree.yaml.state"
                self.assertTrue(state_file.exists())

                result = self.runner.invoke(app, ["--clean"], env=self.env)
                self.assertEqual(result.exit_code, 0)
                self.assertIn("Removed", strip_ansi_codes(result.stdout))

                # Verify state file was removed
                self.assertFalse(state_file.exists())
            finally:
                os.chdir(original_cwd)

    def test_clean_when_no_state_file(self):
        """
        Test that --clean handles missing state file gracefully.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            copy_fixture_files("clean_when_no_state_file", project_root)

            # State file doesn't exist yet
            state_file = project_root / ".tasktree/state/tasktree.yaml.state"
            self.assertFalse(state_file.exists())

            original_cwd = os.getcwd()
            try:
                os.chdir(project_root)
                result = self.runner.invoke(app, ["--clean"], env=self.env)
                self.assertEqual(result.exit_code, 0)
                self.assertIn("No state found", strip_ansi_codes(result.stdout))
            finally:
                os.chdir(original_cwd)


class TestWhatCleanRemoves(unittest.TestCase):
    """
    Test which files --clean removes, and which it leaves.
    """

    def setUp(self):
        temp_dir = TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.root = Path(temp_dir.name)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)
        recipe = "tasks:\n  build:\n    cmd: echo building\n"
        (self.root / "tasktree.yaml").write_text(recipe)
        (self.root / "sub").mkdir()
        (self.root / "sub" / "x.yaml").write_text(recipe)

    def tt(self, *args: str) -> str:
        result = CliRunner().invoke(app, list(args), env={"NO_COLOR": "1"})
        self.assertEqual(result.exit_code, 0, result.output)
        return result.output

    def test_removes_the_state_of_every_recipe(self):
        self.tt("build")
        self.tt("--tasks", "sub/x.yaml", "build")
        self.tt("--clean")
        self.assertFalse((self.root / ".tasktree/state").exists())

    def test_finds_the_state_of_a_recipe_named_with_tasks(self):
        self.tt("--tasks", "sub/x.yaml", "build")
        self.tt("--tasks", "sub/x.yaml", "--clean")
        self.assertFalse((self.root / ".tasktree/state").exists())

    def test_removes_the_state_of_an_older_version(self):
        old_state = self.root / ".tasktree-state"
        old_state.write_text("{}")
        self.assertIn("Removed", self.tt("--clean"))
        self.assertFalse(old_state.exists())

    def test_leaves_other_files_in_the_tasktree_folder(self):
        self.tt("build")
        other = self.root / ".tasktree" / "other.yml"
        other.touch()
        self.tt("--clean")
        self.assertTrue(other.exists())

    @unittest.skipIf(os.name == "nt", "Symlinks need extra rights on Windows")
    def test_removes_a_link_but_not_the_folder_it_points_to(self):
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "kept.txt").touch()
        state_dir = self.root / ".tasktree" / "state"
        state_dir.parent.mkdir()
        state_dir.symlink_to(elsewhere, target_is_directory=True)
        self.assertIn("Removed", self.tt("--clean"))
        self.assertFalse(state_dir.is_symlink())
        self.assertTrue((elsewhere / "kept.txt").exists())

    def test_says_why_state_cannot_be_removed(self):
        self.tt("build")
        with patch(
            "tasktree.cli_commands.clean_state.shutil.rmtree",
            side_effect=PermissionError(13, "Permission denied", "[x].state"),
        ):
            result = CliRunner().invoke(app, ["--clean"], env={"NO_COLOR": "1"})
        self.assertEqual(result.exit_code, 1)
        self.assertIsInstance(result.exception, SystemExit)
        self.assertIn("Permission denied: '[x].state'", " ".join(result.output.split()))


if __name__ == "__main__":
    unittest.main()
