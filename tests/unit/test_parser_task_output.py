"""Tests for parsing the task-level 'task_output' setting."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tasktree.parser import parse_recipe
from tasktree.process_runner import TaskOutputTypes


def _parse(task_output_line: str):
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "tasktree.yaml"
        path.write_text(f"tasks:\n  t:\n{task_output_line}    cmd: echo hi\n")
        return parse_recipe(path).tasks["t"]


class TestParseTaskOutput(unittest.TestCase):
    def test_each_documented_value_becomes_enum_member(self):
        for member in TaskOutputTypes:
            with self.subTest(value=member.value):
                task = _parse(f"    task_output: {member.value}\n")
                self.assertIs(task.task_output, member)

    def test_omitted_value_is_none(self):
        self.assertIsNone(_parse("").task_output)

    def test_invalid_value_raises(self):
        with self.assertRaises(ValueError) as ctx:
            _parse("    task_output: bogus\n")
        self.assertIn("invalid task_output", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
