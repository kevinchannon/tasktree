"""Integration tests for running an ad hoc script, as in ``tt -a do-thing``."""

import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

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

    def test_can_be_saved_by_a_windows_editor(self):
        """
        Test its line endings, and the mark that it can put before the text.
        """
        text = SCRIPT.replace("\n", "\r\n").encode()
        for content in (text, b"\xef\xbb\xbf" + text):
            with self.subTest(content[:3]):
                Path("out.txt").unlink(missing_ok=True)
                self.script.write_bytes(content)
                result = self._tt("-a", str(self.script))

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

    def test_exits_as_the_command_does(self):
        """
        Test that nothing is said about it.
        """
        for code in (0, 1, 3):
            with self.subTest(code):
                result = self._run(f"cmd: exit {code}")

                self.assertEqual((result.exit_code, result.output), (code, ""))

    def test_commands_are_not_printed_on_windows(self):
        """
        Test how cmd.exe is called there, whatever this runs on.
        """
        with (
            patch("tasktree.parser.platform.system", return_value="Windows"),
            patch("subprocess.run", return_value=Mock(stdout="", stderr="")) as run,
        ):
            self._run("cmd: echo")

        self.assertEqual(run.call_args.args[0][:3], ["cmd.exe", "/q", "/c"])

    def test_shows_its_help(self):
        """
        Test that it reads as the help of a command of its own, and runs nothing.
        """
        for args in (["--help"], ["-h"], ["Ann", "--help"], ["--nonsense", "-h"]):
            with self.subTest(args):
                result = self._run(SCRIPT, *args)

                self.assertEqual(result.exit_code, 0, result.output)
                lines = unstyle(result.output).splitlines()
                self.assertEqual(lines[0], "Usage: greet [ARGUMENTS]")
                self.assertIn("Greet someone", lines)
                self.assertIn("-n, --name TEXT", result.output)
                self.assertIn("--loud / --no-loud", result.output)
                self.assertEqual(list(self.here.iterdir()), [])

    def test_help_can_be_a_value(self):
        """
        Test the two ways to pass it to the command.
        """
        for args in (["--name", "--help"], ["--", "--help"]):
            with self.subTest(args):
                Path("out.txt").unlink(missing_ok=True)
                result = self._run(SCRIPT, *args)

                self.assertEqual(result.exit_code, 0, result.output)
                self.assertEqual(self._lines(), ["--help false"])

    def test_help_fills_in_the_description(self):
        """
        Test a built-in variable, and a script that has no arguments.
        """
        result = self._run("desc: Run {{ tt.task_name }}\ncmd: echo", "--help")

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertTrue(unstyle(result.output).startswith("Usage: greet\n"))

    def test_help_reports_a_mistake_in_the_arguments(self):
        """
        Test one that only building the arguments finds.
        """
        result = self._run(
            "args: [{ a: { type: int, min: 5, max: 1 } }]\ncmd: echo", "--help"
        )

        self._assert_refused(result, "must be less than")

    def test_is_not_called_a_task(self):
        """
        Test mistakes that are found after the script is read.
        """
        for text, args, reason in (
            ("cmd: echo {{ arg.b }}", [], "in script 'greet'"),
            ("args: [a, a]\ncmd: echo", [], "Script 'greet': argument 'a'"),
            ("cmd: echo", ["x"], "No arguments are accepted"),
            ("args: [a]\ncmd: echo", [], "Missing required argument"),
        ):
            with self.subTest(text):
                result = self._run(text, *args)

                self._assert_refused(result, reason)
                self.assertNotIn("task", result.output.lower())

    def test_ctrl_c_is_silent(self):
        """
        Test that it exits as a shell would.
        """
        with patch("subprocess.run", side_effect=KeyboardInterrupt):
            result = self._run("cmd: echo")

        self.assertEqual((result.exit_code, result.output), (130, ""))

    def test_interpreter_is_a_command_or_a_definition(self):
        """
        Test each, with a command that only Python understands.
        """
        command = f'"{Path(sys.executable).as_posix()}"'
        for interpreter in (
            f"'{command}'",
            f"{{ cmd: '{command}' }}",
            f"{{ cmd: '{command}', ext: .py, preamble: 'import os' }}",
        ):
            with self.subTest(interpreter):
                Path("out.txt").unlink(missing_ok=True)
                result = self._run(
                    "args: [{ name: { default: world } }]\n"
                    f"interpreter: {interpreter}\n"
                    "cmd: |\n"
                    "  with open('out.txt', 'w') as out:\n"
                    "      print('hello', '{{ arg.name }}', file=out)\n"
                )

                self.assertEqual(result.exit_code, 0, result.output)
                self.assertEqual(self._lines(), ["hello world"])

    def test_preamble_is_run_first(self):
        """
        Test that the command can use what it sets up.
        """
        result = self._run(
            f"interpreter:\n  cmd: '\"{Path(sys.executable).as_posix()}\"'\n"
            "  preamble: code = 7\n"
            "cmd: raise SystemExit(code)\n"
        )

        self.assertEqual((result.exit_code, result.output), (7, ""))

    def test_reports_an_interpreter_that_is_missing(self):
        """
        Test that it is named, and not mistaken for a command that failed.
        """
        result = self._run("interpreter: no-such-program -x\ncmd: echo > out.txt")

        self._assert_refused(
            result, "Script 'greet' failed: Command not found: no-such-program"
        )

    def test_refuses_a_runner_that_is_not_valid(self):
        """
        Test that it is never said to be a name, as there is nothing to name.
        """
        docker = "type: containerised, engine: docker"
        for runner, reason in (
            ("builder", "'runner' must be a definition, such as"),
            (f"{{ {docker}, image: a, volumes: 5 }}", "runner.volumes: 5 is not"),
            (f"{{ {docker} }}", "runner: "),
            (f"{{ {docker}, image: a, interpreter: {{ use: b }} }}",
             "'runner.interpreter' must be a command"),
            (f"{{ {docker}, image: a, interpreter: {{ cmd: 5 }} }}",
             "runner.interpreter.cmd: 5 is not of type 'string'"),
            (f"{{ {docker}, dockerfile: missing }}", "Dockerfile not found"),
            ("{ type: nix, flake: ./missing }", "flake directory not found"),
        ):
            with self.subTest(runner):
                result = self._run(f"runner: {runner}\ncmd: echo > out.txt")

                self._assert_refused(result, reason)
                self.assertNotIn("__inline__", result.output)
                self.assertNotIn("'runners' section", result.output)

    def test_runner_on_the_host(self):
        """
        Test that its interpreter is used, unless the script has its own.
        """
        runner = "runner: { interpreter: no-such-program }"

        self._assert_refused(
            self._run(f"{runner}\ncmd: echo > out.txt"), "no-such-program"
        )
        result = self._run(
            f"{runner}\ninterpreter: '\"{Path(sys.executable).as_posix()}\"'\n"
            "cmd: raise SystemExit(4)"
        )
        self.assertEqual(result.exit_code, 4, result.output)

    def test_refuses_an_interpreter_that_is_not_valid(self):
        """
        Test that it is never said to be a name, as there is nothing to name.
        """
        for interpreter, reason in (
            ("5", "'interpreter' must be a command, such as 'python3'"),
            ("", "'interpreter' must be a command"),
            ("{ use: py }", "'interpreter' must be a command"),
            ("{ ext: .py }", "interpreter: 'cmd' is a required property"),
            ("{ cmd: 5 }", "interpreter.cmd: 5 is not of type 'string'"),
            ("{ cmd: sh, ext: py }", "interpreter.ext"),
            ("{ cmd: sh, nonsense: 1 }", "'nonsense' was unexpected"),
            ("'{{ var.a }}'", "A script has no variables"),
            ("'{{ arg.a }}'", "arg"),
            ("''", "non-empty"),
        ):
            with self.subTest(interpreter):
                self._assert_refused(
                    self._run(f"interpreter: {interpreter}\ncmd: echo > out.txt"),
                    reason,
                )

    def test_says_why_it_cannot_have_a_field(self):
        """
        Test those that a recipe or its tasks have, and that someone might try.
        """
        for field, reason in (
            ("deps: [build]", "Run what it needs in 'cmd'"),
            ("imports: []", "A script is one task"),
            ("inputs: [a]", "A script runs every time"),
            ("outputs: [a]", "A script runs every time"),
            ("runners: { a: {} }", "define it with 'runner'"),
            ("interpreters: { a: b }", "define it with 'interpreter'"),
            ("variables: { a: b }", "Set them in 'cmd'"),
            ("working_dir: a", "use 'cd' in 'cmd'"),
            ("task_output: none", "Redirect the output"),
            ("private: true", "only makes a difference to a task in a recipe"),
            ("pin_runner: true", "only makes a difference to a task in a recipe"),
            ("nonsense: 1", "It can have 'desc', 'args', 'runner', 'interpreter', 'cmd'"),
        ):
            with self.subTest(field):
                name = field.split(":")[0]
                self._assert_refused(
                    self._run(f"{SCRIPT}{field}\n"), f"cannot have '{name}'", reason
                )

    def test_says_why_a_template_cannot_use_something(self):
        """
        Test what templates in a recipe can use but those in a script cannot.
        """
        for name, reason in (
            ("var.a", "A script has no variables"),
            ("dep.a.outputs.b", "A script has no dependencies"),
            ("self.inputs.a", "A script has no inputs or outputs"),
        ):
            for text in (
                f"cmd: echo {{{{ {name} }}}} > out.txt",
                f'args: [{{ a: {{ default: "{{{{ {name} }}}}" }} }}]\n'
                "cmd: echo > out.txt",
            ):
                with self.subTest(text):
                    self._assert_refused(
                        self._run(text), f"cannot use '{name}'", reason
                    )

    def test_a_recipe_is_one_mistake(self):
        """
        Test that its other sections are not mentioned.
        """
        result = self._run("variables: { a: b }\ntasks: { build: { cmd: echo } }\n")

        self._assert_refused(result, "cannot have 'tasks'", "tt --tasks <recipe> <task>")
        self.assertNotIn("variables", result.output)

    def test_mistakes_are_described_as_they_are_in_the_script(self):
        """
        Test that nothing hints at the recipe that it is turned into, whether or
        not its name has a dot.
        """
        for name in ("greet", "greet.sh"):
            for text, reason in (
                ("args: 5", "args: 5 is not of type 'array'"),
                ("args: [{ a: { typ: int } }]", "args[0].a: Additional properties"),
                ("args: [{ a: { type: int, min: 5, max: 1 } }]", "must be less than"),
                ("args: [{ help: {} }]", "help"),
                ("desc: [1]", "desc: [1] is not of type 'string'"),
            ):
                with self.subTest(name=name, text=text):
                    self.script = self.script.with_name(name)
                    result = self._run(f"{text}\ncmd: echo > out.txt\n")

                    self._assert_refused(result, reason)
                    self.assertNotIn("recipe", result.output)
                    self.assertNotIn("tasks", result.output)

    def test_refuses_options_that_are_not_for_scripts(self):
        """
        Test that each is named, and that nothing else is done instead.
        """
        self.script.write_text(SCRIPT)
        for options in (
            ["--list"],
            ["--show", "x"],
            ["--tree", "x"],
            ["--tasks", "x"],
            ["--init"],
            ["--clean"],
            ["--pull-runners"],
            ["--check-runner-updates"],
            ["--force"],
            ["--only"],
            ["--runner", "x"],
            ["--interpreter", "x"],
            ["--task-output", "none"],
        ):
            for args in (["-a", *options], [*options, "-a"]):
                with self.subTest(args):
                    self._assert_refused(
                        self._tt(*args, str(self.script)),
                        f"--ad-hoc cannot be used with {options[0]}",
                    )

    def test_log_level_can_be_given(self):
        """
        Test the one other option that goes with a script.
        """
        self.script.write_text(SCRIPT)

        result = self._tt("--log-level", "debug", "-a", str(self.script))

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(self._lines(), ["world false"])

    def test_options_after_the_script_are_its_own(self):
        """
        Test arguments that have the same names as options of tt.
        """
        result = self._run(
            "args: [{ l|list: { type: bool, default: no } }, { f|force: {} }]\n"
            "cmd: echo {{ arg.list }} {{ arg.force }}>> out.txt\n",
            "-l",
            "--force",
            "x",
        )

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(self._lines(), ["true x"])
