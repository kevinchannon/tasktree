"""Integration tests for forcing the `tt` calls in a forced task's command."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from typer.testing import CliRunner

from tasktree.cli import app

RECIPE = """
tasks:
  dep:
    inputs: [source.txt]
    outputs: [dep.txt]
    cmd: |
      echo dep>> ran.log
      echo made> dep.txt
  inner_dep:
    inputs: [source.txt]
    outputs: [inner_dep.txt]
    cmd: |
      echo inner_dep>> ran.log
      echo made> inner_dep.txt
  inner:
    deps: [inner_dep]
    inputs: [source.txt]
    outputs: [inner.txt]
    cmd: |
      echo inner>> ran.log
      echo made> inner.txt
  middle:
    cmd: tt inner
  outer:
    deps: [dep]
    cmd: |
      echo outer>> ran.log
      tt inner
  outer_only:
    cmd: tt --only inner
  outer_twice_removed:
    cmd: tt middle
"""


class TestForceNestedCalls(unittest.TestCase):
    def setUp(self):
        tmpdir = TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        self.root = Path(tmpdir.name)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)
        (self.root / "tasktree.yaml").write_text(RECIPE)
        (self.root / "source.txt").touch()
        self.run_tt("dep")
        self.run_tt("inner")

    def run_tt(self, *args: str, env: dict[str, str] | None = None) -> list[str]:
        log = self.root / "ran.log"
        log.unlink(missing_ok=True)
        result = CliRunner().invoke(app, list(args), env={"NO_COLOR": "1", **(env or {})})
        self.assertEqual(result.exit_code, 0, result.output)
        return log.read_text().split() if log.exists() else []

    def test_a_nested_call_skips_fresh_tasks_when_nothing_is_forced(self):
        self.assertEqual(self.run_tt("outer"), ["outer"])

    def test_force_reaches_nested_calls_and_their_dependencies(self):
        self.assertEqual(
            self.run_tt("--force", "outer"), ["dep", "outer", "inner_dep", "inner"]
        )

    def test_only_stops_the_dependencies_of_the_named_task_alone(self):
        for flags in (["--only"], ["--force", "--only"]):
            with self.subTest(flags=flags):
                self.assertEqual(
                    self.run_tt(*flags, "outer"), ["outer", "inner_dep", "inner"]
                )

    def test_a_nested_only_still_skips_dependencies(self):
        self.assertEqual(self.run_tt("--force", "outer_only"), ["inner"])

    def test_force_reaches_calls_made_by_nested_calls(self):
        self.assertEqual(
            self.run_tt("--force", "outer_twice_removed"), ["inner_dep", "inner"]
        )

    def test_the_variable_is_not_a_flag_given_with_an_import_label(self):
        (self.root / "main.yaml").write_text(
            "imports: [{ file: tasktree.yaml, as: lib }]\n"
        )
        self.assertEqual(
            self.run_tt("--tasks", "main.yaml", "lib", env={"TT_FORCE": "1"}), []
        )


if __name__ == "__main__":
    unittest.main()
