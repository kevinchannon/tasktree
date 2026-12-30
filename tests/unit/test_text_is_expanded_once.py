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
from tasktree.executor import ExecutionError, Executor
from tasktree.parser import Recipe, Task, parse_recipe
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
            recipe, StateManager(self.root / ".tasktree-state", logger_stub), logger_stub, make_process_runner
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


class TestExpressionsInVariables(FilledInCommandTestCase):
    def test_a_variables_text_is_filled_in_by_jinja(self):
        for expected, text in (
            ("ONE", "{{ var.a | upper }}"),
            ("one-two", "{{ var.a ~ '-two' }}"),
            ("yes", "{% if var.a == 'one' %}yes{% else %}no{% endif %}"),
            ("ONE", "{% filter upper %}{{ var.a }}{% endfilter %}"),
            ("one!", "{% with x = var.a %}{{ x }}!{% endwith %}"),
            ("{{ var.a }}", "{% raw %}{{ var.a }}{% endraw %}"),
            ("{{.Names}} ONE", "{{.Names}} {{ var.a | upper }}"),
            ("{% other %} one", "{% other %} {{ var.a }}"),
            ("ONE-main", "{{ var.a | upper }}-{{ tt.task_name }}"),
            ("onemain", "{{ var.a ~ tt.task_name }}"),
        ):
            for definition in (text, {"env": "TT_TEST_NOT_SET", "default": text}):
                with self.subTest(definition=definition):
                    self.assertEqual(
                        self._filled_in({"a": "one", "last": definition}), expected
                    )

    def test_an_expression_uses_a_value_as_it_is(self):
        (self.root / "file.txt").write_text("{{ env.tt_test_e }}")
        self.assertEqual(
            self._filled_in({
                "file": {"read": "file.txt"}, "last": "{{ var.file | upper }}",
            }),
            "{{ ENV.TT_TEST_E }}",
        )

    def test_a_variable_that_is_not_defined_is_reported(self):
        for text in ("{{ var.ghost }}", "{{ var.ghost | upper }}"):
            with self.subTest(text=text):
                with self.assertRaisesRegex(ValueError, "'ghost' is not defined"):
                    self._filled_in({"last": text})


class TestVariableNames(FilledInCommandTestCase):
    def test_any_name_without_a_dot_can_be_used(self):
        for name in ("my-name", "naïve", "名前", "🎉", "my-1st", "class", "items"):
            for expected, last in (
                ("one", f"{{{{ var.{name} }}}}"),
                ("ONE-main", f"{{{{ var.{name} | upper }}}}-{{{{ tt.task_name }}}}"),
            ):
                with self.subTest(name=name, last=last):
                    # 'my' is there to be mistaken for part of the longer names
                    variables = {"my": "wrong", name: "one"}
                    self.assertEqual(
                        self._filled_in({**variables, "last": last}), expected
                    )
                    self._write("tasktree.yaml", {
                        "variables": variables,
                        "tasks": {"main": {"args": ["who"], "cmd": last}},
                    })
                    self.assertEqual(self._command_run("main"), expected)

    def test_in_an_imported_recipe(self):
        self._write("lib.yaml", {
            "variables": {"my-name": "one", "last": "{{ var.my-name }}-end"},
            "tasks": {"main": {"cmd": "{{ var.my-name }} {{ var.last }}"}},
        })
        self._write(
            "tasktree.yaml", {"imports": [{"file": "lib.yaml", "as": "my-lib"}]}
        )
        self.assertEqual(self._command_run("my-lib.main"), "one one-end")


class TestEvalCommands(FilledInCommandTestCase):
    def test_a_command_is_filled_in_before_it_runs(self):
        (self.root / "file.txt").write_text("text")
        for expected, command in (
            ("text", f"{PRINT_FILE} {{{{ var.name }}}}"),
            ("text", f'{PRINT_FILE} "{{{{ tt.recipe_dir }}}}{os.sep}{{{{ var.name }}}}"'),
            ("FILE.TXT", "echo {{ var.name | upper }}"),
            ("from-the-environment", "echo {{ env.TT_TEST_E }}"),
        ):
            with self.subTest(command=command):
                self.assertEqual(
                    self._filled_in({"name": "file.txt", "last": {"eval": command}}),
                    expected,
                )

    def test_a_command_is_filled_in_for_a_command_that_only_prints(self):
        self._write("tasktree.yaml", {
            "variables": {"a": "one", "last": {"eval": "echo {{ var.a }}-two"}},
            "tasks": {"main": {"desc": "{{ var.last }}", "cmd": "x"}},
        })
        recipe = parse_recipe(self.root / "tasktree.yaml", for_display=True)
        recipe.evaluate_for_display(["main"], ["desc"])
        self.assertEqual(recipe.tasks["main"].desc, "one-two")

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
                with self.assertRaisesRegex(
                    ValueError, "(?s)'last'.*before any task runs"
                ):
                    self._filled_in({"last": {"eval": f"echo {{{{ {reference} }}}}"}})


class TestTextFromOutsideTheRecipe(FilledInCommandTestCase):
    OUTSIDE = "{{ env.TT_TEST_E }} {{ var.a }} {{ arg.who }} {{ tt.task_name }}"

    def setUp(self):
        super().setUp()
        (self.root / "file.txt").write_text(self.OUTSIDE)
        environment = patch.dict(os.environ, {"TT_TEST_RAW": self.OUTSIDE})
        environment.start()
        self.addCleanup(environment.stop)

    def test_it_is_used_exactly_as_it_is(self):
        for source in (
            {"read": "file.txt"},
            {"eval": f"{PRINT_FILE} file.txt"},
            {"env": "TT_TEST_RAW", "default": "{{ var.a }}"},
        ):
            for expected, definitions in (
                (self.OUTSIDE, {"last": source}),
                (f"{self.OUTSIDE}/one", {
                    "text": source, "last": "{{ var.text }}/{{ var.a }}",
                }),
                # Only the recipe's own part is a template
                (f"{self.OUTSIDE}/main/ada", {
                    "text": source,
                    "middle": "{{ var.text }}/{{ tt.task_name }}",
                    "last": "{{ var.middle }}/{{ arg.who }}",
                }),
            ):
                with self.subTest(source=source, definitions=definitions):
                    self.assertEqual(
                        self._filled_in({"a": "one", **definitions}), expected
                    )

    def test_the_default_of_an_environment_variable_is_the_recipes(self):
        default = "{{ var.a }}-{{ tt.task_name }}"
        self.assertEqual(
            self._filled_in({
                "a": "one", "last": {"env": "TT_TEST_NOT_SET", "default": default},
            }),
            "one-main",
        )
        self.assertEqual(
            self._filled_in({
                "empty": {"env": "TT_TEST_NOT_SET", "default": ""},
                "last": "[{{ var.empty }}]",
            }),
            "[]",
        )

    def test_in_the_path_of_a_dependencys_output(self):
        self._write("tasktree.yaml", {
            "variables": {
                "text": {"read": "file.txt"},
                "through": "{{ dep.build.outputs.o }}",
            },
            "tasks": {
                "build": {"outputs": [{"o": "{{ var.text }}"}], "cmd": "x"},
                "main": {
                    "deps": ["build"],
                    "args": ["who"],
                    "cmd": "{{ dep.build.outputs.o }} {{ var.through }}",
                },
            },
        })
        self.assertEqual(self._command_run("main"), f"{self.OUTSIDE} {self.OUTSIDE}")


class TestVariablesFilledInWhereTheyAreUsed(FilledInCommandTestCase):
    def test_an_expression_works_on_the_filled_in_value(self):
        for expected, last in (
            ("MAIN-ADA", "{{ var.task | upper }}"),
            ("yes", "{% if var.task == 'main-ada' %}yes{% endif %}"),
            ("[main-ada]", "[{{ var.task }}]"),
        ):
            with self.subTest(last=last):
                self.assertEqual(
                    self._filled_in(
                        {"task": "{{ tt.task_name }}-{{ arg.who }}", "last": last}
                    ),
                    expected,
                )

    def test_an_eval_command_uses_one(self):
        self.assertEqual(
            self._filled_in({
                "e": "{{ env.TT_TEST_E }}", "last": {"eval": "echo {{ var.e | upper }}"},
            }),
            "FROM-THE-ENVIRONMENT",
        )
        with self.assertRaisesRegex(ValueError, "before any task runs"):
            self._filled_in({
                "task": "{{ tt.task_name }}", "last": {"eval": "echo {{ var.task }}"},
            })

    def test_in_a_tasks_other_fields(self):
        """Also a path that names another, and an expression on an output."""
        self._write("tasktree.yaml", {
            "variables": {
                "e": "{{ env.TT_TEST_E }}",
                "own": "{{ self.inputs.first }}",
                "made": "{{ dep.build.outputs.o }}",
            },
            "tasks": {
                "build": {
                    "args": ["name"],
                    "outputs": [{"o": "{{ arg.name }}.txt"}],
                    "cmd": "x",
                },
                "main": {
                    "deps": [{"build": ["{{ var.e }}"]}],
                    "args": ["who"],
                    "inputs": [{"second": "{{ var.own }}.bak"}, {"first": "{{ var.made }}"}],
                    "cmd": "{{ self.inputs.second }} {{ dep.build.outputs.o | upper }}",
                },
            },
        })
        self.assertEqual(
            self._command_run("main"),
            "from-the-environment.txt.bak FROM-THE-ENVIRONMENT.TXT",
        )

    def test_a_task_is_hashed_with_the_outputs_it_uses(self):
        task = Task(name="main", cmd="{{ dep.build.outputs.o }}")
        recipe = Recipe(
            tasks={"main": task},
            project_root=self.root,
            recipe_path=self.root / "tasktree.yaml",
        )
        executor = Executor(
            recipe, StateManager(self.root / ".tasktree-state", logger_stub), logger_stub, make_process_runner
        )
        hashes = set()
        for path in ("a.txt", "b.txt"):
            task.dependency_outputs = {"build": {"o": path}}
            hashes.add(executor.task_hash(task))
        self.assertEqual(len(hashes), 2)

    def test_the_working_dir_cannot_use_itself_through_one(self):
        self._write("tasktree.yaml", {
            "variables": {"here": "{{ tt.working_dir }}/x"},
            "tasks": {"main": {"working_dir": "{{ var.here }}", "cmd": "x"}},
        })
        with self.assertRaisesRegex(ExecutionError, "circular"):
            self._command_run("main")


class TestVariablesThatUseThemselves(FilledInCommandTestCase):
    def test_it_is_reported(self):
        for definition in (
            "{{ var.last }}",
            {"eval": "echo {{ var.last }}"},
            {"env": "TT_TEST_NOT_SET", "default": "{{ var.last }}"},
        ):
            with self.subTest(definition=definition):
                with self.assertRaisesRegex(ValueError, "Circular.*last -> last"):
                    self._filled_in({"last": definition})


if __name__ == "__main__":
    unittest.main()
