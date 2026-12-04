"""Unit tests for the CLI choice-validation callback."""

import unittest

import typer

from tasktree.cli import _choice_callback


class TestChoiceCallback(unittest.TestCase):
    def setUp(self):
        self.validate = _choice_callback(["info", "on-err"])

    def test_none_passes_through(self):
        self.assertIsNone(self.validate(None))

    def test_valid_value_returned(self):
        self.assertEqual(self.validate("info"), "info")

    def test_case_insensitive(self):
        self.assertEqual(self.validate("ON-ERR"), "ON-ERR")

    def test_invalid_value_raises_bad_parameter(self):
        with self.assertRaises(typer.BadParameter):
            self.validate("nope")


if __name__ == "__main__":
    unittest.main()
