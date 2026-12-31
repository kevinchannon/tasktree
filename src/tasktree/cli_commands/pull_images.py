from __future__ import annotations

from typing import Any, Iterable, Optional

import typer
from rich.markup import escape

from tasktree.docker import (
    DockerError,
    ImageContent,
    PulledImage,
    check_image_name,
    likely_full_name,
    pull_image,
)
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
        built_locally = {
            name: f"Runner '{name}'"
            for name, config in definitions.items()
            if _is_built_locally(config)
        }
        width = _name_width(runners.values(), built_locally.values())
        for name in definitions:
            if name in runners:
                _pull(logger, runners[name], width)
            elif name in built_locally:
                _print_row(logger, built_locally[name], "Locally defined", width)
            elif runner_name:
                _print_line(
                    logger,
                    f"Runner '{name}' does not use a container image. Nothing pulled",
                )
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
) -> dict[str, DockerImageRunner]:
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
    return {
        name: DockerImageRunner(name=name, **filled)
        for name, filled in fill_in_runner_fields(loaded, fields).items()
    }


def _is_built_locally(config: Any) -> bool:
    return isinstance(config, dict) and "dockerfile" in config


def _name_width(runners: Iterable[DockerImageRunner], others: Iterable[str]) -> int:
    """
    How wide to make the column of names, which are printed one at a time.

    A pinned image is left to stick out: its digest would push what happened
    to every other image far to the right.
    """
    images = [likely_full_name(r.image) for r in runners if not _pinned_digest(r.image)]
    return max(map(len, [*images, *others]), default=0)


def _pull(logger: Logger, runner: DockerImageRunner, width: int) -> None:
    check_image_name(runner)
    with logger.status(f"Pulling {escape(runner.image)}"):
        pulled = pull_image(runner.image, runner.platform)
    _print_row(logger, pulled.name, _what_happened(runner.image, pulled), width)


def _print_row(logger: Logger, name: str, what_happened: str, width: int) -> None:
    _print_line(logger, f"{name:<{width}}  {what_happened}")


def _print_line(logger: Logger, text: str) -> None:
    # Not wrapped or highlighted, so that each image has one plain line
    logger.info(escape(text), soft_wrap=True, highlight=False)


def _what_happened(image: str, pulled: PulledImage) -> str:
    digest = _pinned_digest(image)
    if digest:
        # Without the containerd image store, the ID is not the digest
        return f"pinned at {_summary(ImageContent(digest, pulled.new.version))}"
    if pulled.old and pulled.old.id == pulled.new.id:
        return f"no update needed. {_summary(pulled.new)} is latest"
    old = _summary(pulled.old) if pulled.old else "(none)"
    return f"{old} -> {_summary(pulled.new)}"


def _pinned_digest(image: str) -> str:
    """
    The digest that an image name ends with, or "" if a tag can move it.
    """
    return image.partition("@")[2]


def _summary(content: ImageContent) -> str:
    short_hash = content.id.rpartition(":")[2][:SHORT_HASH_LENGTH]
    return f"{short_hash} ({content.version})" if content.version else short_hash
