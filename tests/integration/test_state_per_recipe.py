"""Tests that recipes in the same project keep their state apart."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from typer.testing import CliRunner

from tasktree.cli import app


class TestStatePerRecipe(unittest.TestCase):
    """
    Test running several recipes from one project root.
    """

    def setUp(self):
        temp_dir = TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.root = Path(temp_dir.name)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)
        (self.root / "in.txt").touch()

    def write_recipe(self, name: str, text: str) -> None:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def task_ran(self, *args: str) -> bool:
        result = CliRunner().invoke(app, list(args), env={"NO_COLOR": "1"})
        self.assertEqual(result.exit_code, 0, result.output)
        return "Running: " in result.output

    def test_running_another_recipe_keeps_a_task_up_to_date(self):
        self.write_recipe(
            "tasktree.yaml",
            "tasks:\n  build:\n    inputs: [in.txt]\n    cmd: echo building\n",
        )
        self.write_recipe("other.yaml", "tasks:\n  other:\n    cmd: echo other\n")
        self.assertTrue(self.task_ran("build"))
        self.assertFalse(self.task_ran("build"))

        self.assertTrue(self.task_ran("--tasks", "other.yaml", "other"))

        self.assertFalse(self.task_ran("build"))

    def test_identical_task_in_another_recipe_still_runs(self):
        recipe = (
            "tasks:\n  where:\n    inputs: [in.txt]\n"
            '    cmd: echo "{{ tt.recipe_dir }}"\n'
        )
        self.write_recipe("tasktree.yaml", recipe)
        self.write_recipe("sub/x.yaml", recipe)

        self.assertTrue(self.task_ran("where"))
        self.assertTrue(self.task_ran("--tasks", "sub/x.yaml", "where"))

        self.assertFalse(self.task_ran("where"))
        self.assertFalse(self.task_ran("--tasks", "sub/x.yaml", "where"))

    def test_naming_the_default_recipe_uses_the_same_state(self):
        self.write_recipe(
            "tasktree.yaml",
            "tasks:\n  build:\n    inputs: [in.txt]\n    cmd: echo building\n",
        )
        self.assertTrue(self.task_ran("build"))
        self.assertFalse(self.task_ran("--tasks", "./tasktree.yaml", "build"))

    def test_input_that_matches_every_recipe_does_not_match_the_state(self):
        self.write_recipe(
            "tasktree.yaml",
            "tasks:\n  lint:\n    inputs: ['**/*.yaml']\n    cmd: echo linting\n",
        )
        self.assertTrue(self.task_ran("lint"))
        self.assertFalse(self.task_ran("lint"))

    def test_task_is_still_up_to_date_after_upgrading(self):
        recipe = "tasks:\n  build:\n    inputs: [in.txt]\n    cmd: echo building\n"
        self.write_recipe("tasktree.yaml", recipe)
        self.write_recipe("other.yaml", recipe)
        self.assertTrue(self.task_ran("build"))
        # The entries are as older versions wrote them; only the place differs
        old_state = self.root / ".tasktree-state"
        (self.root / ".tasktree/state/tasktree.yaml.state").rename(old_state)

        self.assertFalse(self.task_ran("build"))
        self.assertFalse(old_state.exists())
        self.assertTrue(self.task_ran("--tasks", "other.yaml", "build"))

    def test_state_folder_is_ignored_by_git(self):
        self.write_recipe("tasktree.yaml", "tasks:\n  build:\n    cmd: echo building\n")
        self.task_ran("build")

        state_dir = self.root / ".tasktree" / "state"
        self.assertEqual((state_dir / ".gitignore").read_text(), "*\n")
        self.assertTrue((state_dir / "tasktree.yaml.state").exists())


if __name__ == "__main__":
    unittest.main()
