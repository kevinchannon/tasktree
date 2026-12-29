"""
A definition the request never uses must not be able to fail it.

Each recipe holds one broken definition that task 'main' has no use for, and
every command that names or lists 'main' must still succeed.
"""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from typer.testing import CliRunner

from tasktree.cli import app

COMMANDS = (["main"], ["--show", "main"], ["--tree", "main"], ["--list"])

MAIN = "tasks:\n  main:\n    cmd: echo hi\n"
# No interpreter: 'main' really runs, and naming bash would fail on Windows
OK_RUNNER = "  ok: { working_dir: '.' }\n"
MAIN_ON_OK = MAIN + "    runner: ok\n"


def _unused_variable(definition: str) -> str:
    return f"variables:\n  v: {definition}\n" + MAIN


def _unused_runner(definition: str) -> str:
    return f"runners:\n  bad: {definition}\n" + MAIN


UNUSED = {
    "variable with an int env default": _unused_variable("{ env: HOME, default: 5 }"),
    "variable with an unknown key": _unused_variable("{ env: HOME, wibble: 1 }"),
    "variable that is a list": _unused_variable("[1, 2]"),
    "variable that is null": _unused_variable("null"),
    "variable used only by an unused runner": (
        "variables:\n  v: [1]\n"
        "runners:\n  bad: { working_dir: '{{ var.v }}' }\n" + MAIN
    ),
    "runner with an unknown key": _unused_runner("{ wibble: 1 }"),
    "runner with a task argument": _unused_runner("{ working_dir: '{{ arg.x }}' }"),
    "runners section that is a list": "runners: [1]\n" + MAIN,
    "default runner no task falls back on": (
        "runners:\n  default: bad\n  bad: { wibble: 1 }\n"
        + OK_RUNNER + MAIN_ON_OK
    ),
    "default runner that is not a name": (
        "runners:\n  default: [1]\n" + OK_RUNNER + MAIN_ON_OK
    ),
    "dependency with no arguments in another task": (
        MAIN + "  other:\n    deps: [{ main: [] }]\n    cmd: x\n"
    ),
}


class UnusedDefinitionTestCase(unittest.TestCase):
    def setUp(self):
        self.runner = CliRunner()
        self.env = {"NO_COLOR": "1"}
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project_root = Path(tmp.name)
        # With --tasks the project root is the current folder, so the state file
        # of the project being developed would be overwritten
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.project_root)

    def invoke(self, recipe: str, command: list[str]):
        recipe_path = self.project_root / "tasktree.yaml"
        recipe_path.write_text(recipe, encoding="utf-8")
        return self.runner.invoke(
            app, ["--tasks", str(recipe_path), *command], env=self.env
        )


class TestUnusedDefinitionsAreTolerated(UnusedDefinitionTestCase):
    def test_every_command_succeeds(self):
        for name, recipe in UNUSED.items():
            for command in COMMANDS:
                with self.subTest(definition=name, command=command[0]):
                    result = self.invoke(recipe, command)
                    self.assertEqual(result.exit_code, 0, result.output)

    def test_runner_override_leaves_the_default_runner_unused(self):
        recipe = (
            "runners:\n  default: bad\n  bad: { wibble: 1 }\n"
            + OK_RUNNER + MAIN
        )
        result = self.invoke(recipe, ["--runner", "ok", "main"])
        self.assertEqual(result.exit_code, 0, result.output)


class TestUsedDefinitionsAreStillChecked(UnusedDefinitionTestCase):
    """The pruning must not drop something the request does depend on."""

    def assert_rejected(self, recipe: str, location: str):
        result = self.invoke(recipe, ["main"])
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn(location, result.output)

    def test_default_runner_a_task_falls_back_on(self):
        self.assert_rejected(
            "runners:\n  default: bad\n  bad: { wibble: 1 }\n" + MAIN,
            "runners.bad",
        )

    def test_default_runner_whose_shell_evaluates_a_variable(self):
        self.assert_rejected(
            "variables:\n  v: { eval: 'echo x' }\n"
            "runners:\n  default: bad\n  bad: { wibble: 1 }\n"
            + OK_RUNNER +
            "tasks:\n  main:\n    runner: ok\n    cmd: echo {{ var.v }}\n",
            "runners.bad",
        )

    def test_variable_reached_through_another_variable(self):
        self.assert_rejected(
            "variables:\n  inner: [1]\n  outer: '{{ var.inner }}'\n"
            "tasks:\n  main:\n    cmd: echo {{ var.outer }}\n",
            "variables.inner",
        )


if __name__ == "__main__":
    unittest.main()
