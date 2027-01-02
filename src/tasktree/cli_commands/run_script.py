"""Run an ad hoc script, for ``tt -a <script>``."""

from __future__ import annotations

import signal
from dataclasses import replace
from pathlib import Path

import typer
from rich.markup import escape

from tasktree.ad_hoc import load_script
from tasktree.cli_commands import get_action_failure_string
from tasktree.executor import PLATFORM_DEFAULT_RUNNER_NAME, CommandFailed, Executor
from tasktree.logging import Logger
from tasktree.parser import (
    HostRunner,
    Recipe,
    parse_recipe,
    parse_task_args,
    platform_default_interpreter,
)
from tasktree.process_runner import make_process_runner
from tasktree.state import UnsavedState


def run_script(logger: Logger, args: list[str], other_options: list[str]) -> None:
    """
    Run a script in the current directory, every time and wherever it is.

    No config file is used, so that it does the same for everyone who runs it.
    Nothing is said about a command that fails, as an exit code can just be its
    answer, like that of grep.

    Args:
    logger: Logger interface for output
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
        find_config_runner=lambda _: _default_runner(),
    )
    try:
        executor.execute_task(script.name, None, args_dict)
    except CommandFailed as e:
        raise typer.Exit(_as_shell_exit_code(e.exit_code))
    except KeyboardInterrupt:
        raise typer.Exit(_as_shell_exit_code(-signal.SIGINT))
    except Exception as e:
        logger.error(f"[red]{get_action_failure_string()} {escape(str(e))}[/red]")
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
