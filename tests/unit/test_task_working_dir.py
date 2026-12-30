"""Unit tests for the folder that a task runs in."""

import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from helpers.logging import logger_stub
from tasktree.executor import ExecutionError, Executor
from tasktree.parser import DockerImageRunner, HostRunner, NixRunner, Recipe, Task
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
            recipe, StateManager(self.root / ".tasktree-state", logger_stub), logger_stub, make_process_runner
        )

    def test_a_timestamp_is_the_same_as_in_the_command(self):
        stamp = "{{ tt.timestamp_unix }}"
        for runners_folder, tasks_folder in (("", stamp), (stamp, "")):
            with self.subTest(runners_folder=runners_folder, tasks_folder=tasks_folder):
                executor = self._executor(
                    Task(name="main", cmd=stamp, working_dir=tasks_folder, runner="r")
                )
                executor.recipe.runners["r"] = HostRunner(
                    name="r", working_dir=runners_folder
                )
                self._check_command_names_the_folder(executor)

    def _check_command_names_the_folder(self, executor: Executor) -> None:
        with (
            patch("tasktree.executor.datetime", _FastClock),
            patch.object(executor, "_check_is_a_folder"),
            patch.object(executor, "_run_command_as_script") as run,
        ):
            executor.execute_task("main", TaskOutputTypes.ALL)
        cmd, working_dir, *_ = run.call_args.args
        self.assertEqual(working_dir, self.root / cmd)

    def test_the_runners_folder_comes_before_the_tasks(self):
        elsewhere = (self.root / "elsewhere").resolve()
        for runners_folder, tasks_folder, expected in (
            ("", "", self.root),
            ("sub", "", self.root / "sub"),
            ("sub", "src", self.root / "sub" / "src"),
            ("sub", "..", self.root / "sub" / ".."),
            ("sub", str(elsewhere), elsewhere),
            (str(elsewhere), "src", elsewhere / "src"),
            ("{{ var.folder }}", "", self.root / "from-variable"),
        ):
            with self.subTest(runners_folder=runners_folder, tasks_folder=tasks_folder):
                task = Task(name="main", cmd="x", working_dir=tasks_folder, runner="r")
                executor = self._executor(task)
                executor.recipe.evaluated_variables = {"folder": "from-variable"}
                executor.recipe.runners["r"] = HostRunner(
                    name="r", working_dir=runners_folder
                )
                self.assertEqual(executor._host_working_dir(task), expected)

    def test_which_runners_have_a_folder_on_the_host(self):
        for runner, expected in (
            (HostRunner(name="r", working_dir="sub"), "sub"),
            (NixRunner(name="r", flake=".", working_dir="sub"), "sub"),
            # This one is a folder in the container
            (DockerImageRunner(name="r", image="x", working_dir="sub"), "."),
        ):
            for chosen_by in ("task", "default", "command line", "config file"):
                with self.subTest(runner=type(runner).__name__, chosen_by=chosen_by):
                    task = Task(name="main", cmd="x")
                    executor = self._executor(task)
                    executor.recipe.runners["r"] = runner
                    if chosen_by == "task":
                        task.runner = "r"
                    elif chosen_by == "default":
                        executor.recipe.default_runner = "r"
                    elif chosen_by == "command line":
                        executor.recipe.global_runner_override = "r"
                    with patch.object(
                        executor, "get_session_default_runner", return_value=runner
                    ):
                        folder = executor._host_working_dir(task)
                    self.assertEqual(folder, self.root / expected)

    def test_a_folder_that_a_task_cannot_run_in_is_named(self):
        (self.root / "file").write_text("x")
        host = HostRunner(name="r")
        docker = DockerImageRunner(name="r", image="x")
        for runner in (host, docker):
            for folder, problem in (
                ("gone", "does not exist"),
                ("file", "is not a folder"),
            ):
                with self.subTest(runner=type(runner).__name__, folder=folder):
                    executor = self._executor(
                        Task(name="main", cmd="x", working_dir=folder, runner="r")
                    )
                    executor.recipe.runners["r"] = runner
                    with self.assertRaises(ExecutionError) as raised:
                        executor.execute_task("main", TaskOutputTypes.ALL)
                    self.assertIn(
                        f"working directory '{self.root / folder}' {problem}",
                        str(raised.exception),
                    )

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
