"""Run an ad hoc script, for ``tt -a <script>``."""

from __future__ import annotations

from pathlib import Path

import typer
from rich.markup import escape

from tasktree.ad_hoc import load_script
from tasktree.cli_commands import get_action_failure_string
from tasktree.executor import Executor
from tasktree.logging import Logger
from tasktree.parser import Recipe, parse_recipe, parse_task_args
from tasktree.process_runner import make_process_runner
from tasktree.state import UnsavedState


def run_script(logger: Logger, args: list[str], other_options: list[str]) -> None:
    """
    Run a script in the current directory, every time and wherever it is.

    No config file is used, so that it does the same for everyone who runs it.

    Args:
    logger: Logger interface for output
    args: The path of the script, and the arguments for it
    other_options: The other options that tt was given, which are all refused

    Raises:
    typer.Exit: If the script is not valid, or fails
    """
    if other_options:
        logger.error(f"[red]--ad-hoc cannot be used with {', '.join(other_options)}[/red]")
        raise typer.Exit(1)
    if not args:
        logger.error("[red]--ad-hoc needs the path of a script to run[/red]")
        raise typer.Exit(1)

    script = Path(args[0])
    recipe = _recipe_or_exit(logger, script)
    try:
        args_dict = parse_task_args(logger, recipe.tasks[script.name].args, args[1:])
    except ValueError as e:
        logger.error(f"[red]Error in script arguments: {escape(str(e))}[/red]")
        raise typer.Exit(1)

    executor = Executor(
        recipe,
        UnsavedState(logger),
        logger,
        make_process_runner,
        find_config_runner=lambda _: None,
    )
    try:
        executor.execute_task(script.name, None, args_dict)
    except Exception as e:
        logger.error(f"[red]{get_action_failure_string()} {escape(str(e))}[/red]")
        raise typer.Exit(1)


def _recipe_or_exit(logger: Logger, script: Path) -> Recipe:
    try:
        loaded = load_script(script)
        return parse_recipe(
            loaded.path,
            loaded.project_root,
            root_task=script.name,
            prune_unreachable=True,
            merged=loaded.merged,
        )
    except ValueError as e:
        logger.error(f"[red]{escape(str(e))}[/red]")
        raise typer.Exit(1)
