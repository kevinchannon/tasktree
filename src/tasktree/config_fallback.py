"""
Which tasks fall back to the default runner that a config file can give.

This works on the merged recipe before it is built, as the answer decides which
variables the recipe has to keep. It has to agree with
Executor.resolve_environment, which picks each task's runner when it runs.
"""

from __future__ import annotations

from typing import Any

from tasktree.parser import CONTAINERISED_RUNNER_TYPE, NIX_RUNNER_TYPE
from tasktree.raw_merge import collect_reachable_task_names

__all__ = [
    "any_task_uses_config_runner",
    "falls_back_to_config_runner",
    "run_uses_config_runner",
]

# These have an interpreter of their own to fall back to
_TYPES_WITH_A_DEFAULT_INTERPRETER = (CONTAINERISED_RUNNER_TYPE, NIX_RUNNER_TYPE)


def run_uses_config_runner(
    data: dict[str, Any],
    root_task: str,
    runner_override: str = "",
    interpreter_override: str = "",
) -> bool:
    """
    Whether running a task needs a config file's runner, or just its
    interpreter, for the task itself or for anything it depends on.
    """
    tasks = _section(data, "tasks")
    if root_task not in tasks:
        return False
    reachable = collect_reachable_task_names(tasks, root_task)
    return any_task_uses_config_runner(
        {**data, "tasks": {k: v for k, v in tasks.items() if k in reachable}},
        runner_override,
        interpreter_override,
    )


def any_task_uses_config_runner(
    data: dict[str, Any], runner_override: str = "", interpreter_override: str = ""
) -> bool:
    """
    Whether any task needs a config file's runner, or just its interpreter.

    Args:
    data: The merged recipe, with only the tasks that matter
    runner_override: The runner that the CLI's --runner names, if any
    interpreter_override: The interpreter that --interpreter names, if any
    """
    return any(
        falls_back_to_config_runner(data, task, runner_override)
        or (
            not interpreter_override
            and _falls_back_to_config_interpreter(data, task, runner_override)
        )
        for task in _section(data, "tasks").values()
        if isinstance(task, dict)
    )


def falls_back_to_config_runner(
    data: dict[str, Any], task: dict[str, Any], runner_override: str = ""
) -> bool:
    """
    Whether a task runs in the runner that a config file gives.
    """
    if runner_override or _names_a_runner(task):
        return False
    if not _default_name(data, "runners"):
        return True
    # A task with its own interpreter does not run in a container that it did
    # not ask for
    in_container = _recipe_runner(data, task).get("type") == CONTAINERISED_RUNNER_TYPE
    return in_container and bool(task.get("interpreter"))


def _falls_back_to_config_interpreter(
    data: dict[str, Any], task: dict[str, Any], runner_override: str
) -> bool:
    """
    Whether a task that runs in one of the recipe's own runners takes its
    interpreter from a config file's runner.
    """
    if task.get("interpreter") or _default_name(data, "interpreters"):
        return False
    runner = _recipe_runner(data, task, runner_override)
    return (
        not runner.get("interpreter")
        and runner.get("type") not in _TYPES_WITH_A_DEFAULT_INTERPRETER
    )


def _names_a_runner(task: dict[str, Any]) -> bool:
    # An inline definition can be empty, and still counts
    return isinstance(task.get("runner"), dict) or bool(task.get("runner"))


def _recipe_runner(
    data: dict[str, Any], task: dict[str, Any], runner_override: str = ""
) -> dict[str, Any]:
    """
    The definition of the recipe's runner for a task, or {} if it has none.
    """
    runner = runner_override or (
        task["runner"] if _names_a_runner(task) else _default_name(data, "runners")
    )
    if isinstance(runner, str):
        runner = _section(data, "runners").get(runner)
    return runner if isinstance(runner, dict) else {}


def _default_name(data: dict[str, Any], section: str) -> str:
    name = _section(data, section).get("default")
    return name if isinstance(name, str) else ""


def _section(data: dict[str, Any], name: str) -> dict[str, Any]:
    section = data.get(name)
    return section if isinstance(section, dict) else {}
