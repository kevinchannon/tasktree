"""Unit tests for which values in a recipe suit an argument's declared type."""

import unittest

from tasktree.parser import parse_arg_spec

WRITTEN_AS_TEXT = {
    "path": "a/b",
    "datetime": "2026-01-01T10:00:00",
    "email": "someone@example.com",
    "hostname": "example.com",
    "ip": "10.0.0.1",
    "ipv4": "10.0.0.1",
    "ipv6": "::1",
}


class TestDefaults(unittest.TestCase):
    def test_types_that_yaml_does_not_know_are_written_as_text(self):
        for arg_type, default in WRITTEN_AS_TEXT.items():
            with self.subTest(arg_type=arg_type):
                spec = parse_arg_spec({"v": {"type": arg_type, "default": default}})
                self.assertEqual(spec.default, default)

    def test_text_that_does_not_suit_the_type_is_refused(self):
        for arg_type in WRITTEN_AS_TEXT.keys() - {"path"}:
            with self.subTest(arg_type=arg_type):
                with self.assertRaisesRegex(ValueError, "is not a valid"):
                    parse_arg_spec({"v": {"type": arg_type, "default": "not valid"}})

    def test_a_number_is_refused_where_text_is_needed(self):
        for arg_type in ["str", *WRITTEN_AS_TEXT]:
            with self.subTest(arg_type=arg_type):
                with self.assertRaisesRegex(ValueError, "default has type 'int'"):
                    parse_arg_spec({"v": {"type": arg_type, "default": 5}})

    def test_a_template_is_not_checked_until_it_is_filled_in(self):
        spec = parse_arg_spec({"v": {"type": "email", "default": "{{ var.a }}"}})
        self.assertEqual(spec.default, "{{ var.a }}")

    def test_a_float_can_be_a_whole_number(self):
        spec = parse_arg_spec({"v": {"type": "float", "default": 1}})
        self.assertEqual(spec.default, "1")

    def test_other_mismatches_are_refused(self):
        for arg_type, default in [
            ("int", 1.5),
            ("int", "5"),
            ("int", True),
            ("float", "1.5"),
            ("float", True),
            ("bool", 1),
            ("bool", "true"),
        ]:
            with self.subTest(arg_type=arg_type, default=default):
                with self.assertRaisesRegex(ValueError, "incompatible with type"):
                    parse_arg_spec({"v": {"type": arg_type, "default": default}})


class TestChoices(unittest.TestCase):
    def test_types_that_yaml_does_not_know_are_written_as_text(self):
        for arg_type, choice in WRITTEN_AS_TEXT.items():
            with self.subTest(arg_type=arg_type):
                spec = parse_arg_spec({"v": {"type": arg_type, "choices": [choice]}})
                self.assertEqual(spec.choices, [choice])

    def test_text_that_does_not_suit_the_type_is_refused(self):
        for arg_type in WRITTEN_AS_TEXT.keys() - {"path"}:
            with self.subTest(arg_type=arg_type):
                with self.assertRaisesRegex(ValueError, "choice at index 0"):
                    parse_arg_spec({"v": {"type": arg_type, "choices": ["not valid"]}})

    def test_a_template_is_not_checked_until_it_is_filled_in(self):
        choices = ["{{ var.a }}", "b@example.com"]
        spec = parse_arg_spec(
            {"v": {"type": "email", "choices": choices, "default": "c@example.com"}}
        )
        self.assertEqual(spec.choices, choices)

    def test_float_choices_can_be_whole_numbers(self):
        spec = parse_arg_spec({"v": {"type": "float", "choices": [0.5, 1]}})
        self.assertTrue(spec.allows(1.0))

    def test_every_choice_must_suit_a_declared_type(self):
        for arg_type, choices in [("int", [1, 1.5]), ("email", ["a@b.com", 5])]:
            with self.subTest(arg_type=arg_type):
                with self.assertRaisesRegex(ValueError, "Choice at index 1 has type"):
                    parse_arg_spec({"v": {"type": arg_type, "choices": choices}})

    def test_numbers_of_both_kinds_need_a_declared_type(self):
        with self.assertRaisesRegex(ValueError, "must have the same type"):
            parse_arg_spec({"v": {"choices": [0.5, 1]}})

    def test_a_default_is_compared_as_the_declared_type(self):
        arg = {"type": "email", "choices": ["a@example.com"]}
        spec = parse_arg_spec({"v": {**arg, "default": "A@Example.com"}})
        self.assertEqual(spec.default, "A@Example.com")
        with self.assertRaisesRegex(ValueError, "not in the choices list"):
            parse_arg_spec({"v": {**arg, "default": "b@example.com"}})


class TestMinAndMax(unittest.TestCase):
    def test_those_of_a_float_can_be_whole_numbers(self):
        spec = parse_arg_spec(
            {"v": {"type": "float", "min": 1, "max": 3, "default": 2.5}}
        )
        self.assertEqual((spec.min_val, spec.max_val), (1, 3))

    def test_they_still_limit_the_default(self):
        with self.assertRaisesRegex(ValueError, "greater than max"):
            parse_arg_spec({"v": {"type": "float", "max": 3, "default": 3.5}})


if __name__ == "__main__":
    unittest.main()
