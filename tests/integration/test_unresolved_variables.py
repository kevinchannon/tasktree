"""
'--list', '--show' and '--tree' only print, so a variable they cannot evaluate
is printed as written; running the task is what reports it.
"""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock

from rich.console import Console
from typer.testing import CliRunner

from tasktree.cli import app
from tasktree.cli_commands.list_tasks import list_tasks
from tasktree.cli_commands.show_task import show_task
from tasktree.cli_commands.show_tree import show_tree

RECIPE = """
variables:
  good: world
  failing: { eval: "exit 1" }
  unset: { env: TT_TEST_SURELY_UNSET }
  command_only: { eval: "echo ran> command_only.txt" }
  dependency_only: { eval: "echo ran> dependency_only.txt" }
tasks:
  helper:
    args:
      - level: { default: "{{ var.failing }}" }
    cmd: echo {{ var.dependency_only }}
  main:
    desc: hello {{ var.good }} {{ var.failing }}
    args:
      - mode: { default: "{{ var.unset }}" }
    deps: [helper]
    cmd: >-
      echo {{ var.good }} {{ var.failing }} {{ var.undefined }}
      {{ var.command_only }}
"""


class DisplayTestCase(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "tasktree.yaml").write_text(RECIPE, encoding="utf-8")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)

    def invoke(self, *arguments: str):
        return CliRunner().invoke(
            app, list(arguments), env={"NO_COLOR": "1", "COLUMNS": "500"}
        )

    def output_of(self, *arguments: str) -> str:
        result = self.invoke(*arguments)
        self.assertEqual(result.exit_code, 0, result.output)
        return result.output

    def evaluated(self, name: str) -> bool:
        return (self.root / f"{name}.txt").exists()


class TestUnresolvedVariablesArePrintedAsWritten(DisplayTestCase):
    def test_list(self):
        output = self.output_of("--list")
        self.assertIn("hello world {{ var.failing }}", output)
        self.assertIn("{{ var.unset }}", output)

    def test_show(self):
        output = self.output_of("--show", "main")
        self.assertIn(
            "echo world {{ var.failing }} {{ var.undefined }}", output
        )

    def test_tree(self):
        self.assertIn("helper(level={{ var.failing }})", self.output_of("--tree", "main"))

    def test_running_the_task_still_reports_it(self):
        result = self.invoke("main")
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn("failing", result.output)


class TestOnlyPrintedVariablesAreEvaluated(DisplayTestCase):
    def test_list_leaves_commands_alone(self):
        self.output_of("--list")
        self.assertFalse(self.evaluated("command_only"))
        self.assertFalse(self.evaluated("dependency_only"))

    def test_tree_leaves_commands_alone(self):
        self.output_of("--tree", "main")
        self.assertFalse(self.evaluated("command_only"))
        self.assertFalse(self.evaluated("dependency_only"))

    def test_show_leaves_dependencies_alone(self):
        self.output_of("--show", "main")
        self.assertTrue(self.evaluated("command_only"))
        self.assertFalse(self.evaluated("dependency_only"))

    def test_bare_listing_evaluates_nothing(self):
        self.output_of("--tasks", "tasktree.yaml")
        self.assertFalse(self.evaluated("command_only"))


class TestUnresolvedVariablesAreRed(DisplayTestCase):
    def red_text(self, command, *arguments: str) -> str:
        logger = MagicMock()
        command(logger, *arguments)
        console = Console(width=500, color_system="standard", force_terminal=True)
        return "".join(
            segment.text
            for call in logger.info.call_args_list
            for segment in console.render(call.args[0])
            if segment.style and segment.style.color
            if segment.style.color.name == "red"
        )

    def test_list(self):
        red = self.red_text(list_tasks)
        self.assertIn("{{ var.failing }}", red)
        self.assertIn("{{ var.unset }}", red)
        self.assertNotIn("world", red)

    def test_show(self):
        red = self.red_text(show_task, "main")
        self.assertIn("{{ var.failing }}", red)
        self.assertIn("{{ var.undefined }}", red)
        self.assertNotIn("world", red)

    def test_tree(self):
        self.assertEqual(self.red_text(show_tree, "main"), "{{ var.failing }}")


if __name__ == "__main__":
    unittest.main()
