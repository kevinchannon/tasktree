"""Tests for state module."""

import os
import unittest
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from tasktree.state import (
    StateManager,
    TaskState,
    create_state_folder,
    state_file_path,
    take_over_old_state,
)
from helpers.logging import logger_stub


class TestStateFilePath(unittest.TestCase):
    """
    Test where each recipe's state is kept.
    """

    def setUp(self):
        temp_dir = TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.parent = Path(temp_dir.name).resolve()
        self.root = self.parent / "project"
        self.state_dir = self.root / ".tasktree" / "state"
        self.root.mkdir()

    def test_recipe_in_project_root(self):
        self.assertEqual(
            state_file_path(self.root / "tasktree.yaml", self.root),
            self.state_dir / "tasktree.yaml.state",
        )

    def test_recipe_in_subfolder_mirrors_its_path(self):
        self.assertEqual(
            state_file_path(self.root / "a" / "x.tasks", self.root),
            self.state_dir / "a" / "x.tasks.state",
        )

    def test_equivalent_paths_give_the_same_file(self):
        original_dir = Path.cwd()
        self.addCleanup(os.chdir, original_dir)
        (self.root / "sub").mkdir()
        os.chdir(self.root)

        expected = self.state_dir / "other.yaml.state"
        for recipe in ("other.yaml", "./other.yaml", "sub/../other.yaml"):
            with self.subTest(recipe=recipe):
                self.assertEqual(state_file_path(Path(recipe), Path.cwd()), expected)
        self.assertEqual(
            state_file_path(self.root / "other.yaml", Path(".")), expected
        )

    def test_recipes_outside_the_project_are_kept_apart(self):
        first = state_file_path(self.parent / "one" / "x.yaml", self.root)
        second = state_file_path(self.parent / "two" / "x.yaml", self.root)

        for path in (first, second):
            self.assertEqual(path.parent, self.state_dir / "outside")
            self.assertRegex(path.name, r"^[0-9a-f]{16}-x\.yaml\.state$")
        self.assertNotEqual(first, second)

    def test_equivalent_paths_outside_the_project_give_the_same_file(self):
        self.assertEqual(
            state_file_path(self.root / ".." / "x.yaml", self.root),
            state_file_path(self.parent / "x.yaml", self.root),
        )

    @unittest.skipIf(os.name == "nt", "creating symlinks needs privileges on Windows")
    def test_symlinked_recipe_is_kept_apart_from_its_target(self):
        for folder in ("a", "b"):
            (self.root / folder).mkdir()
        target = self.root / "a" / "x.yaml"
        target.touch()
        link = self.root / "b" / "x.yaml"
        link.symlink_to(target)

        self.assertEqual(
            state_file_path(link, self.root), self.state_dir / "b" / "x.yaml.state"
        )

    @unittest.skipIf(os.name == "nt", "creating symlinks needs privileges on Windows")
    def test_project_reached_through_a_symlink_gives_the_same_file(self):
        link = self.parent / "link"
        link.symlink_to(self.root, target_is_directory=True)

        self.assertEqual(
            state_file_path(link / "x.yaml", link),
            state_file_path(self.root / "x.yaml", self.root),
        )


class TestCreateStateFolder(unittest.TestCase):
    """
    Test creating the folder for state files.
    """

    def test_keeps_an_existing_gitignore(self):
        with TemporaryDirectory() as tmpdir:
            create_state_folder(Path(tmpdir))
            gitignore = Path(tmpdir) / ".tasktree" / "state" / ".gitignore"
            self.assertEqual(gitignore.read_text(), "*\n")

            gitignore.write_text("changed")
            create_state_folder(Path(tmpdir))
            self.assertEqual(gitignore.read_text(), "changed")


class TestTaskState(unittest.TestCase):
    """
    """

    def test_to_dict(self):
        """
        Test converting TaskState to dictionary.
        """
        state = TaskState(last_run=1234567890.0, input_state={"file.txt": 1234567880.0})
        data = state.to_dict()
        self.assertEqual(data["last_run"], 1234567890.0)
        self.assertEqual(data["input_state"], {"file.txt": 1234567880.0})

    def test_from_dict(self):
        """
        Test creating TaskState from dictionary.
        """
        data = {"last_run": 1234567890.0, "input_state": {"file.txt": 1234567880.0}}
        state = TaskState.from_dict(data)
        self.assertEqual(state.last_run, 1234567890.0)
        self.assertEqual(state.input_state, {"file.txt": 1234567880.0})

    def test_task_name_round_trips(self):
        """
        Test that task_name survives to_dict/from_dict.
        """
        state = TaskState(last_run=1234567890.0, task_name="build.compile")
        data = state.to_dict()
        self.assertEqual(data["task_name"], "build.compile")
        self.assertEqual(TaskState.from_dict(data).task_name, "build.compile")

    def test_from_dict_without_task_name_defaults_to_empty(self):
        """
        Test that legacy entries (no task_name) load with an empty name.
        """
        data = {"last_run": 1234567890.0}
        self.assertEqual(TaskState.from_dict(data).task_name, "")


class TestStateFileCreation(unittest.TestCase):
    """
    Test that the state file's folder does not have to exist beforehand.
    """

    def setUp(self):
        temp_dir = TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.state_path = Path(temp_dir.name) / "sub" / "x.yaml.state"

    def test_save_creates_the_folder(self):
        StateManager(self.state_path).save()
        self.assertEqual(self.state_path.read_text(), "{}")

    def test_ensure_file_exists_creates_it_and_keeps_its_contents(self):
        manager = StateManager(self.state_path)
        manager.ensure_file_exists()
        self.assertEqual(self.state_path.read_text(), "")

        self.state_path.write_text("{}")
        manager.ensure_file_exists()
        self.assertEqual(self.state_path.read_text(), "{}")


class TestTakeOverOldState(unittest.TestCase):
    """
    Test what happens to the state file of an older version.
    """

    def setUp(self):
        temp_dir = TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.root = Path(temp_dir.name)
        self.old = self.root / ".tasktree-state"
        self.new = self.root / ".tasktree" / "state" / "tasktree.yaml.state"

    def test_moves_it_to_a_recipe_without_state(self):
        self.old.write_text("old")
        take_over_old_state(self.root, self.new, logger_stub)
        self.assertEqual(self.new.read_text(), "old")
        self.assertFalse(self.old.exists())

    def test_leaves_it_when_the_recipe_has_state(self):
        self.old.write_text("old")
        self.new.parent.mkdir(parents=True)
        self.new.write_text("new")
        take_over_old_state(self.root, self.new, logger_stub)
        self.assertEqual(self.new.read_text(), "new")
        self.assertEqual(self.old.read_text(), "old")

    def test_does_nothing_without_one(self):
        take_over_old_state(self.root, self.new, logger_stub)
        self.assertFalse(self.new.exists())

    def test_carries_on_when_it_cannot_be_moved(self):
        self.old.write_text("old")
        with patch.object(Path, "replace", side_effect=OSError("busy")):
            take_over_old_state(self.root, self.new, logger_stub)
        self.assertFalse(self.new.exists())


class TestStateOwnership(unittest.TestCase):
    """
    Test who owns the state files and folders that are created.
    """

    def setUp(self):
        temp_dir = TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.root = Path(temp_dir.name)
        self.state_dir = self.root / ".tasktree" / "state"

    def create_state_as(self, uid: int, chown_error: OSError | None = None):
        with (
            patch("tasktree.state.os.geteuid", return_value=uid, create=True),
            patch(
                "tasktree.state.os.chown", side_effect=chown_error, create=True
            ) as chown,
        ):
            create_state_folder(self.root)
            StateManager(self.state_dir / "sub" / "x.yaml.state").save()
            StateManager(self.state_dir / "sub" / "x.yaml.state").save()
        return chown

    def test_root_gives_what_it_creates_to_the_owner_of_the_project(self):
        chown = self.create_state_as(0)

        owner = self.root.stat()
        self.assertEqual(
            [call.args for call in chown.call_args_list],
            [
                (path, owner.st_uid, owner.st_gid)
                for path in (
                    self.root / ".tasktree",
                    self.state_dir,
                    self.state_dir / ".gitignore",
                    self.state_dir / "sub",
                    self.state_dir / "sub" / "x.yaml.state",
                )
            ],
        )

    def test_other_users_keep_what_they_create(self):
        self.create_state_as(1000).assert_not_called()

    def test_state_is_saved_when_its_owner_cannot_be_changed(self):
        self.create_state_as(0, PermissionError())
        self.assertEqual(
            (self.state_dir / "sub" / "x.yaml.state").read_text(), "{}"
        )


class TestStateManager(unittest.TestCase):
    """
    """

    def test_save_and_load(self):
        """
        Test saving and loading state.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")

            # Set some state
            state = TaskState(
                last_run=1234567890.0, input_state={"file.txt": 1234567880.0}
            )
            state_manager.set("abc12345", state)
            state_manager.save()

            # Create new state manager and load
            new_state_manager = StateManager(project_root / ".tasktree-state")
            new_state_manager.load()
            loaded_state = new_state_manager.get("abc12345")

            self.assertIsNotNone(loaded_state)
            self.assertEqual(loaded_state.last_run, 1234567890.0)
            self.assertEqual(loaded_state.input_state, {"file.txt": 1234567880.0})

    def test_prune(self):
        """
        Test pruning stale state entries.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")

            # Set state for multiple tasks
            state_manager.set("abc12345", TaskState(last_run=1234567890.0))
            state_manager.set("abc12345__def67890", TaskState(last_run=1234567890.0))
            state_manager.set("xyz99999", TaskState(last_run=1234567890.0))

            # Prune - keep only abc12345
            state_manager.prune({"abc12345"})

            # Check that only abc12345 entries remain
            self.assertIsNotNone(state_manager.get("abc12345"))
            self.assertIsNotNone(
                state_manager.get("abc12345__def67890")
            )  # Should keep parameterized versions
            self.assertIsNone(state_manager.get("xyz99999"))  # Should be pruned

    def test_prune_name_aware(self):
        """
        Test the name-aware pruning rule.
        """
        with TemporaryDirectory() as tmpdir:
            state_manager = StateManager(Path(tmpdir) / ".tasktree-state")

            state_manager.set(
                "aaa11111", TaskState(last_run=1.0, task_name="deleted-task")
            )
            state_manager.set(
                "bbb22222", TaskState(last_run=1.0, task_name="sleeping-task")
            )
            state_manager.set(
                "ccc33333", TaskState(last_run=1.0, task_name="invoked-task")
            )
            state_manager.set(
                "ddd44444", TaskState(last_run=1.0, task_name="invoked-task")
            )
            state_manager.set("eee55555", TaskState(last_run=1.0))  # legacy, no name

            state_manager.prune(
                {"ccc33333"},
                defined_task_names={"sleeping-task", "invoked-task"},
                reachable_task_names={"invoked-task"},
            )

            # Task gone from the recipe: pruned
            self.assertIsNone(state_manager.get("aaa11111"))
            # Defined but not part of this run: kept despite unknown hash
            self.assertIsNotNone(state_manager.get("bbb22222"))
            # Part of this run with a current hash: kept
            self.assertIsNotNone(state_manager.get("ccc33333"))
            # Part of this run with a stale hash: pruned
            self.assertIsNone(state_manager.get("ddd44444"))
            # Legacy nameless entry: hash-only rule
            self.assertIsNone(state_manager.get("eee55555"))

    def test_clear(self):
        """
        Test clearing all state.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")

            # Set some state
            state_manager.set("abc12345", TaskState(last_run=1234567890.0))
            state_manager.clear()

            # Check that state is cleared
            self.assertIsNone(state_manager.get("abc12345"))


class TestStateErrors(unittest.TestCase):
    """
    Tests for state error conditions.
    """

    def test_state_corrupted_json(self):
        """
        Test StateManager handles corrupted JSON gracefully.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_file = project_root / ".tasktree-state"

            # Create a corrupted JSON file
            state_file.write_text("{ invalid json content }")

            # StateManager should handle this gracefully and start with empty state
            state_manager = StateManager(project_root / ".tasktree-state")
            state_manager.load()

            # Should have empty state (corrupted file ignored)
            self.assertIsNone(state_manager.get("any_key"))

            # Should be able to save new state
            state_manager.set("new_key", TaskState(last_run=1234567890.0))
            state_manager.save()

            # Should be able to load the new state
            state_manager2 = StateManager(project_root / ".tasktree-state")
            state_manager2.load()
            self.assertIsNotNone(state_manager2.get("new_key"))


class TestStateWrittenByAnOlderVersion(unittest.TestCase):
    """
    Entries written before task names were recorded carry no ``task_name``.
    They have to load, and they have to prune by the hash-only rule, or an
    upgrade either crashes on the old file or keeps its entries for ever
    (raised in the PR #212 review, which noted the round-trip was untested
    at this level).
    """

    def _manager_with_legacy_state(self, tmpdir: Path, cache_key: str):
        (tmpdir / ".tasktree-state").write_text(
            json.dumps({cache_key: {"last_run": 1.0, "input_state": {"a.txt": 2.0}}})
        )
        manager = StateManager(tmpdir / ".tasktree-state")
        manager.load()
        return manager

    def test_a_legacy_entry_loads_with_no_name(self):
        with TemporaryDirectory() as tmp:
            manager = self._manager_with_legacy_state(Path(tmp), "abc123")

            entry = manager.get("abc123")

            self.assertIsNotNone(entry)
            self.assertEqual(entry.task_name, "")
            self.assertEqual(entry.input_state, {"a.txt": 2.0})

    def test_a_legacy_entry_is_kept_when_its_hash_is_still_current(self):
        with TemporaryDirectory() as tmp:
            manager = self._manager_with_legacy_state(Path(tmp), "abc123")

            manager.prune({"abc123"}, defined_task_names={"build"},
                          reachable_task_names={"build"})

            self.assertIsNotNone(manager.get("abc123"))

    def test_a_legacy_entry_is_pruned_when_its_hash_is_gone(self):
        """
        The hash-only rule is all that can be applied: without a name there
        is no way to tell a renamed task from a stale hash.
        """
        with TemporaryDirectory() as tmp:
            manager = self._manager_with_legacy_state(Path(tmp), "abc123")

            manager.prune({"different"}, defined_task_names={"build"},
                          reachable_task_names={"build"})

            self.assertIsNone(manager.get("abc123"))


if __name__ == "__main__":
    unittest.main()
