"""Tests for CLI argument parsing."""

import unittest
from unittest.mock import patch

import click
import typer

from tasktree.cli_commands import (
    _supports_unicode,
    get_action_failure_string,
    get_action_success_string,
)
from tasktree.parser import parse_task_args
from tasktree.logging import LogLevel
from helpers.logging import logger_stub


class TestParseTaskArgs(unittest.TestCase):
    """
    Tests for _parse_task_args() function.
    """

    def test_parse_task_args_positional(self):
        """
        Test parsing positional arguments.
        """

        arg_specs = ["environment", "region"]
        arg_values = ["production", "us-east-1"]

        result = parse_task_args(logger_stub, arg_specs, arg_values)

        self.assertEqual(result, {"environment": "production", "region": "us-east-1"})

    def test_parse_task_args_named(self):
        """
        Test parsing name=value arguments.
        """

        arg_specs = ["environment", "region"]
        arg_values = ["environment=production", "region=us-east-1"]

        result = parse_task_args(logger_stub, arg_specs, arg_values)

        self.assertEqual(result, {"environment": "production", "region": "us-east-1"})

    def test_parse_task_args_with_defaults(self):
        """
        Test default values applied.
        """

        arg_specs = ["environment", {"region": {"default": "us-west-1"}}]
        arg_values = ["production"]  # Only provide first arg

        result = parse_task_args(logger_stub, arg_specs, arg_values)

        self.assertEqual(result, {"environment": "production", "region": "us-west-1"})

    def test_parse_task_args_type_conversion(self):
        """
        Test values converted to correct types.
        """

        arg_specs = [
            {"port": {"type": "int"}},
            {"debug": {"type": "bool"}},
            {"timeout": {"type": "float"}},
        ]
        arg_values = ["8080", "true", "30.5"]

        result = parse_task_args(logger_stub, arg_specs, arg_values)

        self.assertEqual(result, {"port": 8080, "debug": True, "timeout": 30.5})
        self.assertIsInstance(result["port"], int)
        self.assertIsInstance(result["debug"], bool)
        self.assertIsInstance(result["timeout"], float)

    def test_parse_task_args_unknown_argument(self):
        """
        Test error for unknown argument name.
        """

        arg_specs = ["environment"]
        arg_values = ["unknown_arg=value"]

        with self.assertRaises(typer.Exit):
            parse_task_args(logger_stub, arg_specs, arg_values)

    def test_parse_task_args_too_many(self):
        """
        Test error for too many positional args.
        """

        arg_specs = ["environment"]
        arg_values = ["production", "extra_value"]

        with self.assertRaises(typer.Exit):
            parse_task_args(logger_stub, arg_specs, arg_values)

    def test_parse_task_args_missing_required(self):
        """
        Test error for missing required argument.
        """

        arg_specs = ["environment", "region"]
        arg_values = ["production"]  # Missing 'region'

        with self.assertRaises(typer.Exit):
            parse_task_args(logger_stub, arg_specs, arg_values)

    def test_parse_task_args_invalid_type(self):
        """
        Test error for invalid type conversion.
        """

        arg_specs = [{"port": {"type": "int"}}]
        arg_values = ["not_a_number"]

        with self.assertRaises(typer.Exit):
            parse_task_args(logger_stub, arg_specs, arg_values)

    def test_parse_task_args_empty(self):
        """
        Test returns empty dict when no args.
        """

        arg_specs = []
        arg_values = []

        result = parse_task_args(logger_stub, arg_specs, arg_values)

        self.assertEqual(result, {})

    def test_parse_task_args_mixed(self):
        """
        Test mixing positional and named arguments.
        """

        arg_specs = ["environment", "region", {"verbose": {"type": "bool"}}]
        arg_values = ["production", "region=us-east-1", "verbose=true"]

        result = parse_task_args(logger_stub, arg_specs, arg_values)

        self.assertEqual(
            result,
            {"environment": "production", "region": "us-east-1", "verbose": True},
        )

    def test_a_name_can_be_given_with_dashes(self):
        """
        Test that --name=value sets the argument, whatever the value contains.
        """
        for value in ("production", "", "a=b", "--verbose", "two words"):
            with self.subTest(value=value):
                result = parse_task_args(
                    logger_stub, ["environment"], [f"--environment={value}"]
                )

                self.assertEqual(result, {"environment": value})

    def test_a_value_can_follow_its_name(self):
        """
        Test that the word after --name is its value, whatever it looks like.
        """
        for value in ("production", "", "a=b", "--verbose", "--region", "--"):
            with self.subTest(value=value):
                result = parse_task_args(
                    logger_stub,
                    ["environment", {"region": {"default": "us-west-1"}}],
                    ["--environment", value],
                )

                self.assertEqual(
                    result, {"environment": value, "region": "us-west-1"}
                )

    def test_a_value_that_follows_its_name_is_not_positional(self):
        """
        Test that the words after it are still matched in declaration order.
        """
        result = parse_task_args(
            logger_stub,
            ["environment", "region"],
            ["--region", "us-east-1", "production"],
        )

        self.assertEqual(result, {"environment": "production", "region": "us-east-1"})

    def test_everything_after_two_dashes_is_a_positional_value(self):
        """
        Test that what looks like a name is a value once -- has been given.
        """
        for value in ("--verbose", "--environment=x", "environment=x", "--", "x"):
            with self.subTest(value=value):
                result = parse_task_args(
                    logger_stub,
                    ["environment", "region"],
                    ["--region", "us-east-1", "--", value],
                )

                self.assertEqual(
                    result, {"environment": value, "region": "us-east-1"}
                )

    def test_positional_values_carry_on_after_two_dashes(self):
        """
        Test that -- is not a value itself, and does not restart the order.
        """
        result = parse_task_args(
            logger_stub, ["environment", "region"], ["production", "--", "--west"]
        )

        self.assertEqual(result, {"environment": "production", "region": "--west"})

    def test_a_bool_can_be_set_and_unset_as_a_flag(self):
        """
        Test that the name is enough for a bool, whatever its default.
        """
        given = {
            "--verbose": True,
            "--no-verbose": False,
            "--verbose=true": True,
            "--verbose=false": False,
        }

        for default in (True, False):
            for word, expected in given.items():
                with self.subTest(word, default=default):
                    result = parse_task_args(
                        logger_stub, [{"verbose": {"default": default}}], [word]
                    )

                    self.assertEqual(result, {"verbose": expected})

    def test_a_flag_does_not_take_the_next_word(self):
        """
        Test that the word after a flag is still a positional value.
        """
        for word, expected in (("--verbose", True), ("--no-verbose", False)):
            with self.subTest(word):
                result = parse_task_args(
                    logger_stub,
                    ["environment", {"verbose": {"type": "bool"}}],
                    [word, "production"],
                )

                self.assertEqual(
                    result, {"environment": "production", "verbose": expected}
                )

    def test_misused_flags_are_errors(self):
        """
        Test that only a bool can be unset, only once, and without a value.
        """
        misused = {
            "not a bool": ["--no-environment"],
            "given a value": ["--no-verbose=true"],
            "set and unset": ["--verbose", "--no-verbose"],
        }
        arg_specs = [
            {"environment": {"default": "production"}},
            {"verbose": {"default": False}},
        ]

        for description, arg_values in misused.items():
            with self.subTest(description), self.assertRaises(typer.Exit):
                parse_task_args(logger_stub, arg_specs, arg_values)

    def test_hyphens_and_underscores_name_the_same_argument(self):
        """
        Test that the result has underscores, however the name was declared.
        """
        for declared in ("dry-run", "dry_run"):
            for words in (["--dry-run=x"], ["--dry-run", "x"], ["dry-run=x"], ["dry_run=x"]):
                with self.subTest(declared=declared, words=words):
                    result = parse_task_args(logger_stub, [declared], words)

                    self.assertEqual(result, {"dry_run": "x"})

    def test_a_flag_is_unset_by_its_hyphenated_name(self):
        """
        Test that --no- goes with the name as it is typed.
        """
        result = parse_task_args(
            logger_stub, [{"dry_run": {"default": True}}], ["--no-dry-run"]
        )

        self.assertEqual(result, {"dry_run": False})

    def test_underscores_are_not_accepted_after_dashes(self):
        """
        Test that there is one way to write a name after --.
        """
        for word in ("--dry_run", "--dry_run=true", "--no-dry_run"):
            with self.subTest(word), self.assertRaises(typer.Exit):
                parse_task_args(
                    logger_stub, [{"dry-run": {"default": False}}], [word]
                )

    def test_a_short_name_can_be_given(self):
        """
        Test that what follows -f is its value, whatever it looks like.
        """
        for words in (["-f", "x"], ["-f=x"], ["-f", "-5"], ["-f", "--force"], ["-f="]):
            with self.subTest(words):
                result = parse_task_args(
                    logger_stub, ["f|file", {"F|force": {"default": "no"}}], words
                )

                value = words[1] if len(words) > 1 else words[0].removeprefix("-f=")
                self.assertEqual(result, {"file": value, "force": "no"})

    def test_short_names_keep_their_case(self):
        """
        Test that -f and -F set different arguments.
        """
        result = parse_task_args(
            logger_stub, ["f|file", "F|force"], ["-F", "yes", "-f", "x"]
        )

        self.assertEqual(result, {"file": "x", "force": "yes"})

    def test_a_short_name_sets_a_bool(self):
        """
        Test that -v does not take the next word.
        """
        result = parse_task_args(
            logger_stub, [{"v|verbose": {"type": "bool"}}, "file"], ["-v", "file=x"]
        )

        self.assertEqual(result, {"verbose": True, "file": "x"})

    def test_a_name_of_one_letter_can_have_one_dash_or_two(self):
        """
        Test that the letter is both the name and the short name.
        """
        for words in (["-n", "3"], ["--n", "3"], ["n=3"]):
            with self.subTest(words):
                result = parse_task_args(logger_stub, ["n"], words)

                self.assertEqual(result, {"n": "3"})

    def test_numbers_and_a_dash_are_not_names(self):
        """
        Test that a dash only starts a name if a letter follows it.
        """
        for value in ("-5", "-.5", "-"):
            with self.subTest(value):
                result = parse_task_args(logger_stub, ["f|file"], [value])

                self.assertEqual(result, {"file": value})

    def test_what_a_short_name_cannot_do(self):
        """
        Test that near misses are errors, not positional values.
        """
        arg_specs = [
            {"f|file": {"default": "x"}},
            {"v|verbose": {"default": False}},
            {"_z": {"default": "x"}},
        ]
        for word in ("-x", "-vf", "-fvalue", "-file=x", "f=x", "--f=x", "-h", "-z=x"):
            with self.subTest(word), self.assertRaises(typer.Exit):
                parse_task_args(logger_stub, arg_specs, [word])

    def test_an_unknown_name_with_dashes_is_an_error(self):
        """
        Test that an unknown name is not taken as a value.
        """
        for arg_values in (["--region=us-east-1"], ["--region", "x"], ["--region"]):
            with self.subTest(arg_values), self.assertRaises(typer.Exit):
                parse_task_args(logger_stub, ["environment"], arg_values)

    def test_an_argument_cannot_be_set_twice(self):
        """
        Test that no combination of forms lets a later value replace an earlier.
        """
        # A default for region, so that leaving it out is not the error
        arg_specs = ["e|environment", {"region": {"default": "us-west-1"}}]
        given_twice = {
            "named then positional": ["environment=production", "staging"],
            "positional then named": ["production", "environment=staging"],
            "named twice": ["environment=production", "environment=staging"],
            "named in two forms": ["environment=production", "--environment=staging"],
            "short and long": ["-e=production", "--environment=staging"],
            "same value": ["environment=production", "environment=production"],
        }

        for description, arg_values in given_twice.items():
            with self.subTest(description), self.assertRaises(typer.Exit):
                parse_task_args(logger_stub, arg_specs, arg_values)


class TestLogLevelParsing(unittest.TestCase):
    """
    Tests for log level parsing logic.
    """

    def test_log_level_choice_accepts_valid_lowercase(self):
        """
        Test that Click.Choice accepts valid lowercase log levels.
        """
        choice = click.Choice(
            ["fatal", "error", "warn", "info", "debug", "trace"], case_sensitive=False
        )

        # All valid lowercase levels should be accepted
        for level in ["fatal", "error", "warn", "info", "debug", "trace"]:
            result = choice.convert(level, None, None)
            self.assertEqual(result, level)

    def test_log_level_choice_accepts_valid_uppercase(self):
        """
        Test that Click.Choice accepts valid uppercase log levels (case-insensitive).
        """
        choice = click.Choice(
            ["fatal", "error", "warn", "info", "debug", "trace"], case_sensitive=False
        )

        # All uppercase variants should be normalized to lowercase
        test_cases = [
            ("FATAL", "fatal"),
            ("ERROR", "error"),
            ("WARN", "warn"),
            ("INFO", "info"),
            ("DEBUG", "debug"),
            ("TRACE", "trace"),
        ]

        for input_val, expected in test_cases:
            result = choice.convert(input_val, None, None)
            self.assertEqual(result, expected)

    def test_log_level_choice_accepts_mixed_case(self):
        """
        Test that Click.Choice accepts mixed case log levels.
        """
        choice = click.Choice(
            ["fatal", "error", "warn", "info", "debug", "trace"], case_sensitive=False
        )

        # Mixed case variants should be normalized to lowercase
        test_cases = [
            ("Info", "info"),
            ("DeBuG", "debug"),
            ("WaRn", "warn"),
        ]

        for input_val, expected in test_cases:
            result = choice.convert(input_val, None, None)
            self.assertEqual(result, expected)

    def test_log_level_choice_rejects_invalid(self):
        """
        Test that Click.Choice raises BadParameter for invalid log levels.
        """
        choice = click.Choice(
            ["fatal", "error", "warn", "info", "debug", "trace"], case_sensitive=False
        )

        # Invalid values should raise click.BadParameter
        invalid_levels = ["verbose", "123", "warning", "critical", ""]

        for invalid in invalid_levels:
            with self.assertRaises(click.BadParameter) as cm:
                choice.convert(invalid, None, None)
            # Error message should indicate invalid choice
            self.assertIn("is not one of", str(cm.exception).lower())

    def test_log_level_mapping_to_enum(self):
        """
        Test that log level strings map to correct LogLevel enum values.
        """
        log_level_map = {
            "fatal": LogLevel.FATAL,
            "error": LogLevel.ERROR,
            "warn": LogLevel.WARN,
            "info": LogLevel.INFO,
            "debug": LogLevel.DEBUG,
            "trace": LogLevel.TRACE,
        }

        # Verify all mappings are correct
        self.assertEqual(log_level_map["fatal"], LogLevel.FATAL)
        self.assertEqual(log_level_map["error"], LogLevel.ERROR)
        self.assertEqual(log_level_map["warn"], LogLevel.WARN)
        self.assertEqual(log_level_map["info"], LogLevel.INFO)
        self.assertEqual(log_level_map["debug"], LogLevel.DEBUG)
        self.assertEqual(log_level_map["trace"], LogLevel.TRACE)


class TestUnicodeSupport(unittest.TestCase):
    """
    Tests for Unicode symbol detection functions.
    """

    @patch("tasktree.cli_commands.os.environ", {})
    @patch("tasktree.cli_commands.os.name", "posix")
    @patch("tasktree.cli_commands.sys.stdout")
    def test_supports_unicode_with_utf8_encoding(self, mock_stdout):
        """
        Test that UTF-8 encoding returns True.
        """
        mock_stdout.encoding = "utf-8"
        self.assertTrue(_supports_unicode())

    @patch("tasktree.cli_commands.os.environ", {})
    @patch("tasktree.cli_commands.os.name", "posix")
    @patch("tasktree.cli_commands.sys.stdout")
    def test_supports_unicode_with_utf8_uppercase(self, mock_stdout):
        """
        Test that UTF-8 (uppercase) encoding returns True.
        """
        mock_stdout.encoding = "UTF-8"
        self.assertTrue(_supports_unicode())

    @patch("tasktree.cli_commands.os.environ", {})
    @patch("tasktree.cli_commands.os.name", "nt")
    @patch("tasktree.cli_commands.sys.stdout")
    def test_supports_unicode_on_classic_windows_console(self, mock_stdout):
        """
        Test that classic Windows console (conhost) returns False.
        """
        mock_stdout.encoding = "utf-8"
        # No WT_SESSION in environ means classic console
        self.assertFalse(_supports_unicode())

    @patch("tasktree.cli_commands.os.environ", {"WT_SESSION": "some-value"})
    @patch("tasktree.cli_commands.os.name", "nt")
    @patch("tasktree.cli_commands.sys.stdout")
    def test_supports_unicode_on_windows_terminal(self, mock_stdout):
        """
        Test that Windows Terminal with UTF-8 returns True.
        """
        mock_stdout.encoding = "utf-8"
        # WT_SESSION present means Windows Terminal
        self.assertTrue(_supports_unicode())

    @patch("tasktree.cli_commands.os.environ", {})
    @patch("tasktree.cli_commands.os.name", "posix")
    @patch("tasktree.cli_commands.sys.stdout")
    def test_supports_unicode_with_encoding_that_fails_encode(self, mock_stdout):
        """
        Test that encoding that can't encode symbols returns False.
        """
        # ASCII encoding will fail to encode ✓✗
        mock_stdout.encoding = "ascii"
        self.assertFalse(_supports_unicode())

    @patch("tasktree.cli_commands.os.environ", {})
    @patch("tasktree.cli_commands.os.name", "posix")
    @patch("tasktree.cli_commands.sys.stdout")
    def test_supports_unicode_with_none_encoding(self, mock_stdout):
        """
        Test that None encoding returns False.
        """
        mock_stdout.encoding = None
        self.assertFalse(_supports_unicode())

    @patch("tasktree.cli_commands.os.environ", {})
    @patch("tasktree.cli_commands.os.name", "posix")
    @patch("tasktree.cli_commands.sys.stdout")
    def test_supports_unicode_with_latin1_encoding(self, mock_stdout):
        """
        Test that Latin-1 encoding returns False (can't encode symbols).
        """
        mock_stdout.encoding = "latin-1"
        self.assertFalse(_supports_unicode())

    @patch("tasktree.cli_commands._supports_unicode")
    def test_get_action_success_string_with_unicode(self, mock_supports):
        """
        Test success string returns Unicode symbol when supported.
        """
        mock_supports.return_value = True
        self.assertEqual(get_action_success_string(), "✓")

    @patch("tasktree.cli_commands._supports_unicode")
    def test_get_action_success_string_without_unicode(self, mock_supports):
        """
        Test success string returns ASCII when Unicode not supported.
        """
        mock_supports.return_value = False
        self.assertEqual(get_action_success_string(), "[ OK ]")

    @patch("tasktree.cli_commands._supports_unicode")
    def test_get_action_failure_string_with_unicode(self, mock_supports):
        """
        Test failure string returns Unicode symbol when supported.
        """
        mock_supports.return_value = True
        self.assertEqual(get_action_failure_string(), "✗")

    @patch("tasktree.cli_commands._supports_unicode")
    def test_get_action_failure_string_without_unicode(self, mock_supports):
        """
        Test failure string returns ASCII when Unicode not supported.
        """
        mock_supports.return_value = False
        self.assertEqual(get_action_failure_string(), "[ FAIL ]")


class TestTaskOutputParameter(unittest.TestCase):
    """
    Test task_output CLI parameter handling.
    """

    def test_task_output_accepts_all(self):
        """
        Test that task_output parameter accepts "all" value.
        """
        # This is a simple smoke test verifying Click accepts the value
        # The actual normalization is handled by Click's Choice type
        choice = click.Choice(["all"], case_sensitive=False)

        # Should accept lowercase
        result = choice.convert("all", None, None)
        self.assertEqual(result, "all")

        # Should accept uppercase (case-insensitive)
        result = choice.convert("ALL", None, None)
        self.assertEqual(result, "all")


if __name__ == "__main__":
    unittest.main()
