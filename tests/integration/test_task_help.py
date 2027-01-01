"""Integration tests for the help of one task, as in ``tt build --help``."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from click.testing import Result
from typer.testing import CliRunner

from tasktree.cli import app

RECIPE = """
variables:
  place: the cloud
  used_to_run: { eval: echo ran > evaluated.txt }

tasks:
  prepare:
    cmd: echo prepared > prepared.txt

  deploy:
    desc: Deploy to {{ var.place }}
    deps: [prepare]
    args:
      - region
      - e|env: { default: staging }
      - $dry_run: { default: "no" }
      - v|verbose: { type: bool, default: false }
    # No quotes, as echo prints them on Windows
    cmd: echo {{ arg.region }} {{ arg.env }} {{ var.used_to_run }} > deployed.txt

  plain:
    cmd: echo plain > plain.txt

  hidden:
    private: true
    desc: Not in the list
    cmd: echo hidden > hidden.txt
"""


class TestTaskHelp(unittest.TestCase):
    """
    Test asking for help after the name of a task.
    """

    def setUp(self):
        """
        Work in a project that has the recipe.
        """
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(folder.name)
        Path("tasktree.yaml").write_text(RECIPE)

    def _run(self, *args: str) -> Result:
        return CliRunner().invoke(app, args, env={"NO_COLOR": "1"})

    def _assert_shows_help(self, result: Result, task: str = "deploy") -> None:
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn(f"Usage: tt {task}", result.output)
        self.assertEqual([path.name for path in Path().iterdir()], ["tasktree.yaml"])

    def test_shows_what_the_task_is_for_and_its_arguments(self):
        """
        Test that names are shown as they are typed.
        """
        result = self._run("deploy", "--help")

        self._assert_shows_help(result)
        self.assertIn("Usage: tt deploy [ARGUMENTS]", result.output)
        self.assertIn("Deploy to the cloud", result.output)
        names = [line.strip() for line in result.output.splitlines()]
        for name in ("--region", "-e, --env", "--dry-run", "-v, --verbose / --no-verbose"):
            self.assertIn(name, names)
        self.assertRegex(result.output, r"-h, --help +Show this message")

    def test_works_wherever_it_is_typed(self):
        """
        Test that mistakes in the other arguments do not matter.
        """
        for words in (
            ["-h"],
            ["eu", "--help"],
            ["--env", "prod", "-h"],
            ["--env=prod", "--help"],
            ["--verbose", "--help"],
            ["--unknown", "--help"],
            ["--help", "--env"],
            ["--help", "--", "x"],
        ):
            with self.subTest(words):
                self._assert_shows_help(self._run("deploy", *words))

    def test_is_a_value_where_one_is_expected(self):
        """
        Test that the task runs, with everything that it needs.
        """
        for words, expected in (
            (["--region", "--help"], "--help staging"),
            (["--region=x", "-e", "-h"], "x -h"),
            (["region=--help"], "--help staging"),
            (["--", "--help"], "--help staging"),
        ):
            with self.subTest(words):
                result = self._run("deploy", *words)

                self.assertEqual(result.exit_code, 0, result.output)
                self.assertNotIn("Usage:", result.output)
                self.assertEqual(Path("deployed.txt").read_text().strip(), expected)
                self.assertTrue(Path("prepared.txt").exists())

    def test_task_without_arguments_or_description(self):
        """
        Test that the usage does not offer any arguments.
        """
        result = self._run("plain", "--help")

        self._assert_shows_help(result, "plain")
        self.assertNotIn("[ARGUMENTS]", result.output)

    def test_private_task_has_help(self):
        """
        Test that it does, as it can be run by name.
        """
        result = self._run("hidden", "--help")

        self._assert_shows_help(result, "hidden")
        self.assertIn("Not in the list", result.output)

    def test_unknown_task_is_an_error(self):
        """
        Test that it is the same one as without --help.
        """
        result = self._run("nope", "--help")

        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn("Task not found: nope", result.output)

    def test_arguments_that_are_not_valid_are_an_error(self):
        """
        Test that the error says what is wrong with them.
        """
        Path("tasktree.yaml").write_text(
            "variables: { size: big }\n"
            "tasks:\n  build:\n    args:\n"
            '      - count: { type: int, default: "{{ var.size }}" }\n'
            "    cmd: echo\n"
        )
        result = self._run("build", "--help")

        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn("count", result.output)
        self.assertNotIn("Traceback", result.output)

    def test_help_of_tt_is_unchanged(self):
        """
        Test that --help before a task's name is still about tt.
        """
        for words in (["--help"], ["--help", "deploy"]):
            with self.subTest(words):
                result = self._run(*words)

                self.assertEqual(result.exit_code, 0, result.output)
                self.assertIn("--log-level", result.output)
