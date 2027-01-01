"""
Tests for turning jsonschema's validation errors into messages a recipe
author can act on.
"""

import datetime
import json
import unittest
from pathlib import Path

import jsonschema

from tasktree.recipe_schema import merged_tree_schema, schema_error_message

SCHEMA_PATH = Path(__file__).parents[2] / "schema" / "tasktree-schema.json"
RECIPE_PATH = Path("/projects/demo/tasktree.yaml")


def _message(tree: dict) -> str:
    schema = merged_tree_schema(json.loads(SCHEMA_PATH.read_text()))
    validator = jsonschema.Draft7Validator(schema)
    error = jsonschema.exceptions.best_match(validator.iter_errors(tree))
    assert error is not None, "expected the tree to be invalid"
    return schema_error_message(error, RECIPE_PATH)



class TestRemediationHints(unittest.TestCase):
    """
    Where a hand-written check used to teach the fix, the schema message
    alone would be a step backwards, so the formatter carries the hint.
    """

    def test_args_as_a_mapping_says_how_to_write_a_list(self):
        message = _message(
            {"tasks": {"build": {"cmd": "make", "args": {"x": {"type": "int"}}}}}
        )
        self.assertIn("tasks.build.args", message)
        self.assertIn("- x:", message)

    def test_a_date_without_quotes_says_to_add_them(self):
        """YAML turns it into a date, whose original text is lost."""
        date = datetime.date(2026, 1, 1)
        for field, value in (("default", date), ("choices", [date])):
            with self.subTest(field=field):
                arg = {"since": {"type": "datetime", field: value}}
                message = _message({"tasks": {"report": {"cmd": "make", "args": [arg]}}})
                self.assertIn(f"tasks.report.args[0].since.{field}", message)
                self.assertIn("Put the date in quotes", message)

    def test_a_date_without_quotes_passed_to_a_dependency_says_to_add_them(self):
        date = datetime.date(2026, 1, 1)
        for given, where in (([date], "[0]"), ({"since": date}, ".since")):
            with self.subTest(given=given):
                message = _message(
                    {"tasks": {"top": {"cmd": "make", "deps": [{"report": given}]}}}
                )
                self.assertIn(f"tasks.top.deps[0].report{where}", message)
                self.assertIn("Put the date in quotes", message)

    def test_an_argument_name_that_cannot_be_used_says_why(self):
        """The same reason as the parser gives, and not the schema's pattern."""
        reasons = {
            "--foo": "Declare it as 'foo'",
            "a b": "letters, digits, hyphens",
            "h|host": "-h is for help",
            "help": "--help is for help",
            "fi|file": "one letter before one longer name",
        }
        for name, reason in reasons.items():
            for arg in (name, {name: {"type": "str"}}):
                with self.subTest(arg):
                    message = _message({"tasks": {"t": {"cmd": "x", "args": ["ok", arg]}}})
                    self.assertIn("tasks.t.args[1]", message)
                    self.assertIn(reason, message)
                    self.assertNotIn("does not match", message)

    def test_settings_in_an_argument_name_says_how_to_write_them(self):
        message = _message({"tasks": {"t": {"cmd": "x", "args": ["port:int"]}}})
        self.assertIn("- port: { default: value }", message)

    def test_other_mistakes_in_an_argument_are_not_about_its_name(self):
        message = _message({"tasks": {"t": {"cmd": "x", "args": [{"x": {"type": "no"}}]}}})
        self.assertNotIn("Invalid argument", message)

    def test_hint_is_specific_to_the_field(self):
        """A wrong type elsewhere gets no args advice."""
        message = _message({"tasks": {"build": {"cmd": "make", "inputs": 42}}})
        self.assertNotIn("- x:", message)


class TestErrorMessages(unittest.TestCase):
    """
    Every message names the file, points at the offending location in
    recipe terms, and says what is wrong without quoting schema internals.
    """

    def test_names_the_recipe_file(self):
        self.assertIn(str(RECIPE_PATH), _message({"tasks": {"build": {}}}))

    def test_missing_cmd_points_at_the_task(self):
        message = _message({"tasks": {"build": {"desc": "no command"}}})
        self.assertIn("tasks.build", message)
        self.assertIn("cmd", message)

    def test_unknown_field_points_at_the_field(self):
        message = _message({"tasks": {"build": {"cmd": "make", "outpts": ["a"]}}})
        self.assertIn("tasks.build", message)
        self.assertIn("outpts", message)

    def test_wrong_type_says_what_was_expected(self):
        message = _message({"tasks": {"build": {"cmd": ["make", "install"]}}})
        self.assertIn("tasks.build.cmd", message)
        self.assertIn("string", message)

    def test_indexes_into_lists(self):
        message = _message({"tasks": {"build": {"cmd": "make", "inputs": [{"a": 1}]}}})
        self.assertIn("tasks.build.inputs[0]", message)

    def test_names_a_dotted_task_without_ambiguity(self):
        message = _message({"tasks": {"build.release": {}}})
        self.assertIn("tasks['build.release']", message)

    def test_alternatives_list_the_forms_that_are_accepted(self):
        """
        The rejected value's own schema describes the *name* key, not the
        value, so the branch descriptions are what the author needs.
        """
        message = _message({"variables": {"where": ["a", "b"]}})
        self.assertIn("Simple string value", message)
        self.assertIn("Environment variable reference", message)
        self.assertNotIn("dots not allowed", message)

    def test_field_on_the_wrong_runner_kind_says_so(self):
        message = _message({"runners": {"r": {"dockerfile": "Dockerfile"}}})
        self.assertIn("runners.r", message)
        self.assertIn("dockerfile", message)
        self.assertIn("type", message)
        self.assertNotIn("should not be valid under", message)

    def test_alternatives_are_explained_not_dumped(self):
        """A oneOf failure must not spill the branch schemas at the user."""
        message = _message({"variables": {"where": ["a", "b"]}})
        self.assertIn("variables.where", message)
        self.assertNotIn("additionalProperties", message)
        self.assertNotIn("{'type'", message)

    def test_message_stays_short(self):
        message = _message({"variables": {"where": ["a", "b"]}})
        self.assertLess(len(message.splitlines()), 6)


class TestImageRunnerMessages(unittest.TestCase):
    """What an author is told when 'image' is combined with the wrong fields."""

    DOCKER = {"type": "containerised", "engine": "docker"}

    def _runner_message(self, **fields) -> str:
        return _message({"runners": {"r": {**self.DOCKER, **fields}}})

    def test_a_host_runner_is_told_about_its_type_not_the_image(self):
        message = _message({"runners": {"r": {"image": "a", "context": "."}}})
        self.assertIn("Set 'type'", message)
        self.assertNotIn("uses an 'image'", message)

    def test_neither_source_names_both_choices(self):
        message = self._runner_message()
        self.assertIn("'dockerfile'", message)
        self.assertIn("'image'", message)

    def test_both_sources_names_both_choices(self):
        message = self._runner_message(image="a", dockerfile="D")
        self.assertIn("Expected one of", message)

    def test_context_is_blamed_on_the_image_not_the_type(self):
        message = self._runner_message(image="a", context=".")
        self.assertIn("runners.r: 'context' is not valid", message)
        self.assertIn("'image'", message)
        self.assertNotIn("Set 'type'", message)

    def test_build_args_are_blamed_on_the_image_not_the_type(self):
        message = self._runner_message(image="a", args={"build": ["x"]})
        self.assertIn("runners.r.args: 'build' is not valid", message)
        self.assertIn("'image'", message)
        self.assertNotIn("Set 'type'", message)


class TestAdviceIsScopedToWhatItDescribes(unittest.TestCase):
    """
    The args-as-mapping advice is for a *task's* arguments. A runner's
    'args' is a mapping of build arguments, so the same advice there
    contradicts the error it follows (raised in the PR #212 review).
    """

    DOCKER = {"type": "containerised", "engine": "docker", "dockerfile": "Dockerfile"}

    def test_a_task_gets_the_list_advice(self):
        message = _message({"tasks": {"build": {"cmd": "x", "args": {"name": {}}}}})
        self.assertIn("Arguments are a list", message)

    def test_a_runner_does_not(self):
        message = _message(
            {
                "runners": {"box": {**self.DOCKER, "args": "not-a-mapping"}},
                "tasks": {"build": {"cmd": "x", "runner": "box"}},
            }
        )
        self.assertNotIn("Arguments are a list", message)

    def test_an_inline_runner_under_a_task_does_not_either(self):
        """Its args sit deeper than a task's own, which is why depth is pinned."""
        message = _message(
            {
                "tasks": {
                    "build": {
                        "cmd": "x",
                        "runner": {**self.DOCKER, "args": "not-a-mapping"},
                    }
                }
            }
        )
        self.assertNotIn("Arguments are a list", message)


class TestTheOffendingValueIsNotQuotedAtLength(unittest.TestCase):
    """
    Replacing jsonschema's wall of output is the point of this module, so it
    must not quote an entire task back either (PR #212 review).
    """

    def test_a_long_value_is_truncated(self):
        from tasktree.recipe_schema import _short

        self.assertEqual(len(_short("x" * 500)), 120)
        self.assertTrue(_short("x" * 500).endswith("…"))

    def test_a_short_value_is_left_whole(self):
        from tasktree.recipe_schema import _short

        self.assertEqual(_short("abc"), "'abc'")


if __name__ == "__main__":
    unittest.main()
