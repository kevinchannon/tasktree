"""
'--show' prints variable values, and leaves alone what only a run can know.
"""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml
from typer.testing import CliRunner

from tasktree.cli import app

RECIPE = """
variables:
  name: world
tasks:
  main:
    args: [who]
    working_dir: '{{ var.name }}-dir'
    inputs: [{ src: '{{ var.name }}/in.txt' }]
    outputs: ['{{ var.name }}.out']
    cmd: >-
      plain={{ var.name }}
      filtered={{ var.name | upper }}
      arg={{ arg.who }}
      mixed={{ var.name + arg.who }}
      env={{ env.HOME }}
      self={{ self.inputs.src }}
      raw={% raw %}{{ var.name }}{% endraw %}
"""


class TestShowPrintsVariableValues(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.task = self.show(RECIPE, "main")

    def show(self, document: str, task_name: str) -> dict:
        recipe = self.root / "tasktree.yaml"
        recipe.write_text(document, encoding="utf-8")
        result = CliRunner().invoke(
            app,
            ["--tasks", str(recipe), "--show", task_name],
            env={"NO_COLOR": "1", "COLUMNS": "500"},
        )
        self.assertEqual(result.exit_code, 0, result.output)
        shown = result.output[result.output.index(f"\n{task_name}:") :]
        return yaml.safe_load(shown)[task_name]

    def test_path_fields_show_values(self):
        self.assertEqual(self.task["working_dir"], "world-dir")
        self.assertEqual(self.task["inputs"], [{"src": "world/in.txt"}])
        self.assertEqual(self.task["outputs"], ["world.out"])

    def test_command_shows_values_and_keeps_what_only_a_run_knows(self):
        for expected in (
            "plain=world",
            "filtered=WORLD",
            "arg={{ arg.who }}",
            "mixed={{ var.name + arg.who }}",
            "env={{ env.HOME }}",
            "self={{ self.inputs.src }}",
            "raw={% raw %}{{ var.name }}{% endraw %}",
        ):
            with self.subTest(expected):
                self.assertIn(expected, self.task["cmd"])

    def test_imported_task_shows_its_own_variable(self):
        (self.root / "child.tasks").write_text(
            "variables:\n  who: child\ntasks:\n  t:\n    cmd: hi {{ var.who }}\n",
            encoding="utf-8",
        )
        self.assertEqual(
            self.show("imports:\n  - file: child.tasks\n    as: c\n", "c.t")["cmd"],
            "hi child",
        )


if __name__ == "__main__":
    unittest.main()
