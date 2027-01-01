from __future__ import annotations

from typing import Any, Optional

import typer
from rich.markup import escape
from rich.table import Table

from tasktree import parse_arg_spec
from tasktree.cli_commands.unresolved import marked
from tasktree.parser import LoadedRecipe, Recipe, get_recipe
from tasktree.logging import Logger


def list_tasks(
    logger: Logger,
    tasks_file: Optional[str] = None,
    label: str = "",
    loaded: Optional[LoadedRecipe] = None,
):
    """
    List all available tasks with descriptions.
    """
    recipe = get_recipe(
        logger, tasks_file, prune_unreachable=True, for_display=True, loaded=loaded
    )
    if recipe is None:
        logger.error(
            "[red]No recipe file found (tasktree.yaml, tasktree.yml, tt.yaml, or *.tasks)[/red]",
        )
        logger.info("Run [cyan]tt --init[/cyan] to create a blank recipe file")
        raise typer.Exit(1)
    unknown_label = bool(label) and label not in recipe.namespaces
    if unknown_label:
        logger.error(f"[red]No import labelled '{escape(label)}'[/red]")
        label = ""

    visible_task_names = _visible_task_names(recipe)
    labels = _direct_import_labels(recipe.namespaces, visible_task_names, label)
    task_names = sorted(n for n in visible_task_names if _parent(n) == label)
    if label and not labels and not task_names:
        logger.info("No available tasks")
        return
    recipe.evaluate_for_display(task_names, ("desc", "args"))
    max_name_len = max(map(len, labels + task_names), default=0)

    # Create borderless table with three columns
    table = Table(show_edge=False, show_header=False, box=None, padding=(0, 2))

    # Command column: fixed width to accommodate the longest task name
    table.add_column("Command", style="bold cyan", no_wrap=True, width=max_name_len)

    # Arguments column: allow wrapping with sensible max width. A long list of
    # choices has no spaces to wrap at, and would be cut short if not folded
    table.add_column("Arguments", style="white", max_width=60, overflow="fold")

    # Description column: allow wrapping with sensible max width
    table.add_column("Description", style="white", max_width=80)

    for import_label in labels:
        description = recipe.namespaces[import_label] or f"{import_label}-related tasks"
        table.add_row(
            f"[magenta]{escape(import_label)}[/magenta]", "", escape(description)
        )

    for task_name in task_names:
        task = recipe.get_task(task_name)
        args_formatted = _task_arguments_or_exit(logger, task_name, task.args)
        table.add_row(task_name, args_formatted, marked(str(task.desc or "")))

    logger.info(table)
    if unknown_label:
        raise typer.Exit(1)


def _visible_task_names(recipe: Recipe) -> list[str]:
    """
    The names of the tasks that are not private.
    """
    return [name for name in recipe.task_names() if not recipe.get_task(name).private]


def _direct_import_labels(
    namespaces: dict[str, str], visible_task_names: list[str], label: str
) -> list[str]:
    """
    The imports made directly by the file labelled 'label' ("" for the root)
    that have at least one visible task somewhere beneath them.
    """
    return sorted(
        namespace
        for namespace in namespaces
        if _parent(namespace) == label
        and any(name.startswith(f"{namespace}.") for name in visible_task_names)
    )


def _parent(dotted_name: str) -> str:
    """
    The import label a task or nested label belongs to; local names have no dots.
    """
    return dotted_name.rpartition(".")[0]


def _task_arguments_or_exit(
    logger: Logger, task_name: str, arg_specs: list[str | dict]
) -> str:
    """
    The formatted arguments. Filling in a template can leave a specification
    that is not valid, such as a default that is not one of the choices.
    """
    try:
        return _format_task_arguments(arg_specs)
    except ValueError as e:
        logger.error(
            f"[red]Error in the arguments of task '{task_name}': {escape(str(e))}[/red]"
        )
        raise typer.Exit(1)


def _format_choices(choices: list[Any]) -> str:
    """
    The choices as Rich markup, such as {dev|prod}.
    """
    return marked(escape(f"{{{'|'.join(map(str, choices))}}}"))


def _format_task_arguments(arg_specs: list[str | dict]) -> str:
    """
    Format task arguments for display in list output.

    Args:
    arg_specs: List of argument specifications from task definition (strings or dicts)

    Returns:
    Formatted string showing arguments with types and defaults

    Examples:
    ["mode", "target"] -> "mode:str target:str"
    ["mode=debug", "target=x86_64"] -> "mode:str [=debug] target:str [=x86_64]"
    ["port:int", "debug:bool=false"] -> "port:int debug:bool [=false]"
    [{"timeout": {"type": "int", "default": 30}}] -> "timeout:int [=30]"
    [{"env": {"choices": ["dev", "prod"]}}] -> "env:str {dev|prod}"
    """
    if not arg_specs:
        return ""

    formatted_parts = []
    for spec_str in arg_specs:
        parsed = parse_arg_spec(spec_str)

        # Format: name:type {choice|choice} [=default], the last two if any
        # Argument names in normal intensity, types and defaults in dim
        arg_part = f"{parsed.cli_name}[dim]:{parsed.arg_type}[/dim]"

        if parsed.choices is not None:
            arg_part += f" [dim]{_format_choices(parsed.choices)}[/dim]"

        if parsed.default is not None:
            # Use dim styling for the default value part
            arg_part += f" [dim]\\[={marked(str(parsed.default))}][/dim]"

        formatted_parts.append(arg_part)

    return " ".join(formatted_parts)
