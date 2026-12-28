"""Integration tests that mistakes in 'tasks' are reported without a traceback."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml
from typer.testing import CliRunner

from tasktree.cli import app


class TestMistakesInTasks(unittest.TestCase):
    def setUp(self):
        tmpdir = TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        self.root = Path(tmpdir.name)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)

    def _write(self, name: str, recipe: dict) -> None:
        (self.root / name).write_text(yaml.safe_dump(recipe))

    def _run(self, *args: str) -> tuple[int, str]:
        """Run tt, and return its exit code, and its output as one line."""
        result = CliRunner().invoke(app, list(args), env={"NO_COLOR": "1"})
        # An error that nothing caught, which would print a traceback
        self.assertIsInstance(result.exception, (SystemExit, type(None)))
        return result.exit_code, " ".join(result.output.split())

    def test_a_missing_dependency(self):
        self._write(
            "tasktree.yaml",
            {
                "tasks": {
                    "main": {"deps": ["first", "nope"], "cmd": "echo"},
                    "first": {"cmd": "echo first-ran"},
                }
            },
        )
        problem = "Task 'main' depends on 'nope', which does not exist"
        self.assertEqual(
            self._run("main"), (1, f"Error in dependencies: {problem}")
        )
        self.assertEqual(
            self._run("--tree", "main"),
            (1, f"Error building dependency tree: {problem}"),
        )
        for args in (["first"], ["--list"], ["--show", "main"]):
            with self.subTest(args=args):
                self.assertEqual(self._run(*args)[0], 0)

    def test_a_dependency_loop(self):
        self._write(
            "tasktree.yaml",
            {
                "tasks": {
                    "main": {"deps": ["main"], "cmd": "echo"},
                    "other": {"cmd": "echo"},
                }
            },
        )
        self.assertEqual(
            self._run("main"),
            (1, "Error in dependencies: Dependencies form a loop: main → main"),
        )
        self.assertEqual(self._run("other")[0], 0)

    def test_a_missing_dependency_in_an_imported_file(self):
        self._write("lib.yaml", {"tasks": {"a": {"deps": ["nope"], "cmd": "echo"}}})
        self._write(
            "tasktree.yaml",
            {
                "imports": [{"file": "lib.yaml", "as": "lib"}],
                "tasks": {"main": {"deps": ["lib.a"], "cmd": "echo"}},
            },
        )
        code, output = self._run("main")
        self.assertEqual(code, 1)
        self.assertIn("Task 'lib.a' depends on 'lib.nope', which", output)

    def test_tasks_of_the_wrong_type(self):
        for tasks, type_name in (
            (["main"], "list"),
            ([], "list"),
            ("main", "str"),
            (5, "int"),
            (False, "bool"),
        ):
            with self.subTest(tasks=tasks):
                self._write("lib.yaml", {"tasks": tasks})
                problem = f"lib.yaml: tasks must be a mapping, not {type_name}"
                for args in (["main"], ["--list"], ["--show", "main"]):
                    code, output = self._run("--tasks", "lib.yaml", *args)
                    self.assertEqual(code, 1)
                    self.assertIn(problem, output)

                self._write(
                    "tasktree.yaml",
                    {
                        "imports": [{"file": "lib.yaml", "as": "lib"}],
                        "tasks": {"main": {"cmd": "echo"}},
                    },
                )
                code, output = self._run("main")
                self.assertEqual(code, 1)
                self.assertIn(problem, output)

    def test_an_empty_tasks_section_is_allowed(self):
        self._write("lib.yaml", {"tasks": None})
        self._write(
            "tasktree.yaml",
            {
                "imports": [{"file": "lib.yaml", "as": "lib"}],
                "tasks": {"main": {"cmd": "echo"}},
            },
        )
        self.assertEqual(self._run("main")[0], 0)


if __name__ == "__main__":
    unittest.main()
