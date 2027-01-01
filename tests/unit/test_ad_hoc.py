"""Unit tests for reading ad hoc scripts."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tasktree.ad_hoc import load_script
from tasktree.state import TaskState, UnsavedState


class TestLoadScript(unittest.TestCase):
    """
    Test reading a script as a recipe.
    """

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.script = Path(folder.name) / "do-thing"

    def test_is_a_recipe_with_one_task(self):
        """
        Test that the task has the script's name and fields.
        """
        self.script.write_text("#!/usr/bin/env -S tt -a\ndesc: Do it\ncmd: echo\n")

        loaded = load_script(self.script)

        self.assertEqual(
            loaded.merged.data, {"tasks": {"do-thing": {"desc": "Do it", "cmd": "echo"}}}
        )
        self.assertEqual(loaded.path, self.script.resolve())
        self.assertEqual(loaded.project_root, Path.cwd())

    def test_names_every_field_that_is_refused(self):
        """
        Test two at once.
        """
        self.script.write_text("cmd: echo\ndeps: [a]\ninputs: [b]\n")

        with self.assertRaisesRegex(ValueError, "cannot have 'deps', 'inputs'"):
            load_script(self.script)

    def test_refuses_a_file_that_is_not_text(self):
        """
        Test bytes that are not UTF-8.
        """
        self.script.write_bytes(b"\xff\xfe\x00")

        with self.assertRaisesRegex(ValueError, "Cannot read the script"):
            load_script(self.script)


class TestUnsavedState(unittest.TestCase):
    """
    Test state that is not kept.
    """

    def test_is_remembered_but_not_written(self):
        """
        Test that it has no file, even after it is saved.
        """
        state = UnsavedState()
        entry = TaskState(last_run=1.0, input_state={})

        state.ensure_file_exists()
        state.set("key", entry)
        state.save()
        state.load()

        self.assertIs(state.get("key"), entry)
        self.assertIsNone(state.get_hash())
        self.assertIsNone(UnsavedState().get("key"))


if __name__ == "__main__":
    unittest.main()
