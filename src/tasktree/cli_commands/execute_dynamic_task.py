"""Execute dynamic task command implementation."""

from __future__ import annotations

from functools import cache, partial
from pathlib import Path
from typing import Optional

import typer
from rich.markup import escape

from tasktree.cli_commands import get_action_success_string, get_action_failure_string
from tasktree.config import find_default_runner
from tasktree.config_fallback import run_uses_config_runner
from tasktree.executor import Executor
from tasktree.graph import (
    CycleError,
    TaskNotFoundError,
    resolve_execution_order,
    resolve_dependency_output_references,
)
from tasktree.logging import Logger
from tasktree.parser import LoadedRecipe, get_recipe, load_recipe, parse_task_args
from tasktree.process_runner import TaskOutputTypes, make_process_runner
from tasktree.state import (
    StateManager,
    create_state_folder,
    state_file_path,
    take_over_old_state,
)


def execute_dynamic_task(
    logger: Logger,
    args: list[str],
    force: bool = False,
    only: bool = False,
    runner: Optional[str] = None,
    interpreter: Optional[str] = None,
    tasks_file: Optional[str] = None,
    task_output: str | None = None,
    loaded: Optional[LoadedRecipe] = None,
) -> None:
    """
    Execute a task with its dependencies and handle argument parsing.

    Args:
    logger: Logger interface for output
    args: Task name followed by optional task arguments
    force: Force re-execution even if task is up-to-date
    only: Execute only the specified task, skip dependencies
    runner: Override runner for task execution
    interpreter: Override interpreter for all tasks
    tasks_file: Path to recipe file (optional)
    task_output: Control task subprocess output (all, out, err, on-err, none)
    loaded: The recipe already loaded from tasks_file, if the caller has it

    """
    if not args:
        return

    task_name = args[0]
    task_args = args[1:]

    loaded = loaded or load_recipe(logger, tasks_file)
    if loaded is None:
        logger.error(
            "[red]No recipe file found (tasktree.yaml, tasktree.yml, tt.yaml, or *.tasks)[/red]",
        )
        raise typer.Exit(1)

    # Kept, as reading a config file with a mistake in it prints a warning
    find_config_runner = cache(partial(find_default_runner, logger))
    uses_config_runner = run_uses_config_runner(
        loaded.merged.data, task_name, runner or "", interpreter or ""
    )

    # Pass task_name as root_task for lazy variable evaluation; task
    # invocation prunes the recipe to the reachable set, tolerating
    # defects in tasks this run doesn't touch
    recipe = get_recipe(
        logger,
        tasks_file,
        root_task=task_name,
        prune_unreachable=True,
        # Override names must survive pruning even when no task references them
        keep_runners=(runner,) if runner else (),
        keep_interpreters=(interpreter,) if interpreter else (),
        loaded=loaded,
        fallback_runner=find_config_runner(Path.cwd()) if uses_config_runner else None,
    )

    # Apply global runner override if provided
    if runner:
        # Validate that the runner exists
        if not recipe.get_runner(runner):
            logger.error(f"[red]Runner not found: {runner}[/red]")
            logger.info("\nAvailable runners:")
            for env_name in sorted(recipe.runners.keys()):
                logger.info(f"  - {env_name}")
            raise typer.Exit(1)
        recipe.global_runner_override = runner

    # Apply global interpreter override if provided (names an interpreter from
    # the recipe's 'interpreters' section).
    if interpreter:
        if interpreter not in recipe.interpreters:
            known = ", ".join(sorted(recipe.interpreters)) or "(none defined)"
            logger.error(
                f"[red]Unknown interpreter: {interpreter}. "
                f"Defined interpreters: {known}[/red]"
            )
            raise typer.Exit(1)
        recipe.global_interpreter_override = interpreter

    task = recipe.get_task(task_name)
    if task is None:
        logger.error(f"[red]Task not found: {task_name}[/red]")
        raise typer.Exit(1)

    try:
        args_dict = parse_task_args(logger, task.args, task_args)
    except ValueError as e:
        logger.error(f"[red]Error in task arguments: {e}[/red]")
        raise typer.Exit(1)

    create_state_folder(recipe.project_root)
    state_path = state_file_path(recipe.recipe_path, recipe.project_root)
    take_over_old_state(recipe.project_root, state_path, logger)
    state = StateManager(state_path, logger)
    state.load()
    executor = Executor(
        recipe, state, logger, make_process_runner, find_config_runner
    )

    # Resolve execution order to determine which tasks will actually run
    # This is important for correct state pruning after template substitution
    try:
        execution_order = resolve_execution_order(recipe, task_name, args_dict)
    except (ValueError, TaskNotFoundError, CycleError) as e:
        logger.error(f"[red]Error in dependencies: {escape(str(e))}[/red]")
        raise typer.Exit(1)

    try:
        # Resolve dependency output references in topological order
        # This substitutes {{ dep.*.outputs.* }} templates before execution
        resolve_dependency_output_references(
            recipe, execution_order, render_pattern=executor.render_pattern
        )
    except ValueError as e:
        logger.error(f"[red]Error in task template: {e}[/red]")
        raise typer.Exit(1)

    # Prune state based on tasks that will actually execute (with their specific arguments)
    # This ensures template-substituted dependencies are handled correctly
    # Through the executor, so pruning hashes tasks exactly as the freshness
    # check and the cache key do
    valid_hashes = {executor.task_hash(task) for task in recipe.tasks.values()}

    state.prune(
        valid_hashes,
        defined_task_names=recipe.defined_task_names,
        reachable_task_names={name for name, _ in execution_order},
    )
    state.save()
    try:
        executor.execute_task(
            task_name,
            TaskOutputTypes(task_output.lower()) if task_output is not None else None,
            args_dict,
            force=force,
            only=only,
        )
        logger.info(
            f"[green]{get_action_success_string()} Task '{task_name}' completed successfully[/green]",
        )
    except Exception as e:
        logger.error(
            f"[red]{get_action_failure_string()} Task '{task_name}' failed: {e}[/red]"
        )
        raise typer.Exit(1)
