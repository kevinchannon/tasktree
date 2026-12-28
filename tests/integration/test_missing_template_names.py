"""Integration tests for templates that use a name which does not exist."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from typer.testing import CliRunner

from tasktree.cli import app


class TestMissingTemplateNames(unittest.TestCase):
    def setUp(self):
        tmpdir = TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        self.root = Path(tmpdir.name)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)

    def _run_main(self, fields: str):
        (self.root / "tasktree.yaml").write_text(
            "tasks:\n"
            "  main:\n"
            "    args: [{ real: { default: x } }]\n"
            f"    {fields}\n"
        )
        return CliRunner().invoke(app, ["main"], env={"NO_COLOR": "1"})

    def test_a_missing_argument_is_explained_wherever_it_is_used(self):
        for fields in (
            'cmd: echo "{{ arg.typo }}"',
            'cmd: echo\n    working_dir: "{{ arg.typo }}"',
            'cmd: echo\n    inputs: ["{{ arg.typo }}"]',
            'cmd: echo\n    outputs: ["{{ arg.typo }}"]',
        ):
            with self.subTest(fields=fields):
                result = self._run_main(fields)
                output = " ".join(result.output.split())
                self.assertEqual(result.exit_code, 1, output)
                self.assertIsInstance(result.exception, SystemExit)
                self.assertIn("Argument 'typo' is not defined. Available: real", output)
                self.assertNotIn("_ArgNamespace", output)

    def test_a_missing_built_in_variable_is_explained(self):
        result = self._run_main('cmd: echo "{{ tt.typo }}"')

        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn(
            "Built-in variable 'typo' is not defined. Available: ",
            " ".join(result.output.split()),
        )

    def test_a_task_can_allow_for_a_missing_argument(self):
        result = self._run_main(
            "cmd: echo done > \"{{ arg.typo | default('fallback') }}.txt\""
        )

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertTrue((self.root / "fallback.txt").exists())

    def test_a_task_can_allow_for_an_unset_environment_variable(self):
        result = self._run_main(
            "cmd: echo done > \"{{ env.TT_TEST_UNSET | default('fallback') }}.txt\""
        )

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertTrue((self.root / "fallback.txt").exists())


if __name__ == "__main__":
    unittest.main()
