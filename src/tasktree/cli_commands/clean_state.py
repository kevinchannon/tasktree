"""Clean state command implementation."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Optional

import typer
from rich.markup import escape

from tasktree.cli_commands import get_action_success_string
from tasktree.logging import Logger
from tasktree.parser import locate_recipe
from tasktree.state import OLD_STATE_FILE, STATE_DIR


def clean_state(logger: Logger, tasks_file: Optional[str] = None) -> None:
    """
    Remove the state of every recipe in the project, including what an older
    version left.
    """
    located = locate_recipe(logger, tasks_file)
    if located is None:
        logger.warn("[yellow]No recipe file found[/yellow]")
        logger.info("State file location depends on recipe file location")
        raise typer.Exit(1)

    recipe_path, project_root = located
    project_root = project_root or recipe_path.parent

    try:
        removed = [
            path
            for path in (project_root / STATE_DIR, project_root / OLD_STATE_FILE)
            if _remove(path)
        ]
    except OSError as e:
        logger.error(f"[red]Could not remove all of the state: {escape(str(e))}[/red]")
        raise typer.Exit(1)

    if not removed:
        logger.info(f"[yellow]No state found in {project_root}[/yellow]")
        return

    for path in removed:
        logger.info(f"[green]{get_action_success_string()} Removed {path}[/green]")
    logger.info("All tasks will run fresh on next execution")


def _remove(path: Path) -> bool:
    """
    Remove a file or folder, and return whether there was one. Only the link
    is removed if it is one, as what it points to may not be ours.
    """
    if path.is_symlink():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)
    elif path.exists():
        path.unlink()
    else:
        return False
    return True
