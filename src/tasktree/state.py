"""State file management and pruning."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Set

from tasktree.logging import Logger

STATE_DIR = Path(".tasktree") / "state"
# Where versions up to 1.5.0 kept the state of every recipe in a project
OLD_STATE_FILE = ".tasktree-state"


def state_file_path(recipe_path: Path, project_root: Path) -> Path:
    """
    The file that holds a recipe's state.

    It mirrors the recipe's path in the project, so that recipes with the same
    name in different folders do not share state.

    Args:
    recipe_path: The recipe file, relative to the current folder or absolute
    project_root: Root directory of the project

    Returns:
    Absolute path of the state file, which may not exist yet
    """
    # Only the folder is resolved: a recipe that is a symlink has the
    # {{ tt.recipe_dir }} of the link, so it needs state separate from its target's
    recipe = recipe_path.parent.resolve() / recipe_path.name
    root = project_root.resolve()

    if recipe.is_relative_to(root):
        mirrored = recipe.relative_to(root)
    else:
        mirrored = _path_for_recipe_outside_project(recipe)

    # The suffix keeps an input such as **/*.yaml from matching the state file,
    # which changes on every run
    return root / STATE_DIR / mirrored.with_name(f"{mirrored.name}.state")


def create_state_folder(project_root: Path) -> None:
    """
    Create the folder for state files, which git ignores without the user
    having to ask it to.
    """
    state_dir = project_root / STATE_DIR
    _create_folder(state_dir)
    gitignore = state_dir / ".gitignore"
    if not gitignore.exists():
        gitignore.write_text("*\n", encoding="utf-8")
        _give_to_owner_of_folder(gitignore)


def take_over_old_state(project_root: Path, state_path: Path, logger: Logger) -> None:
    """
    Make the state an older version left the state of a recipe that has none.

    The old file is moved, not copied: it does not say which recipe its entries
    came from, so a second recipe must not take them over too.

    Args:
    project_root: Root directory of the project
    state_path: The recipe's state file, as given by state_file_path
    logger: Logger for diagnostic output
    """
    old_state_path = project_root / OLD_STATE_FILE
    if state_path.exists() or not old_state_path.is_file():
        return
    _create_folder(state_path.parent)
    try:
        old_state_path.replace(state_path)
    except OSError as e:
        # Such as when it is mounted into a container by itself. Without it,
        # tasks run again, which is always safe
        logger.debug(f"Cannot take over '{old_state_path}': {e}")
    else:
        logger.debug(f"Moved '{old_state_path}' to '{state_path}'")


def _create_folder(folder: Path) -> None:
    """
    Create a folder, and any it is in, for whoever owns the one it goes in.
    """
    if folder.exists():
        return
    _create_folder(folder.parent)
    folder.mkdir(exist_ok=True)
    _give_to_owner_of_folder(folder)


def _give_to_owner_of_folder(path: Path) -> None:
    """
    Give something root has just created to the owner of the folder it is in.

    A container that runs as root would otherwise leave state in the project
    that the user cannot write to.
    """
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        return
    owner = path.parent.stat()
    try:
        os.chown(path, owner.st_uid, owner.st_gid)
    except OSError:
        # Some filesystems do not allow it, and the task can still run
        pass


def _path_for_recipe_outside_project(recipe: Path) -> Path:
    """
    A path for a recipe that has no place in the project to mirror.
    """
    folder_hash = hashlib.sha256(recipe.parent.as_posix().encode()).hexdigest()[:16]
    return Path("outside") / f"{folder_hash}-{recipe.name}"


@dataclass
class TaskState:
    """
    State for a single task execution.
    """

    last_run: float
    input_state: dict[str, float | str] = field(default_factory=dict)
    output_state: dict[str, float] = field(default_factory=dict)
    # Which task this entry belongs to. Lets pruning distinguish a stale
    # entry (task changed/deleted) from the entry of a task that simply
    # wasn't part of this run. Empty for entries written by older versions.
    task_name: str = ""

    def to_dict(self) -> dict[str, Any]:
        """
        Convert to dictionary for JSON serialization.
        """
        return {
            "last_run": self.last_run,
            "input_state": self.input_state,
            "output_state": self.output_state,
            "task_name": self.task_name,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TaskState":
        """
        Create from dictionary loaded from JSON.
        """
        return cls(
            last_run=data["last_run"],
            input_state=data.get("input_state", {}),
            output_state=data.get("output_state", {}),
            task_name=data.get("task_name", ""),
        )


class StateManager:
    """
    Manages a recipe's state file.
    """

    def __init__(self, state_path: Path, logger: Optional[Logger] = None):
        """
        Initialize state manager.

        Args:
        state_path: The recipe's state file, as given by state_file_path
        logger: Optional logger for diagnostic output
        """
        self.logger = logger
        self.state_path = state_path

        self._state: dict[str, TaskState] = {}
        self._loaded = False

    def load(self) -> None:
        """
        Load state from file if it exists.
        """
        if self.state_path.exists():
            if self.logger:
                self.logger.trace(f"Loading state from '{self.state_path}'")
            try:
                with open(self.state_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    self._state = {
                        key: TaskState.from_dict(value) for key, value in data.items()
                    }
                if self.logger:
                    self.logger.trace(f"Loaded {len(self._state)} task state(s)")
            except (json.JSONDecodeError, KeyError):
                # If state file is corrupted, start fresh
                if self.logger:
                    self.logger.trace(f"State file corrupted, starting fresh")
                self._state = {}
        else:
            if self.logger:
                self.logger.trace(f"No state file found at '{self.state_path}'")
        self._loaded = True

    def save(self) -> None:
        """
        Save state to file.
        """
        if self.logger:
            self.logger.trace(f"Saving state to '{self.state_path}' ({len(self._state)} task state(s))")
        data = {key: value.to_dict() for key, value in self._state.items()}
        self.ensure_file_exists()
        with open(self.state_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)

    def ensure_file_exists(self) -> None:
        """
        Create an empty state file if there is none.
        """
        if self.state_path.exists():
            return
        _create_folder(self.state_path.parent)
        self.state_path.touch()
        _give_to_owner_of_folder(self.state_path)

    def get(self, cache_key: str) -> TaskState | None:
        """
        Get state for a task.

        Args:
        cache_key: Cache key (task_hash or task_hash__args_hash)

        Returns:
        TaskState if found, None otherwise
        """
        if not self._loaded:
            self.load()
        return self._state.get(cache_key)

    def set(self, cache_key: str, state: TaskState) -> None:
        """
        Set state for a task.

        Args:
        cache_key: Cache key (task_hash or task_hash__args_hash)
        state: TaskState to store
        """
        if not self._loaded:
            self.load()
        self._state[cache_key] = state

    def prune(
        self,
        valid_task_hashes: Set[str],
        defined_task_names: Set[str] | None = None,
        reachable_task_names: Set[str] | None = None,
    ) -> None:
        """
        Remove state entries for tasks that no longer exist.

        When task names are provided, pruning is name-aware: an entry is
        removed if its task is gone from the recipe, or if the task is part
        of this run (reachable) and the stored hash no longer matches any
        current one. Entries for defined-but-not-invoked tasks are kept -
        their hashes cannot be recomputed without evaluating their
        variables, which lazy evaluation deliberately avoids. Entries
        written by older versions carry no name and fall back to the
        hash-only rule.

        Args:
        valid_task_hashes: Valid task hashes for the tasks in this run
        defined_task_names: All task names defined in the recipe
        reachable_task_names: Task names participating in this run
        """
        if not self._loaded:
            self.load()

        # Find keys to remove
        keys_to_remove = []
        for cache_key, entry in self._state.items():
            # Extract task hash (before __ if present)
            task_hash = cache_key.split("__")[0]
            if entry.task_name and defined_task_names is not None:
                if entry.task_name not in defined_task_names:
                    keys_to_remove.append(cache_key)
                elif (
                    reachable_task_names is not None
                    and entry.task_name in reachable_task_names
                    and task_hash not in valid_task_hashes
                ):
                    keys_to_remove.append(cache_key)
            elif task_hash not in valid_task_hashes:
                keys_to_remove.append(cache_key)

        if self.logger:
            if keys_to_remove:
                self.logger.trace(f"Pruning {len(keys_to_remove)} stale state entry(ies): {', '.join(keys_to_remove[:5])}{'...' if len(keys_to_remove) > 5 else ''}")
            else:
                self.logger.trace("No stale state entries to prune")

        # Remove stale entries
        for key in keys_to_remove:
            del self._state[key]

    def clear(self) -> None:
        """
        Clear all state (useful for testing).
        """
        self._state = {}
        self._loaded = True

    def get_hash(self) -> str | None:
        """
        Get the hash of the state file contents.

        Returns:
        SHA256 hash of file contents, or None if file doesn't exist
        """
        if not self.state_path.exists():
            return None

        with open(self.state_path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()


class UnsavedState(StateManager):
    """
    State that is forgotten when the command ends, for running something that
    must leave no state file behind.

    Every method of StateManager that uses its file has to be replaced here.
    """

    def __init__(self, logger: Optional[Logger] = None):
        # Nothing is read from or written to this path
        super().__init__(Path(os.devnull), logger)

    def load(self) -> None:
        self._loaded = True

    def save(self) -> None:
        pass

    def ensure_file_exists(self) -> None:
        pass

    def get_hash(self) -> str | None:
        return None
