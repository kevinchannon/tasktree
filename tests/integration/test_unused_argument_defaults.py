"""
An argument default that cannot be rendered fails the run that takes it, and
no run that supplies the argument instead.
"""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from typer.testing import CliRunner

from tasktree.cli import app

UNSET = "{ default: '{{ env.TT_TEST_SURELY_UNSET }}' }"
TARGET = (
    "tasks:\n"
    "  target:\n"
    f"    args: [{{ a: {UNSET} }}]\n"
    "    cmd: echo got={{ arg.a }}> out.txt\n"
)


class UnusedDefaultTestCase(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)

    def invoke(self, document: str, *arguments: str):
        (self.root / "tasktree.yaml").write_text(document, encoding="utf-8")
        return CliRunner().invoke(app, list(arguments), env={"NO_COLOR": "1"})

    def assert_gets(self, expected: str, document: str, *arguments: str):
        result = self.invoke(document, *arguments)
        self.assertEqual(result.exit_code, 0, result.output)
        out = (self.root / "out.txt").read_text(encoding="utf-8").strip()
        self.assertEqual(out, f"got={expected}")

    def assert_names_the_variable(self, document: str, *arguments: str):
        result = self.invoke(document, *arguments)
        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIsInstance(result.exception, SystemExit, result.output)
        self.assertIn("TT_TEST_SURELY_UNSET", result.output)
        self.assertFalse((self.root / "out.txt").exists())


class TestSuppliedArguments(UnusedDefaultTestCase):
    def test_on_the_command_line(self):
        self.assert_gets("given", TARGET, "target", "given")

    def test_by_a_dependency_positionally(self):
        document = TARGET + "  main:\n    deps: [{ target: [given] }]\n    cmd: echo\n"
        self.assert_gets("given", document, "main")

    def test_by_a_dependency_by_name(self):
        document = TARGET + "  main:\n    deps: [{ target: { a: given } }]\n    cmd: echo\n"
        self.assert_gets("given", document, "main")

    def test_a_builtin_that_a_default_may_not_use(self):
        document = TARGET.replace("env.TT_TEST_SURELY_UNSET", "tt.working_dir")
        self.assert_gets("given", document, "target", "given")


class TestDefaultsThatAreTaken(UnusedDefaultTestCase):
    def test_from_the_command_line(self):
        self.assert_names_the_variable(TARGET, "target")

    def test_by_a_dependency_named_on_its_own(self):
        document = TARGET + "  main:\n    deps: [target]\n    cmd: echo\n"
        self.assert_names_the_variable(document, "main")

    def test_by_a_dependency_leaving_it_out(self):
        document = (
            TARGET.replace("args: [", "args: [b, ")
            + "  main:\n    deps: [{ target: [x] }]\n    cmd: echo\n"
        )
        self.assert_names_the_variable(document, "main")

    def test_by_a_dependency_naming_another_argument(self):
        document = (
            TARGET.replace("args: [", "args: [b, ")
            + "  main:\n    deps: [{ target: { b: x } }]\n    cmd: echo\n"
        )
        self.assert_names_the_variable(document, "main")


if __name__ == "__main__":
    unittest.main()
