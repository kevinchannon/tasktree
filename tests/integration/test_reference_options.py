"""Integration tests for the options that print tasktree's own reference material."""

import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from typer.testing import CliRunner

from tasktree.cli import app

AUTHORED_SCHEMA = Path(__file__).parents[2] / "schema" / "tasktree-schema.json"


class TestSchemaOption(unittest.TestCase):
    """
    --schema prints the recipe schema and nothing else, wherever it is run.
    """

    def setUp(self):
        original_cwd = os.getcwd()
        tmpdir = TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        # Cleanups run in reverse, and Windows cannot delete the current directory
        self.addCleanup(os.chdir, original_cwd)
        os.chdir(tmpdir.name)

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


if __name__ == "__main__":
    unittest.main()
