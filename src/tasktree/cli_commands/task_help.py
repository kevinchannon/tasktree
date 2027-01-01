"""Show how to run one task, for ``tt <task> --help``."""

from __future__ import annotations

from typing import Optional

import typer
from rich.markup import escape
from rich.table import Table

from tasktree.cli_commands.unresolved import marked
from tasktree.logging import Logger
from tasktree.parser import (
    ArgSpec,
    Recipe,
    Task,
    asks_for_help,
    get_recipe,
    may_ask_for_help,
    parse_arg_spec,
)


def shows_help_instead_of_running(
    logger: Logger, args: list[str], tasks_file: Optional[str] = None
) -> bool:
    """
    Show the help of a task, if that is what the command line asks for.

    Args:
    logger: Logger interface for output
    args: The task's name, and what was typed after it
    tasks_file: Path to recipe file (optional)

    Returns:
    True if that was done, False if the task is to run

    Raises:
    typer.Exit: If the task's arguments are not valid
    """
    task_name, words = args[0], args[1:]
    if not may_ask_for_help(words):
        return False

    # Loaded again by a run, as building the recipe leaves out what is not shown
    recipe = get_recipe(
        logger,
        tasks_file,
        root_task=task_name,
        prune_unreachable=True,
        for_display=True,
    )
    if recipe is None:
        return False

    task = recipe.get_task(task_name)
    specs = _arguments_or_exit(logger, recipe, task)
    if not asks_for_help(specs, words):
        return False

    _show_help(logger, task, specs)
    return True


def _arguments_or_exit(logger: Logger, recipe: Recipe, task: Task) -> list[ArgSpec]:
    recipe.evaluate_for_display([task.name], ("desc", "args"))
    try:
        return [parse_arg_spec(arg) for arg in task.args]
    except ValueError as e:
        logger.error(
            f"[red]Error in the arguments of task '{task.name}': {escape(str(e))}[/red]"
        )
        raise typer.Exit(1)


def _show_help(logger: Logger, task: Task, specs: list[ArgSpec]) -> None:
    usage = f"Usage: tt {task.name}" + (" [ARGUMENTS]" if specs else "")
    logger.info(f"{escape(usage)}\n")
    if task.desc:
        logger.info(f"{marked(escape(task.desc.strip()))}\n")
    logger.info("Arguments:")
    logger.info(_arguments_table(specs))


def _arguments_table(specs: list[ArgSpec]) -> Table:
    table = Table(show_edge=False, show_header=False, box=None, padding=(0, 2))
    table.add_column("Names", style="bold cyan", no_wrap=True)
    table.add_column("Description")
    for spec in specs:
        table.add_row(escape(_names_to_type(spec)), "")
    table.add_row("-h, --help", "Show this message")
    return table


def _names_to_type(spec: ArgSpec) -> str:
    """
    Every way to name an argument, such as ``-v, --verbose / --no-verbose``.
    """
    names = ", ".join(sorted(spec.dashed_names, key=len))
    return f"{names} / {spec.unset_name}" if spec.unset_name else names
