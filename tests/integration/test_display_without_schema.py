"""
'--list', '--show' and '--tree' print a recipe; they do not vet it. The schema
is consulted only to explain a recipe they cannot print at all.
"""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from typer.testing import CliRunner

from tasktree.cli import app

COMMANDS = (("--list",), ("--show", "main"), ("--tree", "main"))
MAIN = "tasks:\n  main:\n    desc: the main task\n    cmd: echo hi\n"


class DisplayTestCase(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)

    def invoke(self, document: str, *arguments: str):
        (self.root / "tasktree.yaml").write_text(document, encoding="utf-8")
        return CliRunner().invoke(
            app, list(arguments), env={"NO_COLOR": "1", "COLUMNS": "500"}
        )

    def assert_prints(self, document: str, *commands: tuple[str, ...]):
        for command in commands or COMMANDS:
            with self.subTest(command=command[0]):
                result = self.invoke(document, *command)
                self.assertEqual(result.exit_code, 0, result.output)

    def assert_explains(self, document: str, expected: str, *command: str):
        result = self.invoke(document, *command)
        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIsInstance(result.exception, SystemExit)
        self.assertIn(expected, " ".join(result.output.split()))


class TestInvalidRecipesStillPrint(DisplayTestCase):
    def test_unknown_field_in_a_used_runner(self):
        document = "runners:\n  r: { wibble: 1 }\n" + MAIN + "    runner: r\n"
        self.assert_prints(document)
        self.assertNotEqual(self.invoke(document, "main").exit_code, 0)

    def test_unknown_field_in_an_unrelated_inline_runner(self):
        document = MAIN + "  other:\n    runner: { wibble: 1 }\n    cmd: x\n"
        self.assert_prints(document, ("--list",))

    def test_description_that_is_not_a_string(self):
        self.assert_prints("tasks:\n  main:\n    desc: [1]\n    cmd: x\n")

    def test_eval_variables_are_still_filled_in(self):
        document = (
            "variables:\n  v: { eval: 'echo filled' }\n"
            "tasks:\n  main:\n    desc: '{{ var.v }}'\n    wibble: 1\n"
            "    cmd: x\n"
        )
        self.assertIn("filled", self.invoke(document, "--list").output)

    def test_variables_that_are_not_a_mapping(self):
        self.assert_prints("variables: [1]\n" + MAIN)


class TestUnprintableRecipesAreExplained(DisplayTestCase):
    def test_runner_that_cannot_be_built(self):
        document = "runners:\n  r: 42\n" + MAIN + "    runner: r\n"
        for command in COMMANDS:
            with self.subTest(command=command[0]):
                self.assert_explains(document, "runners.r", *command)

    def test_dependencies_that_cannot_be_followed(self):
        self.assert_explains(MAIN + "    deps: 42\n", "deps", "--tree", "main")

    def test_a_date_without_quotes_passed_to_a_dependency(self):
        document = (
            MAIN + "    deps: [{ report: [2026-01-01] }]\n"
            "  report:\n    args: [since]\n    cmd: echo\n"
        )
        self.assert_explains(document, "Put the date in quotes", "--tree", "main")


if __name__ == "__main__":
    unittest.main()
