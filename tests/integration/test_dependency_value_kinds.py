"""Integration tests for the kinds of value that a dependency can be passed."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from typer.testing import CliRunner

from tasktree.cli import app

RECIPE = """
tasks:
  first:
    cmd: echo first > first.txt
  build:
    args: [{ v: { type: %s } }]
    cmd: echo {{ arg.v }} > out.txt
  top:
    deps: [first, { build: %s }]
    cmd: echo top
"""


class DependencyValueTestCase(unittest.TestCase):
    def setUp(self):
        tmpdir = TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        self.root = Path(tmpdir.name)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)

    def run_top(self, arg_type: str, given: str):
        (self.root / "tasktree.yaml").write_text(RECIPE % (arg_type, given))
        return CliRunner().invoke(app, ["--force", "top"], env={"NO_COLOR": "1"})

    def assert_refused(self, arg_type: str, given: str, reason: str):
        result = self.run_top(arg_type, given)
        output = " ".join(result.output.split())
        self.assertEqual(result.exit_code, 1, output)
        self.assertIsInstance(result.exception, SystemExit, output)
        self.assertIn(reason, output)
        self.assertEqual(list(self.root.glob("*.txt")), [])


class TestKindsOfValue(DependencyValueTestCase):
    def test_a_date_without_quotes_is_refused(self):
        for date in ("2026-01-01", "2026-01-01T10:00:00"):
            for given in (f"[{date}]", f"{{ v: {date} }}"):
                with self.subTest(given=given):
                    self.assert_refused("datetime", given, "Put the date in quotes")

    def test_a_value_that_is_not_text_a_number_or_true_or_false_is_refused(self):
        for given in ("[null]", "[[1, 2]]", "[{ a: 1 }]", "{ v: null }"):
            with self.subTest(given=given):
                self.assert_refused("str", given, "not one of the accepted forms")

    def test_other_values_are_passed_on_as_written(self):
        for arg_type, value in (
            ("str", "text"),
            ("str", "5"),
            ("str", "true"),
            ("int", "5"),
            ("float", "1"),
            ("float", "1.5"),
            ("bool", "true"),
            ("path", "a/b"),
            ("datetime", '"2026-01-01"'),
        ):
            with self.subTest(arg_type=arg_type, value=value):
                result = self.run_top(arg_type, f"[{value}]")
                self.assertEqual(result.exit_code, 0, result.output)
                written = (self.root / "out.txt").read_text().strip()
                self.assertEqual(written, value.strip('"'))


class TestTypeOfValue(DependencyValueTestCase):
    def test_a_value_of_the_wrong_type_is_refused_with_and_without_quotes(self):
        for value in ("1.5", '"1.5"'):
            with self.subTest(value=value):
                self.assert_refused(
                    "int", f"[{value}]", "argument 'v' of dependency 'build': '1.5'"
                )


if __name__ == "__main__":
    unittest.main()
