"""Tests for telling the `tt` calls in a task's command that it was forced."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from helpers.logging import logger_stub
from tasktree.executor import Executor
from tasktree.parser import DockerImageRunner, Recipe, Task
from tasktree.process_runner import make_process_runner
from tasktree.state import StateManager


class ForceTestCase(unittest.TestCase):
    def setUp(self):
        tmpdir = TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        root = Path(tmpdir.name)
        for name in ("source.txt", "made.txt"):
            (root / name).touch()
        build = Task(
            name="build", cmd="true", inputs=["source.txt"], outputs=["made.txt"]
        )
        recipe = Recipe(
            project_root=root,
            recipe_path=root / "tasktree.yaml",
            tasks={"build": build},
            runners={},
            variables={},
        )
        self.executor = Executor(
            recipe, StateManager(root / ".tasktree-state"), logger_stub, make_process_runner
        )


class TestForcedByTheCallingTask(ForceTestCase):
    def runs_a_fresh_task(self, **flags) -> bool:
        with patch.object(self.executor, "_run_command_as_script"):
            self.executor.execute_task("build", None)
            return self.executor.execute_task("build", None, **flags)["build"].will_run

    def test_only_the_value_1_forces(self):
        for value, forced in (("1", True), ("", False), ("0", False)):
            with (
                self.subTest(value=value),
                patch.dict(os.environ, {"TT_FORCE": value}),
            ):
                self.assertEqual(self.runs_a_fresh_task(), forced)

    def test_the_reason_is_logged_only_when_the_variable_forces(self):
        for value, logged in (("1", True), ("0", False)):
            with (
                self.subTest(value=value),
                patch.dict(os.environ, {"TT_FORCE": value}),
                patch.object(self.executor.logger, "debug") as debug,
            ):
                self.runs_a_fresh_task(force=True)
                messages = " ".join(call.args[0] for call in debug.call_args_list)
                self.assertEqual("TT_FORCE=1" in messages, logged)

    def test_a_flag_forces_whatever_the_value(self):
        for flag in ("force", "only"):
            with self.subTest(flag=flag), patch.dict(os.environ, {"TT_FORCE": ""}):
                self.assertTrue(self.runs_a_fresh_task(**{flag: True}))


class TestHostEnvironment(ForceTestCase):
    def test_the_variable_is_set_only_when_forced(self):
        self.assertEqual(
            self.executor._prepare_env_with_exports(force=True)["TT_FORCE"], "1"
        )
        self.assertNotIn("TT_FORCE", self.executor._prepare_env_with_exports())

    def test_it_wins_over_the_runner_and_exported_arguments(self):
        env = self.executor._prepare_env_with_exports(
            exported_env_vars={"TT_FORCE": "0"},
            extra_env={"TT_FORCE": "0"},
            force=True,
        )
        self.assertEqual(env["TT_FORCE"], "1")


class TestContainerEnvironment(ForceTestCase):
    def container_env(self, force: bool, **settings) -> dict[str, str]:
        runner = DockerImageRunner(name="box", image="alpine", env_vars=settings)
        self.executor.recipe.runners["box"] = runner
        self.executor.recipe.tasks["build"].runner = "box"
        self.executor.docker_manager = Mock()
        self.executor.docker_manager.image_id.return_value = "id"
        self.executor._run_task(
            self.executor.recipe.tasks["build"], {}, Mock(), force=force
        )
        run = self.executor.docker_manager.run_in_container
        return run.call_args.kwargs["env"].env_vars

    def test_the_variable_is_set_only_when_forced(self):
        self.assertEqual(self.container_env(force=True)["TT_FORCE"], "1")
        self.assertNotIn("TT_FORCE", self.container_env(force=False))

    def test_it_wins_over_the_runner(self):
        env = self.container_env(force=True, TT_FORCE="0")
        self.assertEqual(env["TT_FORCE"], "1")


if __name__ == "__main__":
    unittest.main()
