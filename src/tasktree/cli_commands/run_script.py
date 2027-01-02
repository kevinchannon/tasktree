"""Run an ad hoc script, for ``tt -a <script>``."""

from __future__ import annotations

import re
import signal
from dataclasses import replace
from pathlib import Path
from typing import Any, NoReturn

import typer
from rich.markup import escape

from tasktree.ad_hoc import load_script
from tasktree.cli_commands.task_help import asks_for_help_of, show_help
from tasktree.executor import PLATFORM_DEFAULT_RUNNER_NAME, CommandFailed, Executor
from tasktree.logging import Logger
from tasktree.parser import (
    HostRunner,
    LoadedRecipe,
    Recipe,
    parse_recipe,
    parse_task_args,
    platform_default_interpreter,
)
from tasktree.process_runner import make_process_runner
from tasktree.state import UnsavedState


def run_script(
    logger: Logger, help_logger: Logger, args: list[str], other_options: list[str]
) -> None:
    """
    Run a script in the current directory, every time and wherever it is, or show
    its help.

    No config file is used, so that it does the same for everyone who runs it.

    Args:
    logger: Logger interface for output that is not the script's own
    help_logger: Logger interface for its help
    args: The path of the script, and the arguments for it
    other_options: The other options that tt was given, which are all refused

    Raises:
    typer.Exit: If the script is not valid, or its command fails. That has the
    command's own exit code
    """
    if other_options:
        logger.error(f"[red]--ad-hoc cannot be used with {', '.join(other_options)}[/red]")
        raise typer.Exit(1)
    if not args:
        logger.error("[red]--ad-hoc needs the path of a script to run[/red]")
        raise typer.Exit(1)

    script, words = Path(args[0]), args[1:]
    try:
        loaded = load_script(script)
        if asks_for_help_of(loaded, script.name, words):
            recipe = _build(loaded, script, for_display=True)
            show_help(help_logger, recipe, script.name, command=script.name)
            return
        recipe = _build(loaded, script)
        args_dict = parse_task_args(logger, recipe.tasks[script.name].args, words)
    except ValueError as e:
        _exit_with(logger, script, e)
    _run_command(logger, script, recipe, args_dict)


def _build(loaded: LoadedRecipe, script: Path, for_display: bool = False) -> Recipe:
    return parse_recipe(
        loaded.path,
        loaded.project_root,
        root_task=script.name,
        prune_unreachable=True,
        for_display=for_display,
        merged=loaded.merged,
    )


def _run_command(
    logger: Logger, script: Path, recipe: Recipe, args_dict: dict[str, Any]
) -> None:
    """
    Run a script's command, and say nothing if it fails, as an exit code can just
    be its answer, like that of grep.
    """
    executor = Executor(
        recipe,
        UnsavedState(logger),
        logger,
        make_process_runner,
        find_config_runner=lambda _: _default_runner(),
    )
    try:
        executor.execute_task(script.name, None, args_dict)
    except CommandFailed as e:
        raise typer.Exit(_as_shell_exit_code(e.exit_code))
    except KeyboardInterrupt:
        raise typer.Exit(_as_shell_exit_code(-signal.SIGINT))
    except Exception as e:
        _exit_with(logger, script, e)


def _exit_with(logger: Logger, script: Path, error: Exception) -> NoReturn:
    """
    Report what stopped a script from starting. Whoever runs it need not know
    that it is a task to Tasktree, so it is not called one.
    """
    message = re.sub(
        rf"\b([Tt])ask (?='{re.escape(script.name)}')",
        lambda task: "Script " if task[1] == "T" else "script ",
        # An in-line runner has a name only so that it can be found
        str(error).replace(f"'{script.name}.__inline__'", f"'{script.name}'"),
    )
    logger.error(f"[red]{escape(message)}[/red]")
    raise typer.Exit(1)


def _default_runner() -> HostRunner:
    """
    What runs a script instead of a config file's runner: the same as for a task,
    but without cmd.exe printing each command before it runs it.
    """
    interpreter = platform_default_interpreter()
    if interpreter.cmd == "cmd.exe /c":
        interpreter = replace(interpreter, cmd="cmd.exe /q /c")
    return HostRunner(name=PLATFORM_DEFAULT_RUNNER_NAME, interpreter=interpreter)


def _as_shell_exit_code(exit_code: int) -> int:
    """
    The exit code that a shell gives for a command, which is 128 and the number
    of the signal if one ended it.
    """
    return exit_code if exit_code >= 0 else 128 - exit_code
