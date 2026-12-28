"""Unit tests for the folder that a task runs in."""

import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from helpers.logging import logger_stub
from tasktree.executor import Executor
from tasktree.parser import DockerImageRunner, Recipe, Task
from tasktree.process_runner import TaskOutputTypes, make_process_runner
from tasktree.state import StateManager


class _FastClock(datetime):
    """A clock that is an hour later each time it is read."""

    reads = 0

    @classmethod
    def now(cls, tz=None):
        cls.reads += 1
        return datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(hours=cls.reads)


class TestTaskWorkingDir(unittest.TestCase):
    def setUp(self):
        tmpdir = TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        self.root = Path(tmpdir.name)

    def _executor(self, *tasks: Task) -> Executor:
        recipe = Recipe(
            tasks={task.name: task for task in tasks},
            project_root=self.root,
            recipe_path=self.root / "tasktree.yaml",
        )
        return Executor(
            recipe, StateManager(self.root, logger_stub), logger_stub, make_process_runner
        )

    def test_a_timestamp_is_the_same_as_in_the_command(self):
        stamp = "{{ tt.timestamp_unix }}"
        executor = self._executor(Task(name="main", cmd=stamp, working_dir=stamp))
        with (
            patch("tasktree.executor.datetime", _FastClock),
            patch.object(executor, "_run_command_as_script") as run,
        ):
            executor.execute_task("main", TaskOutputTypes.ALL)
        cmd, working_dir, *_ = run.call_args.args
        self.assertEqual(working_dir, self.root / cmd)

    def test_docker_runs_from_the_project_only_if_the_folder_is_the_containers(self):
        (self.root / "here").mkdir()
        executor = self._executor()
        for runners_folder, folder, expected in (
            ("/work", "here", "here"),
            ("/work", "missing", "."),
            ("", "here", "here"),
            # Running docker from it fails, which reports the mistake
            ("", "missing", "missing"),
        ):
            with self.subTest(runners_folder=runners_folder, folder=folder):
                runner = DockerImageRunner(
                    name="r", image="x", working_dir=runners_folder
                )
                self.assertEqual(
                    executor._folder_to_run_docker_from(runner, self.root / folder),
                    self.root / expected,
                )


if __name__ == "__main__":
    unittest.main()
