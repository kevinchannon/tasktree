"""Show how to run one task, for ``tt <task> --help``."""

from __future__ import annotations

from typing import Any

import typer
from rich.markup import escape
from rich.table import Table
from rich.text import Text

from tasktree.cli_commands.unresolved import UNRESOLVED, UNRESOLVED_STYLE
from tasktree.logging import Logger
from tasktree.parser import (
    ArgSpec,
    LoadedRecipe,
    Recipe,
    asks_for_help,
    get_recipe,
    may_ask_for_help,
    parse_arg_spec,
)
from tasktree.types import get_click_type

# What to call the types that have shorter names in a recipe
_TYPE_LABELS = {"str": "TEXT", "int": "INTEGER"}


def shows_help_instead_of_running(
    logger: Logger, args: list[str], loaded: LoadedRecipe
) -> bool:
    """
    Show the help of a task, if that is what the command line asks for.

    Args:
    logger: Logger interface for output
    args: The task's name, and what was typed after it
    loaded: The recipe, which has the task. It can only still be built if the
    task is to run

    Returns:
    True if that was done, False if the task is to run

    Raises:
    typer.Exit: If the recipe or the task's arguments are not valid
    """
    task_name = args[0]
    if not asks_for_help_of(loaded, task_name, args[1:]):
        return False

    recipe = get_recipe(
        logger,
        root_task=task_name,
        prune_unreachable=True,
        for_display=True,
        loaded=loaded,
    )
    try:
        show_help(logger, recipe, task_name, command=f"tt {task_name}")
    except ValueError as e:
        logger.error(
            f"[red]Error in the arguments of task '{task_name}': {escape(str(e))}[/red]"
        )
        raise typer.Exit(1)
    return True


def asks_for_help_of(loaded: LoadedRecipe, task_name: str, words: list[str]) -> bool:
    """
    Whether what was typed after a task's name asks for its help.
    """
    return may_ask_for_help(words) and asks_for_help(
        _arguments_as_written(loaded, task_name), words
    )


def show_help(logger: Logger, recipe: Recipe, task_name: str, command: str) -> None:
    """
    Show what a task is for, and the arguments that it takes.

    Args:
    logger: Logger interface for output
    recipe: The recipe that has the task, built only to be printed
    task_name: The task
    command: What to type to run it

    Raises:
    ValueError: If the task's arguments are not valid
    """
    recipe.evaluate_for_display([task_name], ("desc", "args"))
    task = recipe.tasks[task_name]
    specs = [parse_arg_spec(arg) for arg in task.args]

    logger.info(Text(f"Usage: {command}{' [ARGUMENTS]' if specs else ''}\n"))
    if task.desc:
        logger.info(_as_written(f"{_description(task.desc)}\n"))
    logger.info("Arguments:")
    logger.info(_arguments_table(specs))


def _arguments_as_written(loaded: LoadedRecipe, task_name: str) -> list[ArgSpec]:
    """
    A task's arguments before any variable is filled in, which is enough to know
    their names and which are flags. There are none if they are not valid, as
    building the recipe reports that.
    """
    try:
        args = loaded.merged.data["tasks"][task_name].get("args") or []
        return [parse_arg_spec(arg) for arg in args]
    except Exception:
        return []


def _description(desc: Any) -> str:
    """
    A description as text, which only the schema makes sure of, and it is not
    checked when nothing runs.
    """
    return str(desc or "").strip()


def _as_written(text: str) -> Text:
    """
    Text in which Rich looks for no markup, with any variable that could not be
    filled in made to stand out.
    """
    shown = Text(text)
    shown.highlight_regex(UNRESOLVED.pattern, UNRESOLVED_STYLE)
    return shown


def _arguments_table(specs: list[ArgSpec]) -> Table:
    table = Table(show_edge=False, show_header=False, box=None, padding=(0, 2))
    # A long list of choices has no spaces to wrap at, and would be cut short
    table.add_column("Names", style="bold cyan", overflow="fold")
    table.add_column("Description", overflow="fold")
    for spec in specs:
        table.add_row(_as_written(_what_to_type(spec)), _as_written(_details(spec)))
    table.add_row("-h, --help", "Show this message")
    return table


def _what_to_type(spec: ArgSpec) -> str:
    """
    Every way to name an argument, and the kind of value that it takes, such as
    ``-o, --out PATH`` or ``-v, --verbose / --no-verbose``.
    """
    names = ", ".join(sorted(spec.dashed_names, key=len))
    if spec.unset_name:
        return f"{names} / {spec.unset_name}"
    if spec.choices is not None:
        return f"{names} [{'|'.join(map(str, spec.choices))}]"
    return f"{names} {_TYPE_LABELS.get(spec.arg_type, spec.arg_type.upper())}"


def _details(spec: ArgSpec) -> str:
    """
    What an argument is for, its limits, and what it is if it is not given.
    """
    default = "required" if spec.default is None else f"default: {_default(spec)}"
    notes = [f"[{note}]" for note in (_limits(spec), default) if note]
    return " ".join([_description(spec.desc), *notes]).strip()


def _limits(spec: ArgSpec) -> str:
    if spec.min_val is not None and spec.max_val is not None:
        return f"{spec.min_val} to {spec.max_val}"
    if spec.min_val is not None:
        return f"at least {spec.min_val}"
    if spec.max_val is not None:
        return f"at most {spec.max_val}"
    return ""


def _default(spec: ArgSpec) -> str:
    """
    The default, with something to see if it is empty, and as yes or no if it is
    for a flag.
    """
    if spec.arg_type == "bool":
        is_set = get_click_type("bool").convert(spec.default, None, None)
        return "yes" if is_set else "no"
    return spec.default or '""'
