"""Integration tests for the help of one task, as in ``tt build --help``."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from click import unstyle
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
        for names in ("--region", "-e, --env", "--dry-run", "-v, --verbose / --no-verbose"):
            self.assertIn(f"  {names} ", result.output)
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

    def test_variables_are_evaluated_once_when_it_is_a_value(self):
        """
        Test that deciding what --help means does not evaluate any.
        """
        Path("tasktree.yaml").write_text(
            "variables:\n"
            "  place: { eval: echo x >> evaluated.txt && echo here }\n"
            "tasks:\n  build:\n"
            '    desc: "In {{ var.place }}"\n'
            "    args:\n"
            "      - name\n"
            '      - where: { default: "{{ var.place }}" }\n'
            "    cmd: echo {{ arg.name }} {{ arg.where }} > out.txt\n"
        )
        result = self._run("build", "--name", "--help")

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(Path("out.txt").read_text().strip(), "--help here")
        self.assertEqual(Path("evaluated.txt").read_text().split(), ["x"])

    def test_mistakes_in_how_arguments_are_declared_are_an_error(self):
        """
        Test ones that are found before any variable is filled in.
        """
        for arg in ("--foo", "5: { default: x }", "a: { min: 2, max: 1 }"):
            with self.subTest(arg):
                Path("tasktree.yaml").write_text(
                    f"tasks:\n  build:\n    args:\n      - {arg}\n"
                    "    cmd: echo built > out.txt\n"
                )
                result = self._run("build", "--help")

                self.assertEqual(result.exit_code, 1, result.output)
                self.assertIn("Error parsing recipe", result.output)
                self.assertFalse(Path("out.txt").exists())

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
        Test one that can only be found once its variable is filled in.
        """
        Path("tasktree.yaml").write_text(
            "variables: { size: big }\n"
            "tasks:\n  build:\n    args:\n"
            '      - size: { choices: [s, m], default: "{{ var.size }}" }\n'
            "    cmd: echo\n"
        )
        result = self._run("build", "--help")

        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn("Error in the arguments of task 'build'", result.output)
        self.assertIn("argument 'size' (big)", result.output)

    def test_help_of_tt_is_unchanged(self):
        """
        Test that --help before a task's name is still about tt.
        """
        for words in (["--help"], ["--help", "deploy"]):
            with self.subTest(words):
                result = self._run(*words)

                self.assertEqual(result.exit_code, 0, result.output)
                # Styled on GitHub, in spite of NO_COLOR
                self.assertIn("--log-level", unstyle(result.output))


class TestArgumentDetailsInHelp(unittest.TestCase):
    """
    Test what the help says about each argument.
    """

    def setUp(self):
        """
        Work in an empty project.
        """
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(folder.name)

    def _help_for(self, *args: str) -> str:
        """
        The help of a task with these arguments, with runs of spaces as one.
        """
        return " ".join(self._help_as_printed(*args).split())

    def _help_as_printed(self, *args: str, width: int = 100) -> str:
        listed = "".join(f"      - {arg}\n" for arg in args)
        Path("tasktree.yaml").write_text(
            "variables:\n"
            "  place: here\n"
            "  broken: { read: missing.txt }\n"
            f"tasks:\n  build:\n    args:\n{listed}    cmd: echo\n"
        )
        result = CliRunner().invoke(
            app, ["build", "--help"], env={"NO_COLOR": "1", "COLUMNS": str(width)}
        )
        self.assertEqual(result.exit_code, 0, result.output)
        return result.output

    def test_details(self):
        """
        Test each kind of argument, and each thing that is said about one.
        """
        cases = {
            "region": "--region TEXT [required]",
            "region: { desc: Where to go }": "--region TEXT Where to go [required]",
            "$host: { desc: Server }": "--host TEXT Server [required]",
            "o|out: { type: path, default: dist }": "-o, --out PATH [default: dist]",
            'tag: { default: "" }': '--tag TEXT [default: ""]',
            "count: { type: int, default: 0 }": "--count INTEGER [default: 0]",
            "day: { type: datetime }": "--day DATETIME [required]",
            "n: { type: int, min: 1, max: 9 }": "-n, --n INTEGER [1 to 9] [required]",
            "n: { type: int, min: 0, default: 2 }": "INTEGER [at least 0] [default: 2]",
            "x: { type: float, max: 0.5, default: 0.1 }": "FLOAT [at most 0.5] [default: 0.1]",
            "env: { choices: [dev, prod], default: dev }": "--env [dev|prod] [default: dev]",
            "level: { choices: [1, 2] }": "--level [1|2] [required]",
            "dry-run: { type: bool, default: false }": "--dry-run / --no-dry-run [default: no]",
            "dry-run: { type: bool, default: true }": "--dry-run / --no-dry-run [default: yes]",
            "dry-run: { type: bool }": "--dry-run / --no-dry-run [required]",
        }
        for arg, expected in cases.items():
            with self.subTest(arg):
                self.assertIn(expected, self._help_for(arg))

    def test_descriptions_that_are_not_text_are_shown(self):
        """
        Test that they are, as in --list, though running the task is an error.
        """
        Path("tasktree.yaml").write_text(
            "tasks:\n  build:\n    desc: 2024\n    args:\n"
            "      - a: { desc: 5 }\n"
            "      - b: { desc: }\n"
            "    cmd: echo\n"
        )
        result = CliRunner().invoke(app, ["build", "--help"], env={"NO_COLOR": "1"})

        self.assertEqual(result.exit_code, 0, result.output)
        shown = " ".join(result.output.split())
        self.assertIn("[ARGUMENTS] 2024 Arguments:", shown)
        self.assertIn("--a TEXT 5 [required] -b, --b TEXT [required]", shown)

    def test_variables_are_filled_in(self):
        """
        Test that one that cannot be is shown as it is written.
        """
        shown = self._help_for(
            'a: { default: "{{ var.place }}", desc: "Used {{ var.place }}" }',
            'b: { default: "{{ var.broken }}", desc: "Used {{ var.broken }}" }',
        )

        self.assertIn("--a TEXT Used here [default: here]", shown)
        self.assertIn(
            "--b TEXT Used {{ var.broken }} [default: {{ var.broken }}]", shown
        )

    def test_text_like_markup_is_shown_as_it_is(self):
        """
        Test that Rich does not take it for a style.
        """
        shown = self._help_for('a: { default: "[red]", desc: "Like [bold]this[/bold]" }')

        self.assertIn("Like [bold]this[/bold] [default: [red]]", shown)

    def test_nothing_is_cut_short_in_a_narrow_terminal(self):
        """
        Test a list of choices that is longer than a line, and has no spaces.
        """
        choices = [f"option-number-{i}" for i in range(12)]
        shown = self._help_as_printed(
            f"pick: {{ choices: [{', '.join(choices)}], desc: Which one }}", width=60
        )

        lines = shown.partition("Arguments:\n")[2].splitlines()
        details_start = lines[-1].index("Show this message")
        names = "".join(line[:details_start].strip() for line in lines)
        details = " ".join(line[details_start:].strip() for line in lines)
        self.assertIn(f"[{'|'.join(choices)}]", names)
        self.assertIn("Which one [required]", " ".join(details.split()))
