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
                    (self.root / ".tasktree-state").unlink()


if __name__ == "__main__":
    unittest.main()
