"""Integration tests for running an ad hoc script, as in ``tt -a do-thing``."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from click import unstyle
from click.testing import Result
from typer.testing import CliRunner

from tasktree.cli import app

# No quotes in the commands, as echo prints them on Windows
SCRIPT = """#!/usr/bin/env -S tt -a
desc: Greet someone
args:
  - n|name: { default: world }
  - loud: { type: bool, default: false }
cmd: echo {{ arg.name }} {{ arg.loud }}>> out.txt
"""


class TestAdHoc(unittest.TestCase):
    """
    Test running a script that is in one folder from another.
    """

    def setUp(self):
        """
        Work in an empty folder, with no one's config files.
        """
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        self.root = Path(folder.name).resolve()
        self.here = self.root / "here"
        self.script = self.root / "scripts" / "greet"
        self.here.mkdir()
        self.script.parent.mkdir()
        os.chdir(self.here)
        for level in ("user", "machine"):
            config_path = patch(
                f"tasktree.config.get_{level}_config_path",
                return_value=self.root / level / "config.yml",
            )
            config_path.start()
            self.addCleanup(config_path.stop)

    def _run(self, text: str, *args: str) -> Result:
        self.script.write_text(text, encoding="utf-8")
        return self._tt("-a", str(self.script), *args)

    def _tt(self, *args: str) -> Result:
        return CliRunner().invoke(app, args, env={"NO_COLOR": "1"})

    def _assert_refused(self, result: Result, *reasons: str) -> None:
        """
        Check that it failed, said why, and ran nothing.
        """
        output = " ".join(unstyle(result.output).split())
        self.assertEqual(result.exit_code, 1, output)
        for reason in reasons:
            self.assertIn(reason, output)
        self.assertNotIn("Traceback", output)
        self.assertEqual(list(self.here.iterdir()), [])

    def _lines(self) -> list[str]:
        return [line.strip() for line in Path("out.txt").read_text().splitlines()]

    def test_runs_with_its_arguments(self):
        """
        Test every way to give one, in the same script.
        """
        for args, expected in (
            ([], "world false"),
            (["Ann"], "Ann false"),
            (["name=Ann"], "Ann false"),
            (["--name", "Ann", "--loud"], "Ann true"),
            (["-n", "Ann"], "Ann false"),
        ):
            with self.subTest(args):
                Path("out.txt").unlink(missing_ok=True)
                result = self._run(SCRIPT, *args)

                self.assertEqual(result.exit_code, 0, result.output)
                self.assertEqual(self._lines(), [expected])

    def test_long_option_does_the_same(self):
        """
        Test the long name of -a.
        """
        self.script.write_text(SCRIPT)

        self.assertEqual(self._tt("--ad-hoc", str(self.script)).exit_code, 0)
        self.assertEqual(self._lines(), ["world false"])

    def test_runs_every_time_and_leaves_nothing_behind(self):
        """
        Test that the command's own file is the only one, in either folder.
        """
        for _ in range(2):
            self.assertEqual(self._run(SCRIPT).exit_code, 0)

        self.assertEqual(self._lines(), ["world false"] * 2)
        self.assertEqual([p.name for p in self.here.iterdir()], ["out.txt"])
        self.assertEqual([p.name for p in self.script.parent.iterdir()], ["greet"])

    def test_does_not_force_what_it_runs(self):
        """
        Test that tt in the script's command could still skip a task.
        """
        # Lists the environment in both sh and cmd
        result = self._run("cmd: set > out.txt")

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("TT_CALL_CHAIN=", Path("out.txt").read_text())
        self.assertNotIn("TT_FORCE=", Path("out.txt").read_text())

    def test_knows_the_folders_and_its_name(self):
        """
        Test that it runs where it is called from, and can find its own files.
        """
        result = self._run(
            "cmd: |\n"
            "  echo {{ tt.recipe_dir }}> out.txt\n"
            "  echo {{ tt.working_dir }}>> out.txt\n"
            "  echo {{ tt.task_name }}>> out.txt\n"
        )

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(
            self._lines(), [str(self.script.parent), str(self.here), "greet"]
        )

    @unittest.skipIf(os.name == "nt", "Making links needs extra rights on Windows")
    def test_finds_its_own_files_when_run_through_a_link(self):
        """
        Test a link in another folder, such as one that is on the PATH.
        """
        self.script.write_text("cmd: echo {{ tt.recipe_dir }} > out.txt\n")
        link = self.root / "linked"
        link.symlink_to(self.script)

        self.assertEqual(self._tt("-a", str(link)).exit_code, 0)
        self.assertEqual(self._lines(), [str(self.script.parent)])

    def test_ignores_recipes_and_config_files(self):
        """
        Test a broken recipe, and config files whose interpreter does not exist.
        """
        config = "runners: { default: { interpreter: no-such-program } }\n"
        Path("tasktree.yaml").write_text("tasks: [")
        Path(".tasktree-config.yml").write_text(config)
        for level in ("user", "machine"):
            (self.root / level).mkdir()
            (self.root / level / "config.yml").write_text(config)

        result = self._run(SCRIPT)

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(self._lines(), ["world false"])

    def test_file_name_can_have_dots_and_spaces(self):
        """
        Test names that a task in a recipe might not have.
        """
        for name in ("greet.yaml", "say hello", "v1.2"):
            with self.subTest(name):
                Path("out.txt").unlink(missing_ok=True)
                self.script = self.script.with_name(name)
                result = self._run(SCRIPT)

                self.assertEqual(result.exit_code, 0, result.output)
                self.assertEqual(self._lines(), ["world false"])

    def test_refuses_any_other_field(self):
        """
        Test fields of a task or a recipe, and one that neither has.
        """
        for field in ("inputs: [a]", "tasks: {}", "nonsense: 1", "1: 2"):
            with self.subTest(field):
                name = field.split(":")[0]
                self._assert_refused(
                    self._run(f"{SCRIPT}{field}\n"), f"cannot have '{name}'"
                )

    def test_refuses_a_file_that_is_not_a_script(self):
        """
        Test what each is reported as.
        """
        for text, reason in (
            ("", "must have a 'cmd' field"),
            ("just some text", "must have a 'cmd' field"),
            ("desc: Nothing to run", "must have a 'cmd' field"),
            ("cmd: [", "Cannot read the script"),
            ("args: 5\ncmd: echo > out.txt", "args"),
            ("cmd: echo {{ var.nothing }} > out.txt", "nothing"),
        ):
            with self.subTest(text):
                self._assert_refused(self._run(text), reason)

    def test_refuses_a_path_that_is_not_a_file(self):
        """
        Test one that is missing, one that is a folder, and none at all.
        """
        self._assert_refused(self._tt("-a", "missing"), "Script not found: missing")
        self._assert_refused(
            self._tt("-a", str(self.script.parent)), "Cannot read the script"
        )
        self._assert_refused(self._tt("-a"), "needs the path of a script")

    def test_refuses_arguments_that_it_does_not_have(self):
        """
        Test that the command does not run.
        """
        self._assert_refused(self._run(SCRIPT, "--nonsense"), "nonsense")

    def test_fails_if_the_command_does(self):
        """
        Test a command that exits with an error.
        """
        self.assertNotEqual(self._run("cmd: exit 3").exit_code, 0)
