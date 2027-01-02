"""Command-line interface for Task Tree.

Provides a Typer-based CLI with commands for listing, showing, executing,
and managing task definitions. Supports task execution with incremental builds,
dependency resolution, and rich terminal output via the Rich library.
"""

from __future__ import annotations

from typing import List, Optional

import click
import typer
from rich.console import Console
from rich.markup import escape

from tasktree import __version__
from tasktree.cli_commands.check_runners import check_runners
from tasktree.cli_commands.clean_state import clean_state
from tasktree.cli_commands.execute_dynamic_task import execute_dynamic_task
from tasktree.cli_commands.init_recipe import init_recipe
from tasktree.cli_commands.list_tasks import list_tasks
from tasktree.cli_commands.pull_runners import pull_runners
from tasktree.cli_commands.run_script import run_script
from tasktree.cli_commands.show_task import show_task
from tasktree.cli_commands.show_tree import show_tree
from tasktree.cli_commands.task_help import shows_help_instead_of_running
from tasktree.console_logger import ConsoleLogger
from tasktree.logging import LogLevel
from tasktree.parser import LoadedRecipe, load_recipe
from tasktree.process_runner import TaskOutputTypes
from tasktree.recipe_schema import schema_path, script_schema_text
from tasktree.user_guide import user_guide

app = typer.Typer(
    help="""Task Tree - A task automation tool with intelligent incremental execution

    AI agents: run 'tt --docs' for the user guide to this version.""",
    add_completion=False,
    no_args_is_help=True,
)
console = Console()


def _choice_callback(choices: List[str]):
    """
    Build a case-insensitive choice validator for a string option.

    Uses a callback rather than Typer's ``click_type`` argument, which was
    removed in recent Typer releases.
    """

    def validate(value: Optional[str]) -> Optional[str]:
        if value is None:
            return value
        if value.lower() not in {c.lower() for c in choices}:
            options = ", ".join(f"'{c}'" for c in choices)
            raise typer.BadParameter(f"'{value}' is not one of {options}.")
        return value

    return validate



def _version_callback(value: bool):
    """
    Show version and exit.
    """
    if value:
        console.print(f"task-tree version {__version__}")
        raise typer.Exit()


def _print_verbatim(content: bytes) -> None:
    """
    Write bytes to stdout unchanged.

    Not console.print: Rich would wrap lines and read [...] as markup, and
    piped output on Windows cannot encode every character in the user guide.
    """
    click.echo(content, nl=False)


def _schema(of_scripts: bool) -> bytes:
    """
    The schema for ad hoc scripts, or for recipes. Both come with tasktree, as
    printing one must never need network access.
    """
    return script_schema_text().encode() if of_scripts else schema_path().read_bytes()


def _docs_callback(value: bool):
    """
    Print the user guide and exit.
    """
    if value:
        _print_verbatim(user_guide(__version__))
        raise typer.Exit()


def _script_logger(log_level: str) -> ConsoleLogger:
    """
    The logger for running a script, whose output is all that goes to stdout.
    """
    return ConsoleLogger(Console(stderr=True), LogLevel[log_level.upper()])


def _optional_name(
    logger: ConsoleLogger, option: str, kind: str, args: Optional[List[str]]
) -> str:
    """
    The name given after an option that takes one, or "" if there is none.
    """
    if not args:
        return ""
    if len(args) > 1:
        logger.error(f"[red]{option} takes at most one {kind}[/red]")
        raise typer.Exit(1)
    return args[0]


def _given_flags(**flags: object) -> list[str]:
    """
    The command line spellings of the options that were given.
    """
    return [f"--{name.replace('_', '-')}" for name, value in flags.items() if value]


def _why_nothing_runs(name: str, labels: frozenset[str], run_flags: list[str]) -> str:
    """
    Why a name that is not a task, and was not listed, is an error.
    """
    if name in labels:
        refused = ", ".join(run_flags) or "arguments"
        return f"'{escape(name)}' is an import label, so it does not take {refused}"
    return f"Task not found: {escape(name)}"


def _lists_instead_of_running(
    logger: ConsoleLogger,
    args: List[str],
    loaded: Optional[LoadedRecipe],
    run_flags: list[str],
) -> bool:
    """
    Handle arguments that name no task: list the import they label, or report
    them and list the top level.

    Returns:
    True if that was done, False if there is a task to run
    """
    if loaded is None:
        return False

    name, labels = args[0], loaded.labels()
    if name in loaded.task_names():
        return False
    if name in labels and len(args) == 1 and not run_flags:
        list_tasks(logger, label=name, loaded=loaded)
        return True

    logger.error(f"[red]{_why_nothing_runs(name, labels, run_flags)}[/red]")
    list_tasks(logger, loaded=loaded)
    raise typer.Exit(1)


@app.callback(invoke_without_command=True)
def main(
    ctx: typer.Context,
    version: Optional[bool] = typer.Option(
        None,
        "--version",
        "-v",
        callback=_version_callback,
        is_eager=True,
        help="Show version and exit",
    ),
    docs: Optional[bool] = typer.Option(
        None,
        "--docs",
        callback=_docs_callback,
        is_eager=True,
        help="Print the full user guide and exit",
    ),
    schema: Optional[bool] = typer.Option(
        None,
        "--schema",
        help="Print the JSON schema for recipe files and exit; with -a, the one for "
        "ad hoc scripts",
    ),
    list_opt: Optional[bool] = typer.Option(
        None,
        "--list",
        "-l",
        help="List available tasks; follow with an import label to list its tasks",
    ),
    show: Optional[str] = typer.Option(
        None, "--show", "-s", help="Show task definition"
    ),
    tree: Optional[str] = typer.Option(
        None, "--tree", "-t", help="Show dependency tree"
    ),
    tasks_file: Optional[str] = typer.Option(
        None, "--tasks", "-T", help="Path to recipe file (tasktree.yaml, *.tasks, etc.)"
    ),
    ad_hoc: Optional[bool] = typer.Option(
        None,
        "--ad-hoc",
        "-a",
        help="Run a script: a file with the fields of one task; follow with its path, and then its arguments",
    ),
    init: Optional[bool] = typer.Option(
        None, "--init", "-i", help="Create a blank tasktree.yaml"
    ),
    clean: Optional[bool] = typer.Option(
        None, "--clean", "-c", help="Remove the state of all recipes (reset task cache)"
    ),
    pull: Optional[bool] = typer.Option(
        None,
        "--pull-runners",
        help="Pull the images that the recipe's runners use; follow with a runner to pull only its image",
    ),
    check_updates: Optional[bool] = typer.Option(
        None,
        "--check-runner-updates",
        help="Report which of the runners' images have an update, and pull nothing; follow with a runner to check only its image",
    ),
    force: Optional[bool] = typer.Option(
        None, "--force", "-f", help="Force re-run all tasks (ignore freshness)"
    ),
    only: Optional[bool] = typer.Option(
        None,
        "--only",
        "-o",
        help="Run only the specified task, skip dependencies (implies --force)",
    ),
    runner: Optional[str] = typer.Option(
        None, "--runner", "-r", help="Override runner for all tasks"
    ),
    interpreter: Optional[str] = typer.Option(
        None, "--interpreter", help="Override interpreter for all tasks"
    ),
    log_level: str = typer.Option(
        "info",
        "--log-level",
        "-L",
        callback=_choice_callback([l.name.lower() for l in LogLevel]),
        help="""Control verbosity of tasktree's diagnostic messages""",
    ),
    task_output: Optional[str] = typer.Option(
        None,
        "--task-output",
        "-O",
        callback=_choice_callback([t.value for t in TaskOutputTypes]),
        help="""Control task subprocess output display:
        
        - all: show both stdout and stderr output from tasks\n
        - out: show only stdout from tasks\n
        - err: show only stderr from tasks\n
        - on-err: show stderr from tasks, but only if the task fails. (all stdout is suppressed)
        - none: suppress all output)""",
    ),
    task_args: Optional[List[str]] = typer.Argument(
        None, help="Task name and arguments"
    ),
):
    """
    Task Tree - A task automation tool with incremental execution.

    Run tasks defined in tasktree.yaml with dependency tracking
    and incremental execution.

    Configuration Files:

    Default runner settings can be configured at multiple levels (highest precedence first):

    - Project: .tasktree-config.yml at project root
    - User: ~/.config/tasktree/config.yml (Linux/macOS)
    - Machine: /etc/tasktree/config.yml (Linux/macOS)

    For Windows-specific config paths, see the README.

    Config files use the same runner schema as tasktree.yaml. The runner must be named 'default'.

    Example config file:

        runners:
          default:
            interpreter:
              cmd: zsh
              preamble: set -euo pipefail

    Examples:

    tt build                     # Run the 'build' task
    tt deploy prod region=us-1   # Run 'deploy' with arguments
    tt deploy --help             # Show the arguments of 'deploy'
    tt -a ./script --name=value  # Run a script: a file with the fields of one task
    tt --list                    # List all tasks
    tt --tree test               # Show dependency tree for 'test'
    """

    if schema:
        _print_verbatim(_schema(of_scripts=bool(ad_hoc)))
        raise typer.Exit()

    logger = ConsoleLogger(console, LogLevel(LogLevel[log_level.upper()]))

    if ad_hoc:
        # By name, as newer versions of Typer have their own copy of Click's enum
        level_given = ctx.get_parameter_source("log_level").name != "DEFAULT"
        logger = _script_logger(log_level if level_given else "error")
        other_options = _given_flags(
            list=list_opt,
            show=show,
            tree=tree,
            tasks=tasks_file,
            init=init,
            clean=clean,
            pull_runners=pull,
            check_runner_updates=check_updates,
            force=force,
            only=only,
            runner=runner,
            interpreter=interpreter,
            task_output=task_output,
        )
        # Help is what was asked for, so it goes to stdout at any log level
        run_script(logger, ConsoleLogger(console), task_args or [], other_options)
        raise typer.Exit()

    if list_opt:
        label = _optional_name(logger, "--list", "import label", task_args)
        list_tasks(logger, tasks_file, label)
        raise typer.Exit()

    if show:
        show_task(logger, show, tasks_file, runner_override=runner)
        raise typer.Exit()

    if tree:
        show_tree(logger, tree, tasks_file)
        raise typer.Exit()

    if init:
        init_recipe(logger)
        raise typer.Exit()

    if clean:
        clean_state(logger, tasks_file)
        raise typer.Exit()

    # Before --pull-runners, so that nothing is pulled if both are given
    if check_updates:
        option = "--check-runner-updates"
        check_runners(
            logger, tasks_file, _optional_name(logger, option, "runner", task_args)
        )
        raise typer.Exit()

    if pull:
        runner_name = _optional_name(logger, "--pull-runners", "runner", task_args)
        pull_runners(logger, tasks_file, runner_name)
        raise typer.Exit()

    loaded = load_recipe(logger, tasks_file) if task_args else None
    run_flags = _given_flags(
        force=force, only=only, runner=runner, interpreter=interpreter
    )
    if task_args and not _lists_instead_of_running(
        logger, task_args, loaded, run_flags
    ):
        if loaded and shows_help_instead_of_running(logger, task_args, loaded):
            raise typer.Exit()
        # --only implies --force
        force_execution = force or only or False
        execute_dynamic_task(
            logger,
            task_args,
            force=force_execution,
            only=only or False,
            runner=runner,
            interpreter=interpreter,
            tasks_file=tasks_file,
            task_output=task_output,
            loaded=loaded,
        )
    elif not task_args:
        list_tasks(logger, tasks_file)


def cli():
    """
    Entry point for the CLI.
    """
    app()


if __name__ == "__main__":
    app()
