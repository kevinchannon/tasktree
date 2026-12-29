"""Integration tests for argument choices validation."""

import os
import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from typer.testing import CliRunner

from tasktree.cli import app
from fixture_utils import copy_fixture_files


def strip_ansi_codes(text: str) -> str:
    """
    Remove ANSI escape sequences from text.
    """
    ansi_escape = re.compile(r"\x1b\[[0-9;]*m")
    return ansi_escape.sub("", text)


class TestArgChoices(unittest.TestCase):
    """
    Test choices constraints on arguments in end-to-end workflows.
    """

    def setUp(self):
        """
        Set up test fixtures.
        """
        self.runner = CliRunner()
        self.env = {"NO_COLOR": "1"}

    def test_valid_choice_succeeds(self):
        """
        Test that a valid choice value succeeds.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            copy_fixture_files("arg_choices_deploy_env", project_root)

            original_cwd = os.getcwd()
            try:
                os.chdir(project_root)

                # Test valid choice
                result = self.runner.invoke(app, ["deploy", "dev"], env=self.env)
                self.assertEqual(
                    result.exit_code, 0, f"Failed with output: {result.stdout}"
                )

                log_content = (project_root / "deploy.log").read_text().strip()
                self.assertIn("environment=dev", log_content)

            finally:
                os.chdir(original_cwd)

    def test_invalid_choice_fails(self):
        """
        Test that an invalid choice value fails with clear error.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            copy_fixture_files("arg_choices_deploy_invalid", project_root)

            original_cwd = os.getcwd()
            try:
                os.chdir(project_root)

                # Test invalid choice
                result = self.runner.invoke(app, ["deploy", "testing"], env=self.env)
                self.assertNotEqual(result.exit_code, 0)
                output = strip_ansi_codes(result.stdout)
                self.assertIn("Invalid value for environment", output)
                self.assertIn("Valid choices", output)

            finally:
                os.chdir(original_cwd)

    def test_int_choices(self):
        """
        Test integer choices work correctly.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            copy_fixture_files("arg_choices_int", project_root)

            original_cwd = os.getcwd()
            try:
                os.chdir(project_root)

                # Test valid int choice
                result = self.runner.invoke(app, ["scale", "3"], env=self.env)
                self.assertEqual(result.exit_code, 0)

                log_content = (project_root / "scale.log").read_text().strip()
                self.assertIn("replicas=3", log_content)

                # Clean up
                (project_root / "scale.log").unlink()

                # Test invalid int choice
                result = self.runner.invoke(app, ["scale", "2"], env=self.env)
                self.assertNotEqual(result.exit_code, 0)
                output = strip_ansi_codes(result.stdout)
                self.assertIn("Invalid value for replicas", output)

            finally:
                os.chdir(original_cwd)

    def test_type_inferred_from_choices(self):
        """
        Test that type is correctly inferred from choices.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            copy_fixture_files("arg_choices_type_inferred", project_root)

            original_cwd = os.getcwd()
            try:
                os.chdir(project_root)

                # Test valid choice
                result = self.runner.invoke(
                    app, ["configure", "us-east-1"], env=self.env
                )
                self.assertEqual(result.exit_code, 0)

                log_content = (project_root / "config.log").read_text().strip()
                self.assertIn("region=us-east-1", log_content)

            finally:
                os.chdir(original_cwd)

    def test_default_value_in_choices(self):
        """
        Test that default value works with choices.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            copy_fixture_files("arg_choices_with_default", project_root)

            original_cwd = os.getcwd()
            try:
                os.chdir(project_root)

                # Test using default value
                result = self.runner.invoke(app, ["deploy"], env=self.env)
                self.assertEqual(result.exit_code, 0)

                log_content = (project_root / "deploy.log").read_text().strip()
                self.assertIn("environment=dev", log_content)

            finally:
                os.chdir(original_cwd)

    def test_named_argument_with_choices(self):
        """
        Test named argument invocation respects choices.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            copy_fixture_files("arg_choices_named_args", project_root)

            original_cwd = os.getcwd()
            try:
                os.chdir(project_root)

                # Test named argument with valid choice
                result = self.runner.invoke(
                    app, ["deploy", "myapp", "environment=staging"], env=self.env
                )
                self.assertEqual(result.exit_code, 0)

                log_content = (project_root / "deploy.log").read_text().strip()
                self.assertIn("myapp to staging", log_content)

            finally:
                os.chdir(original_cwd)

    def test_error_message_shows_valid_choices(self):
        """
        Test that error message includes list of valid choices.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            copy_fixture_files("arg_choices_show_valid_choices", project_root)

            original_cwd = os.getcwd()
            try:
                os.chdir(project_root)

                # Test that error message shows all valid choices
                result = self.runner.invoke(app, ["deploy", "invalid"], env=self.env)
                self.assertNotEqual(result.exit_code, 0)
                output = strip_ansi_codes(result.stdout)
                self.assertIn("'dev'", output)
                self.assertIn("'staging'", output)
                self.assertIn("'prod'", output)

            finally:
                os.chdir(original_cwd)

    def test_multiple_args_with_choices(self):
        """
        Test multiple arguments with choices validate independently.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            copy_fixture_files("arg_choices_multiple", project_root)

            original_cwd = os.getcwd()
            try:
                os.chdir(project_root)

                # Test both valid
                result = self.runner.invoke(
                    app, ["deploy", "prod", "us-east-1"], env=self.env
                )
                self.assertEqual(result.exit_code, 0)

                log_content = (project_root / "deploy.log").read_text().strip()
                self.assertIn("prod in us-east-1", log_content)

                # Clean up
                (project_root / "deploy.log").unlink()

                # Test first invalid
                result = self.runner.invoke(
                    app, ["deploy", "test", "us-east-1"], env=self.env
                )
                self.assertNotEqual(result.exit_code, 0)

                # Test second invalid
                result = self.runner.invoke(
                    app, ["deploy", "prod", "ap-south-1"], env=self.env
                )
                self.assertNotEqual(result.exit_code, 0)

            finally:
                os.chdir(original_cwd)

    def test_string_choices_with_special_characters(self):
        """
        Test string choices containing spaces and special characters.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            copy_fixture_files("arg_choices_special_chars", project_root)

            original_cwd = os.getcwd()
            try:
                os.chdir(project_root)

                # Test choice with space
                result = self.runner.invoke(
                    app, ["notify", "hello world"], env=self.env
                )
                self.assertEqual(result.exit_code, 0)

                log_content = (project_root / "notify.log").read_text().strip()
                self.assertIn("hello world", log_content)

            finally:
                os.chdir(original_cwd)


class TestTemplatesInChoices(unittest.TestCase):
    """
    A default is checked against the choices as they are once filled in,
    whether the task is run directly or as a dependency.
    """

    def run_tt(self, *args: str, default: str, choices: str):
        recipe = (
            "variables:\n  tag: RELEASE\n"
            "tasks:\n"
            "  build:\n"
            "    args:\n"
            f"      - name: {{ default: {default}, choices: {choices} }}\n"
            "    cmd: echo {{ arg.name }} > out.txt\n"
            "  top:\n"
            "    deps: [build]\n"
            "    cmd: echo top > top.txt\n"
        )
        with TemporaryDirectory() as tmpdir:
            original_cwd = os.getcwd()
            try:
                os.chdir(tmpdir)
                Path("tasktree.yaml").write_text(recipe)
                result = CliRunner().invoke(app, list(args), env={"NO_COLOR": "1"})
                out = Path("out.txt")
                built = out.read_text().strip() if out.exists() else None
            finally:
                os.chdir(original_cwd)
        return result, " ".join(strip_ansi_codes(result.output).split()), built

    def test_a_default_among_the_filled_in_choices_is_used(self):
        for task in ("build", "top"):
            for default, choices in (
                ("release", '["{{ var.tag | lower }}", debug]'),
                ('"{{ var.tag | lower }}"', "[release, debug]"),
                ('"release{# the usual one #}"', "[release, debug]"),
            ):
                with self.subTest(task=task, default=default):
                    result, output, built = self.run_tt(
                        task, default=default, choices=choices
                    )
                    self.assertEqual(result.exit_code, 0, output)
                    self.assertEqual(built, "release")

    def test_listing_shows_a_default_among_the_filled_in_choices(self):
        result, output, _ = self.run_tt(
            "--list",
            default='"{{ var.tag | lower }}"',
            choices="[release, debug]",
        )
        self.assertEqual(result.exit_code, 0, output)
        self.assertIn("name:str {release|debug} [=release]", output)

    def test_listing_shows_the_choices_filled_in(self):
        result, output, _ = self.run_tt(
            "--list", default="debug", choices='["{{ var.tag | lower }}", debug]'
        )
        self.assertEqual(result.exit_code, 0, output)
        self.assertIn("name:str {release|debug} [=debug]", output)

    def test_listing_shows_every_one_of_many_choices(self):
        names = ["release", *(f"region-{n}" for n in range(30))]
        result, output, _ = self.run_tt(
            "--list", default="release", choices=f"[{', '.join(names)}]"
        )
        self.assertEqual(result.exit_code, 0, output)
        self.assertIn(f"{{{'|'.join(names)}}}", output.replace(" ", ""))

    def test_listing_explains_a_default_outside_the_filled_in_choices(self):
        result, output, _ = self.run_tt(
            "--list", default="nope", choices='["{{ var.tag | lower }}", debug]'
        )
        self.assertEqual(result.exit_code, 1, output)
        self.assertIsInstance(result.exception, SystemExit)
        self.assertIn("Error in the arguments of task 'build'", output)
        self.assertIn("(nope) is not in the choices list", output)
        self.assertIn("Valid choices: ['release', 'debug']", output)

    def test_listing_tolerates_a_choice_that_cannot_be_filled_in(self):
        result, output, _ = self.run_tt(
            "--list", default="nope", choices='["{{ var.missing }}", debug]'
        )
        self.assertEqual(result.exit_code, 0, output)
        self.assertIn("name:str {{{ var.missing }}|debug} [=nope]", output)

    def test_a_default_outside_the_filled_in_choices_stops_the_run(self):
        for task in ("build", "top"):
            for default, choices, shown in (
                ("nope", '["{{ var.tag | lower }}", debug]', "(nope)"),
                ('"{{ var.tag }}"', "[release, debug]", "(RELEASE)"),
            ):
                with self.subTest(task=task, default=default):
                    result, output, built = self.run_tt(
                        task, default=default, choices=choices
                    )
                    self.assertEqual(result.exit_code, 1, output)
                    self.assertIn(f"{shown} is not in the choices list", output)
                    self.assertIn("Valid choices: ['release', 'debug']", output)
                    self.assertIsNone(built)


class TestShowingTheChoices(unittest.TestCase):
    """
    Someone who leaves an argument out, or gets it wrong, is told what to type.
    """

    def run_build(self, argument: str, *args: str, given: tuple = ()) -> str:
        recipe = f"tasks:\n  build:\n    args: [{argument}]\n    cmd: echo hi\n"
        with TemporaryDirectory() as tmpdir:
            original_cwd = os.getcwd()
            try:
                os.chdir(tmpdir)
                Path("tasktree.yaml").write_text(recipe)
                result = CliRunner().invoke(
                    app, [*args, "build", *given], env={"NO_COLOR": "1"}
                )
            finally:
                os.chdir(original_cwd)
        output = " ".join(strip_ansi_codes(result.output).split())
        self.assertEqual(result.exit_code, 1, output)
        return output

    def test_a_missing_argument_shows_its_choices(self):
        self.assertIn(
            "Missing required argument: mode Valid choices: 'release', 'debug'",
            self.run_build("mode: {choices: [release, debug]}"),
        )

    def test_the_choices_are_part_of_the_error(self):
        """They are shown even when only errors are logged."""
        for given in ((), ("nope",)):
            with self.subTest(given=given):
                output = self.run_build(
                    "mode: {choices: [release, debug]}",
                    "--log-level",
                    "error",
                    given=given,
                )
                self.assertIn("Valid choices: 'release', 'debug'", output)

    def test_choices_that_look_like_markup_are_shown_as_written(self):
        output = self.run_build('mode: {choices: ["[bold]", "[/red]"]}')
        self.assertIn("Valid choices: '[bold]', '[/red]'", output)

    def test_a_missing_argument_without_choices_mentions_none(self):
        output = self.run_build("mode")
        self.assertIn("Missing required argument: mode", output)
        self.assertNotIn("Valid choices", output)


class TestADependencyMissingAnArgument(unittest.TestCase):
    """
    The choices are shown however the dependency is written, both when running
    and in --tree.
    """

    def run_top(self, dependency: str, *args: str) -> str:
        recipe = (
            "tasks:\n"
            "  build:\n"
            "    args: [{target: {default: arm}}, {mode: {choices: ['[bold]', debug]}}]\n"
            "    cmd: echo hi\n"
            "  top:\n"
            f"    deps: [{dependency}]\n"
            "    cmd: echo hi\n"
        )
        with TemporaryDirectory() as tmpdir:
            original_cwd = os.getcwd()
            try:
                os.chdir(tmpdir)
                Path("tasktree.yaml").write_text(recipe)
                result = CliRunner().invoke(
                    app, [*args, "top"], env={"NO_COLOR": "1"}
                )
            finally:
                os.chdir(original_cwd)
        output = " ".join(strip_ansi_codes(result.output).split())
        self.assertEqual(result.exit_code, 1, output)
        return output

    def test_the_error_shows_the_choices_as_written(self):
        for dependency in ("build", "build: [x86]", "build: {target: x86}"):
            for args in ((), ("--tree",)):
                with self.subTest(dependency=dependency, args=args):
                    self.assertIn(
                        "Task 'build' requires argument 'mode' (no default provided) "
                        "Valid choices: '[bold]', 'debug'",
                        self.run_top(dependency, *args),
                    )


class TestChoicesOfADependency(unittest.TestCase):
    RECIPE = (
        "tasks:\n"
        "  first:\n"
        "    cmd: echo first > first.txt\n"
        "  build:\n"
        "    args: [{name: {choices: [release, debug]}}]\n"
        "    cmd: echo {{ arg.name }} > out.txt\n"
        "  top:\n"
        "    args: [mode]\n"
        '    deps: [first, {build: ["{{ arg.mode }}"]}]\n'
        "    cmd: echo top > top.txt\n"
    )

    def run_tt(self, *args: str):
        with TemporaryDirectory() as tmpdir:
            original_cwd = os.getcwd()
            try:
                os.chdir(tmpdir)
                Path("tasktree.yaml").write_text(self.RECIPE)
                result = CliRunner().invoke(app, list(args), env={"NO_COLOR": "1"})
                written = sorted(p.name for p in Path().glob("*.txt"))
            finally:
                os.chdir(original_cwd)
        return result, " ".join(strip_ansi_codes(result.output).split()), written

    def test_a_value_among_the_choices_runs(self):
        result, output, written = self.run_tt("top", "debug")
        self.assertEqual(result.exit_code, 0, output)
        self.assertEqual(written, ["first.txt", "out.txt", "top.txt"])

    def test_a_value_outside_the_choices_stops_everything(self):
        result, output, written = self.run_tt("top", "nope")
        self.assertEqual(result.exit_code, 1, output)
        self.assertIn(
            "Error in dependencies: Task 'top': invalid value for argument 'name' "
            "of dependency 'build': 'nope' Valid choices: 'release', 'debug'",
            output,
        )
        self.assertEqual(written, [])

    def test_the_tree_shows_a_value_that_is_not_filled_in(self):
        result, output, _ = self.run_tt("--tree", "top")
        self.assertEqual(result.exit_code, 0, output)
        self.assertIn("build(name={{ arg.mode }})", output)


if __name__ == "__main__":
    unittest.main()
