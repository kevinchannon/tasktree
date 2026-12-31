from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

import typer
from rich.markup import escape

from tasktree.docker import DockerError, PulledImage, check_image_name, pull_image
from tasktree.logging import Logger
from tasktree.parser import DockerImageRunner, check_runner_definition, load_recipe

SHORT_HASH_LENGTH = 8


def pull_images(logger: Logger, tasks_file: Optional[str] = None) -> None:
    """
    Pull the image of every runner that names one, and say what changed.
    """
    # Not get_recipe: it builds the whole recipe, so a mistake in a part that
    # has nothing to do with images would stop the pull
    loaded = load_recipe(logger, tasks_file)
    if loaded is None:
        logger.error(
            "[red]No recipe file found (tasktree.yaml, tasktree.yml, tt.yaml, or *.tasks)[/red]",
        )
        raise typer.Exit(1)

    try:
        for runner in _image_runners(loaded.merged.data, loaded.path):
            _pull(logger, runner)
    except (DockerError, ValueError) as e:
        logger.error(f"[red]{escape(str(e))}[/red]")
        raise typer.Exit(1)


def _image_runners(data: dict[str, Any], recipe_path: Path) -> list[DockerImageRunner]:
    """
    The named runners that name an image, with only what a pull needs of them.
    """
    runners = data.get("runners")
    if not isinstance(runners, dict):
        return []

    found = []
    for name, config in runners.items():
        if name == "default" or not isinstance(config, dict) or "image" not in config:
            continue
        check_runner_definition(name, config, recipe_path)
        found.append(
            DockerImageRunner(
                name=name,
                image=config["image"],
                platform=config.get("platform", ""),
            )
        )
    return found


def _pull(logger: Logger, runner: DockerImageRunner) -> None:
    check_image_name(runner)
    with logger.status(f"Pulling {escape(runner.image)}"):
        pulled = pull_image(runner.image, runner.platform)
    # Not wrapped or highlighted, so that each image has one plain line
    logger.info(escape(_describe(pulled)), soft_wrap=True, highlight=False)


def _describe(pulled: PulledImage) -> str:
    old = _short_hash(pulled.old_id) if pulled.old_id else "(none)"
    return f"{pulled.name}  {old} -> {_short_hash(pulled.new_id)}"


def _short_hash(image_id: str) -> str:
    return image_id.removeprefix("sha256:")[:SHORT_HASH_LENGTH]
