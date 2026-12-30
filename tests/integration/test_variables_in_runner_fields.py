"""Integration tests for ``{{ var.* }}`` in runner and interpreter definitions."""

import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml
from typer.testing import CliRunner

from tasktree.cli import app

# Python rather than a shell, so that these run on every platform
WRITE_VALUE = "open('out.txt', 'w').write(value)"


class TestVariablesInRunnerFields(unittest.TestCase):
    def setUp(self):
        tmpdir = TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        self.root = Path(tmpdir.name)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)

    def _interpreter(self, value: str) -> dict:
        python = Path(sys.executable).as_posix()
        return {"cmd": f'"{python}"', "ext": ".py", "preamble": f"value = '{value}'"}

    def _value_seen_by(self, task: dict, options: tuple = (), **recipe) -> str:
        """Run a task, and return the value that its interpreter was given."""
        recipe = {
            "variables": {"greeting": "hello"},
            "tasks": {"main": {"cmd": WRITE_VALUE, **task}},
            **recipe,
        }
        (self.root / "tasktree.yaml").write_text(yaml.safe_dump(recipe))
        result = CliRunner().invoke(app, ["--force", *options, "main"], env={"NO_COLOR": "1"})
        self.assertEqual(result.exit_code, 0, result.output)
        return (self.root / "out.txt").read_text()

    def test_a_runners_interpreter_can_use_any_template(self):
        for template, expected in (
            ("{{ var.greeting }}", "hello"),
            ("{{ var.greeting | upper }}", "HELLO"),
            ("{% if var.greeting == \"hello\" %}yes{% endif %}", "yes"),
        ):
            with self.subTest(template=template):
                value = self._value_seen_by(
                    {"runner": "r"},
                    runners={"r": {"interpreter": self._interpreter(template)}},
                )
                self.assertEqual(value, expected)

    def test_a_variables_value_is_not_rendered_again(self):
        value = self._value_seen_by(
            {"runner": "r"},
            variables={"names": "{{ .Names }}"},
            runners={"r": {"interpreter": self._interpreter("{{ var.names }}")}},
        )
        self.assertEqual(value, "{{ .Names }}")

    def test_a_tasks_own_interpreter_can_use_variables(self):
        interpreter = self._interpreter("{{ var.greeting | upper }}")
        self.assertEqual(self._value_seen_by({"interpreter": interpreter}), "HELLO")

    def test_a_named_interpreter_can_use_variables(self):
        interpreters = {"py": self._interpreter("{{ var.greeting | upper }}")}
        for used_by, task, recipe in (
            ("a task", {"interpreter": "py"}, {}),
            (
                "a runner",
                {"runner": "r"},
                {"runners": {"r": {"interpreter": {"use": "py"}}}},
            ),
            ("an inline runner", {"runner": {"interpreter": {"use": "py"}}}, {}),
        ):
            with self.subTest(used_by=used_by):
                value = self._value_seen_by(task, interpreters=interpreters, **recipe)
                self.assertEqual(value, "HELLO")

    def test_a_variable_that_only_an_interpreter_uses_is_evaluated(self):
        value = self._value_seen_by(
            {"interpreter": "py"},
            variables={"greeting": {"eval": "echo hello"}},
            interpreters={"py": self._interpreter("{{ var.greeting }}")},
        )
        self.assertEqual(value, "hello")

    def test_the_default_interpreter_can_use_variables(self):
        interpreters = {"default": "py", "py": self._interpreter("{{ var.greeting }}")}
        self.assertEqual(self._value_seen_by({}, interpreters=interpreters), "hello")

    def test_an_interpreter_chosen_on_the_command_line_can_use_variables(self):
        interpreters = {"py": self._interpreter("{{ var.greeting }}")}
        value = self._value_seen_by(
            {}, options=["--interpreter", "py"], interpreters=interpreters
        )
        self.assertEqual(value, "hello")

    def test_an_imported_interpreter_uses_its_own_files_variables(self):
        imported = {
            "variables": {"greeting": "from-lib"},
            "interpreters": {"py": self._interpreter("{{ var.greeting }}")},
            "runners": {"r": {"interpreter": {"use": "py"}}},
            "tasks": {"main": {"cmd": WRITE_VALUE, "runner": "r", "pin_runner": True}},
        }
        (self.root / "lib.yaml").write_text(yaml.safe_dump(imported))
        value = self._value_seen_by(
            {"deps": ["lib.main"], "cmd": "echo {{ var.greeting }}"},
            imports=[{"file": "lib.yaml", "as": "lib"}],
        )
        self.assertEqual(value, "from-lib")

    def test_a_variable_that_does_not_exist_is_explained(self):
        recipe = {
            "runners": {"r": {"interpreter": self._interpreter("{{ var.typo }}")}},
            "tasks": {"main": {"runner": "r", "cmd": WRITE_VALUE}},
        }
        (self.root / "tasktree.yaml").write_text(yaml.safe_dump(recipe))
        result = CliRunner().invoke(app, ["main"], env={"NO_COLOR": "1"})
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn("Variable 'typo' is not defined", result.output)
        self.assertFalse((self.root / "out.txt").exists())

    def test_the_variables_of_an_unused_interpreter_are_not_evaluated(self):
        value = self._value_seen_by(
            {"interpreter": "py"},
            variables={"greeting": "hello", "bad": {"eval": "exit 1"}},
            interpreters={
                "py": self._interpreter("{{ var.greeting }}"),
                "unused": self._interpreter("{{ var.bad }}"),
            },
        )
        self.assertEqual(value, "hello")


class TestRerunsWhenAVariableChanges(unittest.TestCase):
    """A task depends on the variables its runner and interpreter use."""

    def setUp(self):
        tmpdir = TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        self.root = Path(tmpdir.name)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)
        (self.root / "in.txt").touch()

    def _runs(self, task: dict, greeting: str, other: str = "", **recipe) -> int:
        """Run the task, and return how many times it has run so far."""
        recipe = {
            "variables": {"greeting": greeting, "other": other},
            "tasks": {
                "main": {
                    "inputs": ["in.txt"],
                    "outputs": ["runs.txt"],
                    "cmd": "open('runs.txt', 'a').write('x')",
                    **task,
                }
            },
            **recipe,
        }
        (self.root / "tasktree.yaml").write_text(yaml.safe_dump(recipe))
        result = CliRunner().invoke(app, ["main"], env={"NO_COLOR": "1"})
        self.assertEqual(result.exit_code, 0, result.output)
        return len((self.root / "runs.txt").read_text())

    def test_only_a_variable_that_is_used_matters(self):
        python = Path(sys.executable).as_posix()
        interpreter = {
            "cmd": f'"{python}"',
            "ext": ".py",
            "preamble": "value = '{{ var.greeting }}'",
        }
        for where, task, recipe in (
            ("runner", {"runner": "r"}, {"runners": {"r": {"interpreter": interpreter}}}),
            ("task", {"interpreter": interpreter}, {}),
            ("section", {"interpreter": "py"}, {"interpreters": {"py": interpreter}}),
        ):
            with self.subTest(interpreter_defined_in=where):
                for name in ("runs.txt", ".tasktree/state/tasktree.yaml.state"):
                    (self.root / name).unlink(missing_ok=True)
                self.assertEqual(self._runs(task, "hello", **recipe), 1)
                self.assertEqual(self._runs(task, "hello", **recipe), 1)
                self.assertEqual(self._runs(task, "hello", other="x", **recipe), 1)
                self.assertEqual(self._runs(task, "bye", **recipe), 2)


if __name__ == "__main__":
    unittest.main()
