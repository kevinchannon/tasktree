"""
Tests for deciding whether a run needs the runner from a config file.
"""

import copy
import itertools
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from helpers.logging import logger_stub
from tasktree.config_fallback import any_task_uses_config_runner, run_uses_config_runner
from tasktree.executor import Executor
from tasktree.parser import HostRunner, Interpreter, parse_recipe
from tasktree.process_runner import make_process_runner
from tasktree.state import StateManager

CONTAINER = {"type": "containerised", "engine": "docker", "image": "alpine"}
RUNNERS = {
    "bare": {"working_dir": "."},
    "with_shell": {"interpreter": "bash"},
    "container": CONTAINER,
    "nix": {"type": "nix", "flake": "."},
}


def recipe_data(task=None, default_runner=None, default_interpreter=None) -> dict:
    runners = copy.deepcopy(RUNNERS)
    interpreters = {"py": "python3"}
    if default_runner:
        runners["default"] = default_runner
    if default_interpreter:
        interpreters["default"] = default_interpreter
    return {
        "runners": runners,
        "interpreters": interpreters,
        "tasks": {"t": {"cmd": "echo hi", **(task or {})}},
    }


class TestAnyTaskUsesConfigRunner(unittest.TestCase):
    def test_a_task_without_a_runner_does(self):
        self.assertTrue(any_task_uses_config_runner(recipe_data()))

    def test_a_task_with_a_runner_does_not(self):
        data = recipe_data({"runner": "with_shell"})
        self.assertFalse(any_task_uses_config_runner(data))

    def test_a_recipe_default_replaces_it(self):
        data = recipe_data(default_runner="with_shell")
        self.assertFalse(any_task_uses_config_runner(data))

    def test_the_cli_runner_replaces_it(self):
        self.assertFalse(
            any_task_uses_config_runner(recipe_data(), runner_override="with_shell")
        )

    def test_the_cli_interpreter_does_not_replace_the_runner(self):
        self.assertTrue(
            any_task_uses_config_runner(recipe_data(), interpreter_override="py")
        )

    def test_a_task_interpreter_bypasses_a_default_container(self):
        data = recipe_data({"interpreter": "py"}, default_runner="container")
        self.assertTrue(any_task_uses_config_runner(data))

    def test_a_host_runner_without_an_interpreter_takes_its_interpreter(self):
        data = recipe_data({"runner": "bare"})
        self.assertTrue(any_task_uses_config_runner(data))
        self.assertFalse(any_task_uses_config_runner(data, interpreter_override="py"))

    def test_one_task_of_several_is_enough(self):
        data = recipe_data({"runner": "with_shell"})
        data["tasks"]["other"] = {"cmd": "echo hi"}
        self.assertTrue(any_task_uses_config_runner(data))

    def test_a_recipe_without_tasks_does_not(self):
        self.assertFalse(any_task_uses_config_runner({"tasks": None}))

    def test_a_task_that_is_not_a_mapping_does_not(self):
        self.assertFalse(any_task_uses_config_runner({"tasks": {"t": "echo hi"}}))


class TestRunUsesConfigRunner(unittest.TestCase):
    DATA = {
        "runners": {"own": {"interpreter": "bash"}},
        "tasks": {
            "alone": {"runner": "own", "cmd": "echo hi"},
            "with_dep": {"runner": "own", "deps": ["plain"], "cmd": "echo hi"},
            "plain": {"cmd": "echo hi"},
        },
    }

    def test_only_the_tasks_that_run_count(self):
        self.assertFalse(run_uses_config_runner(self.DATA, "alone"))
        self.assertTrue(run_uses_config_runner(self.DATA, "with_dep"))

    def test_the_overrides_count(self):
        self.assertFalse(run_uses_config_runner(self.DATA, "plain", "own"))

    def test_a_task_that_is_not_in_the_recipe_does_not(self):
        self.assertFalse(run_uses_config_runner(self.DATA, "missing"))
        self.assertFalse(run_uses_config_runner({"tasks": None}, "missing"))


class TestAgreesWithTheExecutor(unittest.TestCase):
    """
    The executor picks the runner when a task runs, so its answer is the right
    one. This compares the two for every way of choosing one.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / "flake.nix").write_text("{}", encoding="utf-8")

    def executor_uses_config_runner(
        self, data: dict, runner_override: str, interpreter_override: str
    ) -> bool:
        path = self.root / "tasktree.yaml"
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
        recipe = parse_recipe(path)
        recipe.global_runner_override = runner_override
        recipe.global_interpreter_override = interpreter_override
        config_runner = HostRunner(name="default", interpreter=Interpreter(cmd="zsh"))
        executor = Executor(
            recipe, StateManager(self.root / "state"), logger_stub, make_process_runner
        )
        with patch.object(
            executor, "get_session_default_runner", return_value=config_runner
        ):
            resolved = executor.resolve_environment(recipe.tasks["t"])
        return (
            resolved.runner is config_runner
            or resolved.interpreter is config_runner.interpreter
        )

    def test_for_every_combination(self):
        task_runners = [None, *RUNNERS, {}, {"interpreter": "bash"}, CONTAINER]
        task_interpreters = [None, "py", {"cmd": "ruby"}]
        default_runners = [None, *RUNNERS]
        default_interpreters = [None, "py"]
        runner_overrides = ["", *RUNNERS]
        interpreter_overrides = ["", "py"]

        for combination in itertools.product(
            task_runners,
            task_interpreters,
            default_runners,
            default_interpreters,
            runner_overrides,
            interpreter_overrides,
        ):
            runner, interpreter, default_runner, default_interpreter, *overrides = (
                combination
            )
            task = {"runner": runner, "interpreter": interpreter}
            data = recipe_data(
                {k: v for k, v in task.items() if v is not None},
                default_runner,
                default_interpreter,
            )
            with self.subTest(combination=combination):
                self.assertEqual(
                    any_task_uses_config_runner(data, *overrides),
                    self.executor_uses_config_runner(data, *overrides),
                )


if __name__ == "__main__":
    unittest.main()
