"""Integration tests for the ways to set a task's arguments on the command line."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from click.testing import Result
from typer.testing import CliRunner

from tasktree.cli import app

RECIPE = """
tasks:
  greet:
    args:
      - greeting: { default: hello }
      - name: { default: world }
    # No quotes, as echo prints them on Windows
    cmd: echo {{ arg.greeting }} {{ arg.name }} > greeting.txt

  shout:
    args:
      - loud: { type: bool, default: true }
    cmd: echo {{ arg.loud }} > loud.txt
"""


class TestTaskArgSyntax(unittest.TestCase):
    """
    Test setting arguments of a task that is run from the command line.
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

    def _run(self, *args: str, task: str = "greet") -> Result:
        return CliRunner().invoke(app, [task, *args], env={"NO_COLOR": "1"})

    def test_named_and_positional_values_can_be_mixed(self):
        """
        Test that a positional value still works alongside a named one.
        """
        result = self._run("hi", "name=Ada")

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(Path("greeting.txt").read_text().strip(), "hi Ada")

    def test_setting_an_argument_twice_is_an_error(self):
        """
        Test that the task does not run, and the error names the argument.
        """
        result = self._run("greeting=hi", "Ada")

        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn("Argument given more than once: greeting", result.output)
        self.assertFalse(Path("greeting.txt").exists())

    def test_a_name_can_be_given_with_dashes(self):
        """
        Test that --name=value reaches the task, and not the options of tt.
        """
        result = self._run("--name=Ada", "--greeting=good morning")

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(Path("greeting.txt").read_text().strip(), "good morning Ada")

    def test_unknown_name_says_how_to_pass_it_as_a_value(self):
        """
        Test that the error helps someone who meant the text as a value.
        """
        for name in ("--colour", "colour"):
            with self.subTest(name):
                result = self._run(f"{name}=[red]")

                self.assertEqual(result.exit_code, 1, result.output)
                self.assertIn(f"Unknown argument: {name}", result.output)
                self.assertIn("put it after '--'", result.output)
                self.assertIn(f"-- {name}=[red]", result.output)
                self.assertFalse(Path("greeting.txt").exists())

    def test_a_value_can_follow_its_name(self):
        """
        Test that --name value reaches the task, and not the options of tt.
        """
        result = self._run("--name", "Ada", "--greeting", "good morning")

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(Path("greeting.txt").read_text().strip(), "good morning Ada")

    def test_a_name_with_no_value_after_it_is_an_error(self):
        """
        Test that the task does not run, and the error names the argument.
        """
        result = self._run("--name")

        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn("No value given for argument: name", result.output)
        self.assertFalse(Path("greeting.txt").exists())

    def test_everything_after_two_dashes_is_a_positional_value(self):
        """
        Test that the -- reaches the parsing of the task's arguments.
        """
        result = self._run("--name", "Ada", "--", "--hello")

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(Path("greeting.txt").read_text().strip(), "--hello Ada")

    def test_a_bool_can_be_set_and_unset_as_a_flag(self):
        """
        Test that the task sees the same values as for loud=true and loud=false.
        """
        for word, expected in (("--loud", "true"), ("--no-loud", "false")):
            with self.subTest(word):
                result = self._run(word, task="shout")

                self.assertEqual(result.exit_code, 0, result.output)
                self.assertEqual(Path("loud.txt").read_text().strip(), expected)

    def test_unsetting_a_flag_with_a_value_is_an_error(self):
        """
        Test that the error says what is wrong, not that the name is unknown.
        """
        result = self._run("--no-loud=true", task="shout")

        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn("--no-loud does not take a value", result.output)
        self.assertFalse(Path("loud.txt").exists())
