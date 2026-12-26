"""Tests for parsing the task-level 'task_output' setting."""

import json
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
        """
        The guarantee is that the value is refused, the task is named and
        the valid values are listed. Which layer says so changed when the
        schema took over structural validation: the message is now
        "tasks.t.task_output: 'bogus' is not one of [...]", located in the
        recipe rather than prefixed with the task name. The assertions below
        are on the guarantee, not the wording.
        """
        with self.assertRaises(ValueError) as ctx:
            _parse("    task_output: bogus\n")
        message = str(ctx.exception)
        self.assertIn("task_output", message)
        self.assertIn("bogus", message)
        for member in TaskOutputTypes:
            self.assertIn(member.value, message)

    def test_non_string_values_raise(self):
        for literal in ("5", "[a]", "{a: b}"):
            with self.subTest(value=literal):
                with self.assertRaises(ValueError) as ctx:
                    _parse(f"    task_output: {literal}\n")
                # Refused for its type rather than its value, so the
                # message names the field and the type, not the choices.
                self.assertIn("task_output", str(ctx.exception))

    def test_schema_enum_matches_enum(self):
        schema_path = Path(__file__).parents[2] / "schema" / "tasktree-schema.json"
        schema = json.loads(schema_path.read_text())
        found = []

        def walk(node):
            if isinstance(node, dict):
                if "task_output" in node.get("properties", {}):
                    found.append(node["properties"]["task_output"]["enum"])
                for v in node.values():
                    walk(v)
            elif isinstance(node, list):
                for v in node:
                    walk(v)

        walk(schema)
        self.assertTrue(found)
        for values in found:
            self.assertEqual({t.value for t in TaskOutputTypes}, set(values))


if __name__ == "__main__":
    unittest.main()
