"""Unit tests for checking the values that a dependency is given."""

import unittest
from pathlib import Path

from tasktree.graph import resolve_dependency_invocation
from tasktree.parser import Recipe, Task


def args_given(dep_spec, arg: dict, parent_args: dict | None = None) -> dict | None:
    """The arguments that 'build', which takes one called 'v', is run with."""
    recipe = Recipe(
        tasks={
            "build": Task(name="build", cmd="true", args=[{"v": arg}]),
            "top": Task(name="top", cmd="true", args=["m"], deps=[dep_spec]),
        },
        project_root=Path("/test"),
        recipe_path=Path("/test/tasktree.yaml"),
    )
    return resolve_dependency_invocation(
        dep_spec, "top", parent_args or {}, set(), recipe
    ).args


class TestChoices(unittest.TestCase):
    MODES = {"choices": ["release", "debug"]}

    def test_a_value_among_the_choices_is_passed_on(self):
        for dep_spec in ({"build": ["debug"]}, {"build": {"v": "debug"}}):
            with self.subTest(dep_spec=dep_spec):
                self.assertEqual(args_given(dep_spec, self.MODES), {"v": "debug"})

    def test_a_value_outside_the_choices_is_refused(self):
        for dep_spec in (
            {"build": ["nope"]},
            {"build": {"v": "nope"}},
            {"build": ["{{ arg.m }}"]},
            {"build": {"v": "{{ arg.m }}"}},
        ):
            with self.subTest(dep_spec=dep_spec):
                with self.assertRaises(ValueError) as cm:
                    args_given(dep_spec, self.MODES, {"m": "nope"})
                self.assertEqual(
                    str(cm.exception),
                    "Task 'top': invalid value for argument 'v' of dependency "
                    "'build': 'nope'\nValid choices: 'release', 'debug'",
                )

    def test_a_default_that_looks_like_a_template_is_checked(self):
        """
        It is not compared when the specification is parsed, because what it
        stands for might not be known by then.
        """
        with self.assertRaises(ValueError) as cm:
            args_given("build", {"default": "{{ .Names }}", **self.MODES})
        self.assertIn("'{{ .Names }}'", str(cm.exception))

    def test_a_value_is_compared_as_the_type_of_the_argument(self):
        for value, arg, passed_on in (
            (1, {"choices": ["1", "2"]}, 1),
            ("1", {"choices": [1, 2]}, 1),
            (1, {"choices": [1.0, 2.5]}, 1),
        ):
            with self.subTest(value=value, arg=arg):
                self.assertEqual(
                    args_given({"build": [value]}, arg), {"v": passed_on}
                )

    def test_a_number_outside_the_choices_is_refused(self):
        for value in (7, "7"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError) as cm:
                    args_given({"build": [value]}, {"choices": [1, 2]})
                self.assertIn("Valid choices: 1, 2", str(cm.exception))


class TestChoicesOfOtherTypes(unittest.TestCase):
    def test_a_value_is_compared_as_the_type_and_passed_on_as_written(self):
        arg = {"type": "email", "choices": ["someone@example.com"]}
        self.assertEqual(
            args_given({"build": ["Someone@Example.com"]}, arg),
            {"v": "Someone@Example.com"},
        )


class TestMinAndMax(unittest.TestCase):
    PORTS = {"type": "int", "min": 1, "max": 10}

    def test_a_number_in_the_range_is_passed_on(self):
        for value in (1, 10, "10"):
            with self.subTest(value=value):
                self.assertEqual(
                    args_given({"build": [value]}, self.PORTS), {"v": int(value)}
                )

    def test_a_number_outside_the_range_is_refused_however_it_is_written(self):
        for dep_spec in (
            {"build": [50]},
            {"build": ["50"]},
            {"build": {"v": 50}},
            {"build": {"v": "50"}},
            {"build": ["{{ arg.m }}"]},
        ):
            with self.subTest(dep_spec=dep_spec):
                with self.assertRaises(ValueError) as cm:
                    args_given(dep_spec, self.PORTS, {"m": 50})
                self.assertEqual(
                    str(cm.exception),
                    "Task 'top': invalid value for argument 'v' of dependency "
                    "'build': 50 is not in the range 1<=x<=10.",
                )

    def test_one_limit_is_enough(self):
        for arg, value in (
            ({"type": "int", "min": 1}, 0),
            ({"type": "float", "max": 1.5}, 2),
        ):
            with self.subTest(arg=arg):
                with self.assertRaises(ValueError) as cm:
                    args_given({"build": [value]}, arg)
                self.assertIn("is not in the range", str(cm.exception))


class TestTypes(unittest.TestCase):
    def test_a_fraction_is_not_rounded_to_fit_a_whole_number(self):
        for value, arg in (
            (1.5, {"choices": [1, 2]}),
            (10.5, {"type": "int", "min": 1, "max": 10}),
        ):
            with self.subTest(value=value, arg=arg):
                with self.assertRaises(ValueError) as cm:
                    args_given({"build": [value]}, arg)
                self.assertIn(f"'{value}' is not a valid integer", str(cm.exception))

    def test_a_value_without_quotes_must_suit_the_type(self):
        for arg_type, value in (
            ("int", 1.5),
            ("int", True),
            ("float", True),
            ("bool", 5),
            ("email", 5),
            ("ip", 5),
            ("datetime", 5),
        ):
            with self.subTest(arg_type=arg_type, value=value):
                with self.assertRaisesRegex(ValueError, "argument 'v' of dependency"):
                    args_given({"build": [value]}, {"type": arg_type})

    def test_one_that_does_is_passed_on_unchanged(self):
        for arg_type, value in (
            ("int", 5),
            ("float", 1),
            ("bool", True),
            ("bool", 1),
            ("str", 5),
            ("str", False),
            ("path", 5),
        ):
            with self.subTest(arg_type=arg_type, value=value):
                given = args_given({"build": {"v": value}}, {"type": arg_type})["v"]
                self.assertEqual((given, type(given)), (value, type(value)))

    def test_text_that_is_not_of_the_type_names_the_argument(self):
        with self.assertRaises(ValueError) as cm:
            args_given({"build": ["abc"]}, {"type": "int"})
        self.assertEqual(
            str(cm.exception),
            "Task 'top': invalid value for argument 'v' of dependency 'build': "
            "'abc' is not a valid integer.",
        )


if __name__ == "__main__":
    unittest.main()
