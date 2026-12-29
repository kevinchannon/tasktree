"""Integration tests for templates that an argument's definition cannot use."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from typer.testing import CliRunner

from tasktree.cli import app

RECIPE = """
tasks:
  first:
    outputs: [{ made: first.txt }]
    cmd: echo first > first.txt
  build:
    deps: [first]
    inputs: [{ src: x.txt }]
    args:
      - other: { default: x.txt }
      - file: { %s }
    cmd: echo {{ arg.file }} > out.txt
  whole:
    deps: [build]
    cmd: echo whole
  part:
    deps: [{ build: { other: y.txt } }]
    cmd: echo part
  unrelated:
    cmd: echo unrelated > unrelated.txt
"""

NEED_A_RUNNING_TASK = ("arg.other", "self.inputs.src", "dep.first.outputs.made")


class ArgDefinitionTestCase(unittest.TestCase):
    def setUp(self):
        tmpdir = TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        self.root = Path(tmpdir.name)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)

    def run_tt(self, definition: str, *args: str):
        (self.root / "tasktree.yaml").write_text(RECIPE % definition)
        return CliRunner().invoke(app, list(args), env={"NO_COLOR": "1"})

    def assert_refused(self, name: str, definition: str, *args: str):
        result = self.run_tt(definition, *args)
        output = " ".join(result.output.split())
        self.assertEqual(result.exit_code, 1, output)
        self.assertIsInstance(result.exception, SystemExit, output)
        self.assertIn("'build'", output)
        self.assertIn("argument 'file'", output)
        self.assertIn(f"{name} cannot be used here", output)
        self.assertEqual(list(self.root.glob("*.txt")), [])


class TestChoices(ArgDefinitionTestCase):
    def test_a_template_that_needs_a_running_task_is_refused(self):
        for name in NEED_A_RUNNING_TASK:
            definition = 'choices: ["{{ %s }}", x.txt]' % name
            for args in (("build", "file=x.txt"), ("build",), ("whole",)):
                with self.subTest(name=name, args=args):
                    self.assert_refused(name, definition, *args)

    def test_it_does_not_stop_anything_else(self):
        definition = 'choices: ["{{ self.inputs.src }}"]'
        for args in (("unrelated",), ("--list",)):
            with self.subTest(args=args):
                result = self.run_tt(definition, *args)
                self.assertEqual(result.exit_code, 0, result.output)


class TestDefaults(ArgDefinitionTestCase):
    def test_a_template_that_needs_a_running_task_is_refused_when_it_is_used(self):
        for name in NEED_A_RUNNING_TASK:
            definition = 'default: "{{ %s }}"' % name
            for args in (("build",), ("whole",), ("part",)):
                with self.subTest(name=name, args=args):
                    self.assert_refused(name, definition, *args)

    def test_a_value_can_be_given_instead(self):
        result = self.run_tt('default: "{{ self.inputs.src }}"', "build", "file=mine")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual((self.root / "out.txt").read_text().strip(), "mine")

    def test_the_list_shows_it_as_written(self):
        result = self.run_tt('default: "{{ arg.other }}"', "--list")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("{{ arg.other }}", result.output)


if __name__ == "__main__":
    unittest.main()
