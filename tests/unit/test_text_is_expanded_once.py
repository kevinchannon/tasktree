"""
Unit tests for what a task's command becomes once it has been filled in.

Text in a recipe is a template, and is filled in once. What goes into it is not
looked at again, however many variables it passes through.
"""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

import yaml

from helpers.logging import logger_stub
from tasktree.executor import Executor
from tasktree.parser import parse_recipe
from tasktree.process_runner import TaskOutputTypes, make_process_runner
from tasktree.state import StateManager

PRINT_FILE = "type" if os.name == "nt" else "cat"


class FilledInCommandTestCase(unittest.TestCase):
    def setUp(self):
        tmpdir = TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        self.root = Path(tmpdir.name).resolve()
        environment = patch.dict(os.environ, {"TT_TEST_E": "from-the-environment"})
        environment.start()
        self.addCleanup(environment.stop)

    def _write(self, name: str, recipe: dict[str, Any]) -> None:
        # In the order given: a variable is defined before it is used
        (self.root / name).write_text(
            yaml.safe_dump(recipe, sort_keys=False), encoding="utf-8"
        )

    def _command_run(self, task_name: str) -> str:
        """The command given to the shell for a task in tasktree.yaml."""
        recipe = parse_recipe(self.root / "tasktree.yaml", root_task=task_name)
        recipe.evaluate_variables(task_name)
        executor = Executor(
            recipe, StateManager(self.root, logger_stub), logger_stub, make_process_runner
        )
        with patch.object(executor, "_run_command_as_script") as run:
            executor.execute_task(task_name, TaskOutputTypes.ALL, {"who": "ada"})
        return run.call_args.args[0]

    def _filled_in(self, variables: dict[str, Any]) -> str:
        """What a task's command makes of the variable called 'last'."""
        self._write(
            "tasktree.yaml",
            {
                "variables": variables,
                "tasks": {"main": {"args": ["who"], "cmd": "{{ var.last }}"}},
            },
        )
        return self._command_run("main")


class TestVariablesUsedByVariables(FilledInCommandTestCase):
    def test_each_way_that_one_uses_another(self):
        (self.root / "file.txt").write_text("text")
        for expected, definitions in (
            ("one-two", {"last": "{{ var.a }}-two"}),
            ("one-b-c-d", {
                "b": "{{ var.a }}-b", "c": "{{ var.b }}-c", "last": "{{ var.c }}-d",
            }),
            ("text/one", {
                "file": {"read": "file.txt"}, "last": "{{ var.file }}/{{ var.a }}",
            }),
            ("one-out-end", {
                "out": {"eval": "echo {{ var.a }}-out"}, "last": "{{ var.out }}-end",
            }),
            ("one-default", {
                "last": {"env": "TT_TEST_NOT_SET", "default": "{{ var.a }}-default"},
            }),
            ("one-main-ada-end", {
                "task": "{{ var.a }}-{{ tt.task_name }}-{{ arg.who }}",
                "last": "{{ var.task }}-end",
            }),
        ):
            with self.subTest(definitions=definitions):
                self.assertEqual(
                    self._filled_in({"a": "one", **definitions}), expected
                )

    def test_in_an_imported_recipe(self):
        self._write("lib.yaml", {
            "variables": {
                "a": "one",
                "b": "{{ var.a }}-{{ tt.task_name }}",
                "last": "{{ var.b }}-end",
            },
            "tasks": {"main": {"cmd": "{{ var.last }}"}},
        })
        self._write("tasktree.yaml", {
            "imports": [{"file": "lib.yaml", "as": "lib"}],
            "variables": {"a": "another"},
        })
        self.assertEqual(self._command_run("lib.main"), "one-lib.main-end")


class TestEvalCommands(FilledInCommandTestCase):
    def test_a_command_is_filled_in_before_it_runs(self):
        (self.root / "file.txt").write_text("text")
        for expected, command in (
            ("text", f"{PRINT_FILE} {{{{ var.name }}}}"),
            ("text", f'{PRINT_FILE} "{{{{ tt.recipe_dir }}}}/{{{{ var.name }}}}"'),
            ("FILE.TXT", "echo {{ var.name | upper }}"),
            ("from-the-environment", "echo {{ env.TT_TEST_E }}"),
        ):
            with self.subTest(command=command):
                self.assertEqual(
                    self._filled_in({"name": "file.txt", "last": {"eval": command}}),
                    expected,
                )

    def test_braces_that_are_for_the_command_are_left(self):
        self.assertEqual(
            self._filled_in({"a": "one", "last": {"eval": "echo {{.Names}} {{ var.a }}"}}),
            "{{.Names}} one",
        )

    def test_what_belongs_to_a_task_cannot_be_used(self):
        for reference in (
            "arg.who", "self.inputs.i", "dep.other.outputs.o", "tt.task_name",
            "tt.working_dir", "tt.timestamp",
        ):
            with self.subTest(reference=reference):
                with self.assertRaisesRegex(ValueError, "before any task runs"):
                    self._filled_in({"last": {"eval": f"echo {{{{ {reference} }}}}"}})


if __name__ == "__main__":
    unittest.main()
