"""Integration tests for templates in the arguments a task passes to a dependency."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from typer.testing import CliRunner

from tasktree.cli import app

RECIPE = """
variables:
  n: hello
tasks:
  dep:
    args: [who]
    inputs: [in.txt]
    outputs: ["{{ arg.who }}.txt"]
    cmd: echo "{{ arg.who }}" > "{{ arg.who }}.txt"
  main:
    args:
      - a: { default: given }
      - $shell_only: { default: hidden }
    deps: [{ dep: %s }]
    outputs: [main.txt]
    cmd: echo run >> main.txt
"""


class TestDependencyArgRendering(unittest.TestCase):
    def setUp(self):
        tmpdir = TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        self.root = Path(tmpdir.name)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)
        (self.root / "in.txt").touch()

    def _run(self, *args: str):
        with patch.dict(os.environ, {"NO_COLOR": "1", "TT_TEST_WHO": "from-env"}):
            return CliRunner().invoke(app, list(args))

    def _write(self, dep_args: str) -> None:
        (self.root / "tasktree.yaml").write_text(RECIPE % dep_args)

    def test_templates_are_filled_in(self):
        for template, expected in (
            ("{{ var.n }}", "hello"),
            ("{{ env.TT_TEST_WHO }}", "from-env"),
            ("{{ arg.a }}", "given"),
            ("{{arg.a}}", "given"),
            ("{{ arg.a | upper }}-{{ var.n }}", "GIVEN-hello"),
            ("{% if arg.a == 'given' %}yes{% else %}no{% endif %}", "yes"),
            ("{% raw %}{{ .Names }}{% endraw %}", "{{ .Names }}"),
        ):
            for dep_args in (f'["{template}"]', f'{{ who: "{template}" }}'):
                with self.subTest(dep_args=dep_args):
                    self._write(dep_args)
                    output = self.root / f"{expected}.txt"
                    output.unlink(missing_ok=True)
                    result = self._run("--force", "main")
                    self.assertEqual(result.exit_code, 0, result.output)
                    self.assertEqual(output.read_text(), f"{expected}\n")

    def test_what_a_dependency_wrote_is_an_input_of_the_task(self):
        self._write('["{{ var.n }}"]')
        ran = self.root / "main.txt"

        for _ in range(2):
            self.assertEqual(self._run("main").exit_code, 0)
            self.assertEqual(ran.read_text().count("run"), 1)

        os.utime(self.root / "hello.txt", (4e9, 4e9))
        self.assertEqual(self._run("main").exit_code, 0)
        self.assertEqual(ran.read_text().count("run"), 2)

    def test_an_imported_task_uses_its_own_files_variables(self):
        (self.root / "lib.yaml").write_text(RECIPE % '["{{ var.n }}"]')
        (self.root / "tasktree.yaml").write_text(
            "imports: [{ file: lib.yaml, as: lib }]\n"
            "variables: { n: from-the-root }\n"
            "tasks: { all: { deps: [lib.main], cmd: echo } }\n"
        )

        result = self._run("all")

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertTrue((self.root / "hello.txt").exists())

    def test_what_cannot_be_filled_in_is_a_recipe_error(self):
        for template, said in (
            ("{{ self.inputs.x }}", "{{ self.inputs.x }} cannot be used here"),
            ("{{ dep.dep.outputs.x }}", "{{ dep.dep.outputs.x }} cannot be used here"),
            ("{{ tt.user_name }}", "{{ tt.user_name }} cannot be used here"),
            ("{{ arg.typo }}", "Argument 'typo' is not defined"),
            ("{{ arg.shell_only }}", "Argument 'shell_only' is exported"),
            ("{{ var.typo }}", "'typo' is not defined"),
            ("{{ env.TT_TEST_UNSET }}", "'TT_TEST_UNSET' is not set"),
            ("{{ .Names }}", "Malformed template"),
        ):
            with self.subTest(template=template):
                self._write(f'["{template}"]')
                result = self._run("main")
                output = " ".join(result.output.split())
                self.assertEqual(result.exit_code, 1)
                self.assertIsInstance(result.exception, SystemExit)
                self.assertIn(said, output)
                self.assertNotIn("Traceback", output)
                if "var.typo" not in template:  # Found before tasks are looked at
                    self.assertIn("Task 'main': cannot fill in an argument", output)


if __name__ == "__main__":
    unittest.main()
