"""Integration tests for the options that print tasktree's own reference material."""

import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from typer.testing import CliRunner

from tasktree import __version__
from tasktree.cli import app
from tasktree.user_guide import user_guide

REPO_ROOT = Path(__file__).parents[2]
AUTHORED_SCHEMA = REPO_ROOT / "schema" / "tasktree-schema.json"
SCRIPT_SCHEMA = REPO_ROOT / "schema" / "tasktree-script-schema.json"


class EmptyDirectoryTestCase(unittest.TestCase):
    """
    Runs each test in an empty directory, so outside any project.
    """

    def setUp(self):
        original_cwd = os.getcwd()
        tmpdir = TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        # Cleanups run in reverse, and Windows cannot delete the current directory
        self.addCleanup(os.chdir, original_cwd)
        os.chdir(tmpdir.name)


class TestSchemaOption(EmptyDirectoryTestCase):
    """
    --schema prints the recipe schema and nothing else, wherever it is run.
    """

    def test_prints_the_authored_schema_byte_for_byte(self):
        result = CliRunner().invoke(app, ["--schema"])

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(result.stdout_bytes, AUTHORED_SCHEMA.read_bytes())

    def test_output_is_valid_json(self):
        result = CliRunner().invoke(app, ["--schema"])

        self.assertIn("$schema", json.loads(result.stdout_bytes))

    def test_works_beside_a_recipe_that_cannot_be_read(self):
        """Someone fixing a broken recipe is who most needs the schema."""
        Path("tasktree.yaml").write_text("tasks: [unclosed", encoding="utf-8")

        result = CliRunner().invoke(app, ["--schema"])

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(result.stdout_bytes, AUTHORED_SCHEMA.read_bytes())

    def test_prints_the_schema_for_scripts(self):
        """
        Test both orders, and both names of the option.
        """
        for args in (["-a", "--schema"], ["--schema", "-a"], ["--ad-hoc", "--schema"]):
            with self.subTest(args):
                result = CliRunner().invoke(app, args)

                self.assertEqual(result.exit_code, 0, result.output)
                # Read as text, as git can change the line endings on Windows
                self.assertEqual(
                    result.stdout_bytes.decode(), SCRIPT_SCHEMA.read_text("utf-8")
                )

    def test_needs_no_network(self):
        """
        Test that printing either schema never opens a connection.
        """
        for args in (["--schema"], ["-a", "--schema"]):
            with self.subTest(args), patch(
                "socket.socket.connect", side_effect=AssertionError("used the network")
            ), patch(
                "socket.getaddrinfo", side_effect=AssertionError("used the network")
            ):
                result = CliRunner().invoke(app, args)

                self.assertEqual(result.exit_code, 0, result.output)
                self.assertIn("$schema", json.loads(result.stdout_bytes))

    def test_after_a_script_it_belongs_to_the_script(self):
        """
        Test that a script can have an argument with the option's name.
        """
        Path("show").write_text(
            "args: [{ schema: { type: bool, default: false } }]\n"
            "cmd: echo {{ arg.schema }} > out.txt\n"
        )

        result = CliRunner().invoke(app, ["-a", "show", "--schema"])

        self.assertEqual((result.exit_code, result.output), (0, ""))
        self.assertEqual(Path("out.txt").read_text().split(), ["true"])


class TestDocsOption(EmptyDirectoryTestCase):
    """
    --docs prints the user guide, wherever it is run.
    """

    def test_prints_the_user_guide_byte_for_byte(self):
        result = CliRunner().invoke(app, ["--docs"])

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(result.stdout_bytes, user_guide(__version__))

    def test_works_beside_a_recipe_that_cannot_be_read(self):
        Path("tasktree.yaml").write_text("tasks: [unclosed", encoding="utf-8")

        result = CliRunner().invoke(app, ["--docs"])

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(result.stdout_bytes, user_guide(__version__))


class TestReferenceOptionsBesideATask(EmptyDirectoryTestCase):
    """
    Given with a task name, the options still only print.
    """

    def test_the_task_does_not_run_and_nothing_else_is_printed(self):
        Path("tasktree.yaml").write_text(
            "tasks:\n  build:\n    cmd: echo ran > ran.txt\n", encoding="utf-8"
        )

        for option, printed in (
            ("--schema", AUTHORED_SCHEMA.read_bytes()),
            ("--docs", user_guide(__version__)),
        ):
            with self.subTest(option=option):
                result = CliRunner().invoke(app, [option, "build"])

                self.assertEqual(result.exit_code, 0, result.output)
                self.assertEqual(result.stdout_bytes, printed)
                self.assertEqual(result.stderr, "")
                self.assertFalse(Path("ran.txt").exists())


if __name__ == "__main__":
    unittest.main()
