"""Unit tests for finding the variables that other variables use."""

import unittest

from tasktree.parser import _expand_variable_dependencies


class TestExpandVariableDependencies(unittest.TestCase):
    def test_each_kind_of_definition_is_searched(self):
        for definition in (
            "{{ var.base }}-world",
            {"eval": "echo {{ var.base }}"},
            {"env": "NAME", "default": "{{ var.base }}"},
        ):
            with self.subTest(definition=definition):
                variables = {"base": "x", "unused": "x", "derived": definition}
                self.assertEqual(
                    _expand_variable_dependencies({"derived"}, variables),
                    {"base", "derived"},
                )

    def test_variables_are_followed_through_each_other(self):
        variables = {
            "a": "x",
            "b": {"eval": "echo {{ var.a }}"},
            "c": {"eval": "echo {{ var.b }}"},
            "d": "{{ var.c }} {{ var.b }}",
        }
        self.assertEqual(
            _expand_variable_dependencies({"d"}, variables), {"a", "b", "c", "d"}
        )

    def test_a_loop_ends(self):
        variables = {"a": {"eval": "{{ var.b }}"}, "b": "{{ var.a }}"}
        self.assertEqual(_expand_variable_dependencies({"a"}, variables), {"a", "b"})

    def test_definitions_with_nothing_to_search(self):
        for definition in (
            5,
            None,
            ["{{ var.base }}"],
            {"env": "NAME"},
            {"eval": None},
            {"read": None},
            {"read": "no-such-file"},
        ):
            with self.subTest(definition=definition):
                variables = {"base": "x", "derived": definition}
                self.assertEqual(
                    _expand_variable_dependencies({"derived"}, variables), {"derived"}
                )

    def test_a_variable_that_is_not_defined_is_kept(self):
        self.assertEqual(_expand_variable_dependencies({"ghost"}, {}), {"ghost"})


if __name__ == "__main__":
    unittest.main()
