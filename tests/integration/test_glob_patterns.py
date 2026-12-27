"""Integration tests for glob patterns in a task's inputs and outputs."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from typer.testing import CliRunner

from tasktree.cli import app

RECIPE = """\
tasks:
  build:
    inputs: ["src/**"]
    outputs: ["out/**/*.log"]
    cmd: python -c "import pathlib, uuid; p = pathlib.Path('out/a/b'); p.mkdir(parents=True, exist_ok=True); (p / 'run.log').write_text(uuid.uuid4().hex)"
"""


class TestRecursivePatterns(unittest.TestCase):
    """
    Test that files at any depth decide whether a task runs.
    """

    def setUp(self):
        self._tmpdir = TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        self.root = Path(self._tmpdir.name)
        (self.root / "src" / "x" / "y").mkdir(parents=True)
        (self.root / "src" / "x" / "y" / "deep.c").write_text("1")
        (self.root / "tasktree.yaml").write_text(RECIPE)
        os.chdir(self.root)

    def _build(self) -> str:
        """Run the task, and return what the run that made its output wrote."""
        result = CliRunner().invoke(app, ["build"], env={"NO_COLOR": "1"})
        self.assertEqual(result.exit_code, 0, result.output)
        return (self.root / "out" / "a" / "b" / "run.log").read_text()

    def test_unchanged_files_do_not_rerun_the_task(self):
        self.assertEqual(self._build(), self._build())

    def test_an_input_named_like_a_pattern_does_not_rerun_the_task(self):
        (self.root / "src" / "x[1].c").write_text("1")
        self.assertEqual(self._build(), self._build())

    def test_an_output_named_like_a_pattern_does_not_rerun_the_task(self):
        (self.root / "out").mkdir()
        (self.root / "out" / "x[1].log").write_text("1")
        self.assertEqual(self._build(), self._build())

    def test_narrowing_the_inputs_does_not_rerun_the_task(self):
        """A file that a pattern no longer finds has not been deleted."""
        first = self._build()
        (self.root / "tasktree.yaml").write_text(RECIPE.replace("src/**", "src/*/y/*"))
        (self.root / "src" / "x" / "other.c").write_text("not an input any more")

        self.assertEqual(self._build(), first)

    def test_a_deleted_input_reruns_the_task(self):
        (self.root / "src" / "x[1].c").write_text("1")
        first = self._build()
        (self.root / "src" / "x[1].c").unlink()

        self.assertNotEqual(self._build(), first)

    def test_a_deep_input_reruns_the_task(self):
        first = self._build()
        deep = self.root / "src" / "x" / "y" / "deep.c"
        later = deep.stat().st_mtime + 10
        os.utime(deep, (later, later))

        self.assertNotEqual(self._build(), first)

    def test_a_new_deep_input_reruns_the_task(self):
        first = self._build()
        (self.root / "src" / "x" / "new.c").write_text("2")

        self.assertNotEqual(self._build(), first)

    def test_a_deleted_deep_output_reruns_the_task(self):
        first = self._build()
        (self.root / "out" / "a" / "b" / "run.log").unlink()

        self.assertNotEqual(self._build(), first)


class TestBracePatterns(unittest.TestCase):
    """
    Test that each alternative in braces counts as a pattern of its own.
    """

    RECIPE = """\
tasks:
  build:
    inputs:
      - "src/*.{c,h}"
      - named: "{docs,notes/{x,y}}/*.md"
    outputs: ["out/{a,b}.txt"]
    cmd: python make.py

  after:
    deps: [build]
    outputs: [after.txt]
    cmd: python after.py
"""
    MAKE = """\
import pathlib, uuid
pathlib.Path("out").mkdir(exist_ok=True)
for name in "ab":
    pathlib.Path(f"out/{name}.txt").write_text(uuid.uuid4().hex)
"""
    AFTER = """\
import pathlib, uuid
pathlib.Path("after.txt").write_text(uuid.uuid4().hex)
"""

    def setUp(self):
        self._tmpdir = TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        self.root = Path(self._tmpdir.name)
        for name in ("src/a.c", "src/a.h", "src/a.o", "docs/a.md", "notes/y/b.md"):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(name)
        (self.root / "make.py").write_text(self.MAKE)
        (self.root / "after.py").write_text(self.AFTER)
        (self.root / "tasktree.yaml").write_text(self.RECIPE)
        os.chdir(self.root)

    def _run(self, task: str, made: str) -> str:
        """Run a task, and return what the run that made this file wrote in it."""
        result = CliRunner().invoke(app, [task], env={"NO_COLOR": "1"})
        self.assertEqual(result.exit_code, 0, result.output)
        return (self.root / made).read_text()

    def _touch(self, name: str) -> None:
        later = (self.root / name).stat().st_mtime + 10
        os.utime(self.root / name, (later, later))

    def test_a_change_to_any_alternative_reruns_the_task(self):
        for name in ("src/a.c", "src/a.h", "docs/a.md", "notes/y/b.md"):
            with self.subTest(name=name):
                before = self._run("build", "out/a.txt")
                self._touch(name)
                self.assertNotEqual(self._run("build", "out/a.txt"), before)

    def test_a_change_to_another_file_does_not(self):
        before = self._run("build", "out/a.txt")
        self._touch("src/a.o")
        self.assertEqual(self._run("build", "out/a.txt"), before)

    def test_every_alternative_must_exist_in_outputs(self):
        """Even for a task that never made one of them."""
        (self.root / "make.py").write_text(self.MAKE.replace('"ab"', '"a"'))
        before = self._run("build", "out/a.txt")
        self.assertNotEqual(self._run("build", "out/a.txt"), before)

    def test_a_dependency_passes_its_alternatives_on(self):
        before = self._run("after", "after.txt")
        self.assertEqual(self._run("after", "after.txt"), before)
        self._touch("out/b.txt")
        self.assertNotEqual(self._run("after", "after.txt"), before)


if __name__ == "__main__":
    unittest.main()
