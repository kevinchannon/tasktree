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

    def test_only_the_first_two_dashes_are_not_a_value(self):
        """
        Test that a second -- is passed on like anything else after the first.
        """
        result = self._run("--", "--", "Ada")

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(Path("greeting.txt").read_text().strip(), "-- Ada")

    def test_a_bool_can_be_set_and_unset_as_a_flag(self):
        """
        Test that the task sees the same values as for loud=true and loud=false.
        """
        for word, expected in (("--loud", "true"), ("--no-loud", "false")):
            with self.subTest(word):
                result = self._run(word, task="shout")

                self.assertEqual(result.exit_code, 0, result.output)
                self.assertEqual(Path("loud.txt").read_text().strip(), expected)

    def test_a_value_after_a_flag_says_what_to_type(self):
        """
        Test that the error explains itself, as true is read as positional.
        """
        for value in ("true", "false"):
            with self.subTest(value):
                result = self._run("--loud", value, task="shout")

                self.assertEqual(result.exit_code, 1, result.output)
                self.assertIn(f"Did you mean --loud={value}?", result.output)

    def test_other_positional_mistakes_do_not_suggest_a_flag(self):
        """
        Test that only true or false right after a flag gets the suggestion.
        """
        for words in (("--loud", "yes please"), ("loud=true", "true")):
            with self.subTest(words):
                result = self._run(*words, task="shout")

                self.assertEqual(result.exit_code, 1, result.output)
                self.assertNotIn("Did you mean", result.output)

    def test_unsetting_a_flag_with_a_value_is_an_error(self):
        """
        Test that the error says what is wrong, not that the name is unknown.
        """
        result = self._run("--no-loud=true", task="shout")

        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn("--no-loud does not take a value", result.output)
        self.assertFalse(Path("loud.txt").exists())


class TestDeclaringArgs(unittest.TestCase):
    """
    Test the names that arguments get from the ways of declaring them.
    """

    def setUp(self):
        """
        Work in an empty project.
        """
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(folder.name)

    def _run(self, recipe: str, *args: str) -> Result:
        Path("tasktree.yaml").write_text(recipe)
        return CliRunner().invoke(app, args, env={"NO_COLOR": "1"})

    def _assert_writes(self, expected: str, result: Result) -> None:
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(Path("out.txt").read_text().strip(), expected)

    def test_template_uses_underscores(self):
        """
        Test both ways of declaring the argument.
        """
        for declared in ("dry-run", "dry_run"):
            with self.subTest(declared):
                recipe = f"""
tasks:
  build:
    args: [{declared}]
    cmd: echo {{{{ arg.dry_run }}}} > out.txt
"""
                self._assert_writes("yes", self._run(recipe, "build", "--dry-run=yes"))

    def test_name_with_dashes_before_it_is_an_error(self):
        """
        Test that it stops the task that has it, and not another one.
        """
        recipe = """
tasks:
  build:
    args:
      - --foo: { default: x }
    cmd: echo built > out.txt
  other:
    cmd: echo other > out.txt
"""
        for args in (["build"], ["--list"], ["--show", "build"]):
            with self.subTest(args):
                result = self._run(recipe, *args)

                self.assertNotEqual(result.exit_code, 0)
                output = " ".join(result.output.split())
                self.assertIn("Declare it as 'foo'", output)
                self.assertIn("build", output)
                self.assertFalse(Path("out.txt").exists())

        self._assert_writes("other", self._run(recipe, "other"))

    def test_environment_variable_has_underscores(self):
        """
        Test that an exported argument gets a name that a shell can read.
        """
        variable = "%dry_run%" if os.name == "nt" else "$dry_run"
        recipe = f"""
tasks:
  build:
    args: [$dry-run]
    cmd: echo {variable} > out.txt
"""
        self._assert_writes("yes", self._run(recipe, "build", "--dry-run=yes"))

    def test_dependency_can_be_given_either_spelling(self):
        """
        Test passing the argument by name from another task.
        """
        for given in ("dry-run", "dry_run"):
            with self.subTest(given):
                recipe = f"""
tasks:
  build:
    args: [dry-run]
    cmd: echo {{{{ arg.dry_run }}}} > out.txt
  all:
    deps:
      - build: {{ {given}: {given}-value }}
    cmd: echo done
"""
                self._assert_writes(f"{given}-value", self._run(recipe, "all"))

    def test_dependency_cannot_be_given_both_spellings(self):
        """
        Test that one of two values is not quietly dropped.
        """
        result = self._run(
            """
tasks:
  build:
    args: [dry-run]
    cmd: echo {{ arg.dry_run }} > out.txt
  all:
    deps:
      - build: { dry-run: a, dry_run: b }
    cmd: echo done
""",
            "all",
        )

        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn("is given argument 'dry_run' more than once", result.output)

    def test_declaring_a_name_twice_is_an_error(self):
        """
        Test that only one of them could be given a value.
        """
        for args in ("a, a", "$a, a", "x|aa, y|aa", "a, { a: { type: int } }"):
            with self.subTest(args):
                result = self._run(
                    f"""
tasks:
  build:
    args: [{args}]
    cmd: echo hello
""",
                    "build",
                )

                self.assertEqual(result.exit_code, 1, result.output)
                output = " ".join(result.output.split())
                self.assertRegex(output, "argument 'aa?' is declared more than once")

    def test_declaring_both_spellings_is_an_error(self):
        """
        Test that two arguments of a task cannot end up with the same name.
        """
        for first, second in (("dry-run", "dry_run"), ("$dry-run", "dry_run")):
            with self.subTest(first):
                result = self._run(
                    f"""
tasks:
  build:
    args: [{first}, {second}]
    cmd: echo hello
""",
                    "build",
                    "a",
                    "b",
                )

                self.assertEqual(result.exit_code, 1, result.output)
                output = " ".join(result.output.split())
                self.assertIn("'dry-run' and 'dry_run' are the same argument", output)

    def test_underscores_after_dashes_suggest_hyphens(self):
        """
        Test that the error gives the name to type.
        """
        recipe = """
tasks:
  build:
    args: [dry_run]
    cmd: echo {{ arg.dry_run }} > out.txt
"""
        result = self._run(recipe, "build", "--dry_run=yes")

        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn("Unknown argument: --dry_run", result.output)
        self.assertIn("Did you mean --dry-run?", result.output)

    def test_underscore_before_the_name_is_kept_in_the_suggestion(self):
        """
        Test that the suggested name is one that works.
        """
        recipe = """
tasks:
  build:
    args: [_dry_run]
    cmd: echo {{ arg._dry_run }} > out.txt
"""
        for given in ("--_dry_run", "---dry-run"):
            with self.subTest(given):
                result = self._run(recipe, "build", f"{given}=yes")

                self.assertEqual(result.exit_code, 1, result.output)
                self.assertIn("Did you mean --_dry-run?", result.output)

        self._assert_writes("yes", self._run(recipe, "build", "--_dry-run=yes"))

    def test_list_shows_the_name_to_type(self):
        """
        Test that --list does not show the spelling that -- refuses.
        """
        recipe = """
tasks:
  build:
    args: [dry_run]
    cmd: echo hello
"""
        result = self._run(recipe, "--list")

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("dry-run:str", result.output)

    def test_an_argument_with_a_short_name_is_used_by_its_longer_name(self):
        """
        Test the command line, a template and a dependency.
        """
        recipe = """
tasks:
  build:
    args:
      - f|file: { default: x }
    cmd: echo {{ arg.file }} > out.txt
  all:
    deps:
      - build: { file: from-all }
    cmd: echo done
"""
        self._assert_writes("yes", self._run(recipe, "build", "--file=yes"))
        self._assert_writes("from-all", self._run(recipe, "all"))

    def test_short_names_reach_the_task(self):
        """
        Test that -f is the task's, although tt has an option of that name.
        """
        recipe = """
tasks:
  build:
    args:
      - f|file
      - v|verbose: { default: false }
    cmd: echo {{ arg.file }} {{ arg.verbose }} > out.txt
"""
        result = self._run(recipe, "build", "-v", "-f", "x.txt")

        self._assert_writes("x.txt true", result)

    def test_names_that_differ_only_in_case_are_different(self):
        """
        Test short names, and longer ones, next to each other in one task.
        """
        recipe = """
tasks:
  build:
    args: [f|file, F|force, n, N, x|File]
    cmd: >-
      echo {{ arg.file }} {{ arg.force }} {{ arg.n }} {{ arg.N }} {{ arg.File }}
      > out.txt
"""
        given = ["--file=1", "--force=2", "--n=3", "--N=4", "--File=5"]

        self._assert_writes("1 2 3 4 5", self._run(recipe, "build", *given))

    def test_names_that_clash_are_errors(self):
        """
        Test that each thing typed on the command line can mean one argument.
        """
        clashes = {
            "f|file, f|force": "'file' and 'force' both have the short name 'f'",
            "f, f|force": "'f' and 'force' both have the short name 'f'",
            "{ x: { type: bool } }, no-x": "'no-x' clashes with the --no-x that unsets 'x'",
        }
        for args, error in clashes.items():
            with self.subTest(args):
                result = self._run(
                    f"""
tasks:
  build:
    args: [{args}]
    cmd: echo hello
""",
                    "build",
                )

                self.assertEqual(result.exit_code, 1, result.output)
                self.assertIn(error, " ".join(result.output.split()))
