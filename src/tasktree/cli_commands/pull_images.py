from __future__ import annotations

from typing import Any, Optional

import typer
from rich.markup import escape

from tasktree.docker import DockerError, PulledImage, check_image_name, pull_image
from tasktree.logging import Logger
from tasktree.parser import (
    DockerImageRunner,
    LoadedRecipe,
    check_runner_definition,
    fill_in_runner_fields,
    load_recipe,
)

SHORT_HASH_LENGTH = 8


def pull_images(
    logger: Logger, tasks_file: Optional[str] = None, runner_name: str = ""
) -> None:
    """
    Pull the image of every runner that names one, or of only the runner given,
    and say what changed.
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
        definitions = _definitions(loaded, runner_name)
        runners = _image_runners(loaded, definitions)
        if runner_name and not runners:
            logger.info(
                f"Runner '{escape(runner_name)}' does not use a container image. "
                f"Nothing pulled"
            )
        for runner in runners:
            _pull(logger, runner)
    except (DockerError, ValueError) as e:
        logger.error(f"[red]{escape(str(e))}[/red]")
        raise typer.Exit(1)


def _definitions(loaded: LoadedRecipe, only: str) -> dict[str, Any]:
    """
    The recipe's named runners as written, or just the one asked for.
    """
    runners = loaded.merged.data.get("runners")
    named = {
        name: config
        for name, config in (runners if isinstance(runners, dict) else {}).items()
        if name != "default"  # Names the default runner, so is not one itself
    }
    if not only:
        return named
    if only not in named:
        raise ValueError(f"Unknown runner: '{only}'")
    return {only: named[only]}


def _image_runners(
    loaded: LoadedRecipe, definitions: dict[str, Any]
) -> list[DockerImageRunner]:
    """
    The runners that name an image, with only what a pull needs of them.
    """
    with_image = {
        name: config
        for name, config in definitions.items()
        if isinstance(config, dict) and "image" in config
    }
    for name, config in with_image.items():
        check_runner_definition(name, config, loaded.path)

    fields = {
        name: {"image": config["image"], "platform": config.get("platform", "")}
        for name, config in with_image.items()
    }
    return [
        DockerImageRunner(name=name, **filled)
        for name, filled in fill_in_runner_fields(loaded, fields).items()
    ]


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
