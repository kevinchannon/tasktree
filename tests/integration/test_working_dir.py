"""Integration tests that a task's files are looked for in its working_dir."""

import os
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import yaml
from typer.testing import CliRunner

from tasktree.cli import app


class WorkingDirTestCase(unittest.TestCase):
    def setUp(self):
        tmpdir = TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        self.root = Path(tmpdir.name)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)

    def write_recipe(self, recipe: dict) -> None:
        (self.root / "tasktree.yaml").write_text(
            yaml.safe_dump(recipe, sort_keys=False)
        )

    def write(self, name: str, text: str) -> None:
        """Write a file, dated later than any that is there already."""
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        self.age = getattr(self, "age", 1000) - 10
        when = time.time() - self.age
        os.utime(path, (when, when))

    def tasks_run(self, *args: str) -> list[str]:
        """Run tt, and return the names of the tasks that it ran."""
        result = CliRunner().invoke(app, list(args), env={"NO_COLOR": "1"})
        self.assertEqual(result.exit_code, 0, result.output)
        return [
            line.removeprefix("Running: ")
            for line in result.output.splitlines()
            if line.startswith("Running: ")
        ]


class TestTemplatesInWorkingDir(WorkingDirTestCase):
    def test_files_are_looked_for_where_the_task_runs(self):
        definitions = {
            "env": {"working_dir": "{{ env.TT_TEST_FOLDER }}"},
            "var": {"working_dir": "{{ var.folder }}"},
            "arg": {
                "working_dir": "{{ arg.folder }}",
                "args": [{"folder": {"default": "sub"}}],
            },
        }
        for name, definition in definitions.items():
            for outputs in ([], ["out.txt"]):
                with (
                    self.subTest(name=name, outputs=outputs),
                    patch.dict(os.environ, {"TT_TEST_FOLDER": "sub"}),
                ):
                    task = {
                        **definition,
                        "inputs": ["in.txt"],
                        "outputs": outputs,
                        "cmd": "echo made> out.txt",
                    }
                    self.write_recipe(
                        {"variables": {"folder": "sub"}, "tasks": {"main": task}}
                    )
                    self.write("sub/in.txt", "first")
                    self.assertEqual(self.tasks_run("main"), ["main"])
                    self.assertEqual(self.tasks_run("main"), [])
                    self.write("sub/in.txt", "second")
                    self.assertEqual(self.tasks_run("main"), ["main"])
                    (self.root / ".tasktree/state/tasktree.yaml.state").unlink()


class TestDependencyInAnotherFolder(WorkingDirTestCase):
    def test_a_change_to_what_is_inherited_is_noticed(self):
        made = {"inputs": ["in.txt"], "outputs": ["*.out"], "cmd": "echo made> a.out"}
        folders = [("sub", "."), (".", "sub"), ("sub", "other/deep"), ("sub", "sub")]
        for folder, dependents_folder in folders:
            for name, definition in {
                "outputs": made,
                "inputs, with no outputs": {"inputs": ["in.txt"], "cmd": "echo"},
            }.items():
                with self.subTest(
                    folder=folder, dependents_folder=dependents_folder, inherited=name
                ):
                    self.write_recipe(
                        {
                            "tasks": {
                                "first": {**definition, "working_dir": folder},
                                "main": {
                                    "deps": ["first"],
                                    "working_dir": dependents_folder,
                                    "cmd": "echo",
                                },
                            }
                        }
                    )
                    (self.root / dependents_folder).mkdir(parents=True, exist_ok=True)
                    self.write(f"{folder}/in.txt", "one")
                    self.assertEqual(self.tasks_run("main"), ["first", "main"])
                    self.assertEqual(self.tasks_run("main"), [])
                    self.write(f"{folder}/in.txt", "two")
                    self.assertEqual(self.tasks_run("main"), ["first", "main"])
                    (self.root / ".tasktree/state/tasktree.yaml.state").unlink()


if __name__ == "__main__":
    unittest.main()
