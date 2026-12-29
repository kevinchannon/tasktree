"""
Unit tests for substitution module.
"""

import unittest

from tasktree.substitution import (
    PLACEHOLDER_PATTERN,
    dependency_output_path,
    substitute_arguments,
)
from tasktree.parser import Task


class TestPlaceholderPattern(unittest.TestCase):
    """
    Test the regex pattern for matching placeholders.
    """

    def test_pattern_matches_var_prefix(self):
        """
        Test pattern matches {{ var.name }} syntax.
        """
        match = PLACEHOLDER_PATTERN.search("{{ var.foo }}")
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1), "var")
        self.assertEqual(match.group(2), "foo")

    def test_pattern_matches_arg_prefix(self):
        """
        Test pattern matches {{ arg.name }} syntax.
        """
        match = PLACEHOLDER_PATTERN.search("{{ arg.bar }}")
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1), "arg")
        self.assertEqual(match.group(2), "bar")

    def test_pattern_matches_env_prefix(self):
        """
        Test pattern matches {{ env.name }} syntax.
        """
        match = PLACEHOLDER_PATTERN.search("{{ env.USER }}")
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1), "env")
        self.assertEqual(match.group(2), "USER")

    def test_pattern_matches_tt_prefix(self):
        """
        Test pattern matches {{ tt.name }} syntax.
        """
        match = PLACEHOLDER_PATTERN.search("{{ tt.project_root }}")
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1), "tt")
        self.assertEqual(match.group(2), "project_root")

    def test_pattern_allows_whitespace(self):
        """
        Test pattern tolerates extra whitespace.
        """
        test_cases = [
            ("no_whitespace", "{{var.the_name}}"),
            ("standard_spacing", "{{ var.the_name }}"),
        ]
        for name, text in test_cases:
            match = PLACEHOLDER_PATTERN.search(text)
            self.assertIsNotNone(match)
            self.assertEqual(match.group(1), "var")
            self.assertEqual(match.group(2), "the_name")

    def test_pattern_requires_valid_identifier(self):
        """
        Test pattern matches arbitrary non-whitespace characters including emojis.
        """
        # Valid names (any non-whitespace, including dots for namespaces, emojis, etc.)
        valid = ["foo", "foo_bar", "foo123", "_private", "foo.bar", "a.b.c", "123foo", "foo-bar", "🎄🥶👊"]
        for name in valid:
            match = PLACEHOLDER_PATTERN.search(f"{{{{ var.{name} }}}}")
            self.assertIsNotNone(match, f"Expected '{name}' to match")

        # Invalid names (containing whitespace)
        invalid = ["foo bar", "foo\tbar", "foo\nbar"]
        for name in invalid:
            match = PLACEHOLDER_PATTERN.search(f"{{{{ var.{name} }}}}")
            self.assertIsNone(match, f"Expected '{name}' to NOT match")

    def test_pattern_with_excessive_whitespace(self):
        """
        Test pattern handles excessive whitespace around variable references.
        """
        # Multiple spaces before and after should still match
        test_cases = [
            ("{{  var.name  }}", "var", "name"),
            ("{{   var.name   }}", "var", "name"),
            ("{{ var.name  }}", "var", "name"),
            ("{{  var.name }}", "var", "name"),
            ("{{    var.name    }}", "var", "name"),
        ]
        for text, expected_prefix, expected_name in test_cases:
            match = PLACEHOLDER_PATTERN.search(text)
            self.assertIsNotNone(match, f"Expected pattern to match: {text}")
            self.assertEqual(match.group(1), expected_prefix)
            self.assertEqual(match.group(2), expected_name)


class TestSubstituteArguments(unittest.TestCase):
    """
    Test substitute_arguments function.
    """

    def test_substitute_single_argument(self):
        """
        Test basic {{ arg.x }} substitution.
        """
        result = substitute_arguments("Hello {{ arg.name }}!", {"name": "World"})
        self.assertEqual(result, "Hello World!")

    def test_substitute_multiple_arguments(self):
        """
        Test multiple different arguments in same string.
        """
        text = "deploy {{ arg.app }} to {{ arg.region }}"
        args = {"app": "myapp", "region": "us-west-1"}
        result = substitute_arguments(text, args)
        self.assertEqual(result, "deploy myapp to us-west-1")

    def test_substitute_converts_types_to_strings(self):
        """
        Test int/bool/float values are converted to strings.
        """
        text = "port={{ arg.port }} debug={{ arg.debug }} timeout={{ arg.timeout }}"
        args = {"port": 8080, "debug": True, "timeout": 30.5}
        result = substitute_arguments(text, args)
        self.assertEqual(result, "port=8080 debug=true timeout=30.5")

    def test_substitute_ignores_var_prefix(self):
        """
        Test {{ var.name }} is not substituted.
        """
        text = "{{ arg.foo }} {{ var.bar }}"
        args = {"foo": "FOO", "bar": "BAR"}
        result = substitute_arguments(text, args)
        self.assertEqual(result, "FOO {{ var.bar }}")

    def test_substitute_undefined_argument_raises(self):
        """
        Test error for undefined argument reference.
        """
        with self.assertRaises(ValueError) as cm:
            substitute_arguments("{{ arg.missing }}", {})
        self.assertIn("missing", str(cm.exception))
        self.assertIn("not defined", str(cm.exception))

    def test_substitute_none_value(self):
        """
        Test None value is converted to string.
        """
        result = substitute_arguments("value={{ arg.x }}", {"x": None})
        self.assertEqual(result, "value=None")


class TestDependencyOutputPath(unittest.TestCase):
    """Tests for finding the output that a dependency reference names."""

    def _path(self, dep_task: str, output: str, outputs: list, deps=("build",)) -> str:
        build = Task(name="build", cmd="build.sh", outputs=outputs)
        return dependency_output_path(
            dep_task, output, "deploy", list(deps), {"build": build}
        )

    def test_the_path_of_a_named_output(self):
        outputs = [{"bundle": "dist/app.js"}, {"sourcemap": "dist/app.js.map"}]
        self.assertEqual(self._path("build", "sourcemap", outputs), "dist/app.js.map")

    def test_an_unknown_task_is_reported(self):
        with self.assertRaisesRegex(ValueError, "'deploy'.*unknown task 'unknown'"):
            self._path("unknown", "bundle", [])

    def test_a_task_that_is_not_a_dependency_is_reported(self):
        with self.assertRaisesRegex(
            ValueError, "'deploy'.*'build' but does not list it as a dependency"
        ):
            self._path("build", "bundle", [{"bundle": "dist/app.js"}], deps=["other"])

    def test_a_missing_output_is_reported_with_those_there_are(self):
        with self.assertRaisesRegex(
            ValueError, "(?s)no output named 'missing'.*Available named outputs.*bundle"
        ):
            self._path("build", "missing", [{"bundle": "dist/app.js"}])

    def test_outputs_without_names_are_reported_as_such(self):
        with self.assertRaisesRegex(ValueError, "none - all outputs are anonymous"):
            self._path("build", "bundle", ["dist/app.js"])


if __name__ == "__main__":
    unittest.main()
