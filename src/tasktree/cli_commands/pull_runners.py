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
    with_default_tag,
)
from tasktree.logging import Logger
from tasktree.parser import (
    NIX_RUNNER_TYPE,
    DockerImageRunner,
    LoadedRecipe,
    check_runner_definition,
    fill_in_runner_fields,
    load_recipe,
)

SHORT_HASH_LENGTH = 8


def pull_runners(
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
    except ValueError as e:
        _print_error(logger, e)
        raise typer.Exit(1)

    if runner_name and _runs_on_the_host(definitions[runner_name]):
        _print_line(
            logger,
            f"Runner '{runner_name}' does not use a container image. Nothing pulled",
        )
    elif not _pull_each(logger, loaded, definitions):
        raise typer.Exit(1)


def _pull_each(
    logger: Logger, loaded: LoadedRecipe, definitions: dict[str, Any]
) -> bool:
    """
    Pull each image once, however many runners share it.

    Returns:
    Whether all went well. A failure is reported, and does not stop the rest
    """
    not_pulled = {
        name: reason
        for name, config in definitions.items()
        if (reason := _why_not_pulled(config))
    }
    runners, errors = _image_runners(loaded, definitions)
    width = _name_width(runners.values(), map(_row_name, not_pulled))
    all_well = True
    seen = set()

    for name in definitions:
        try:
            if name in not_pulled:
                _print_row(logger, _row_name(name), not_pulled[name], width)
            elif name in errors:
                raise errors[name]
            elif name in runners:
                runner = runners[name]
                image = (with_default_tag(runner.image), runner.platform)
                if image not in seen:
                    seen.add(image)
                    _pull(logger, runner, width)
        except (DockerError, ValueError) as e:
            _print_error(logger, e)
            all_well = False

    return all_well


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
) -> tuple[dict[str, DockerImageRunner], dict[str, ValueError]]:
    """
    The runners that name an image, with only what a pull needs of them, and
    what is wrong with those that have a mistake in them.
    """
    fields: dict[str, dict[str, str]] = {}
    errors: dict[str, ValueError] = {}
    for name, config in definitions.items():
        if not isinstance(config, dict) or "image" not in config:
            continue
        try:
            check_runner_definition(name, config, loaded.path)
        except ValueError as e:
            errors[name] = e
            continue
        fields[name] = {
            "image": config["image"],
            "platform": config.get("platform", ""),
        }

    filled, template_errors = _fill_in(loaded, fields)
    runners = {
        name: DockerImageRunner(name=name, **texts) for name, texts in filled.items()
    }
    return runners, {**errors, **template_errors}


def _fill_in(
    loaded: LoadedRecipe, fields: dict[str, dict[str, str]]
) -> tuple[dict[str, dict[str, str]], dict[str, ValueError]]:
    """
    Fill in the runners' fields, and give the errors of those that cannot be.
    """
    # Together if possible, so that an 'eval:' they share runs only once
    try:
        return fill_in_runner_fields(loaded, fields), {}
    except ValueError:
        pass

    filled: dict[str, dict[str, str]] = {}
    errors: dict[str, ValueError] = {}
    for name, texts in fields.items():
        try:
            filled.update(fill_in_runner_fields(loaded, {name: texts}))
        except ValueError as e:
            errors[name] = e
    return filled, errors


def _runs_on_the_host(config: Any) -> bool:
    return isinstance(config, dict) and not config.get("type")


def _why_not_pulled(config: Any) -> str:
    """
    Why there is nothing to pull for a runner that a user might expect it for.
    """
    if not isinstance(config, dict):
        return ""
    if config.get("type") == NIX_RUNNER_TYPE:
        # Its flake.lock is a pin, in a file that is usually committed
        return "Nix flake. Run 'nix flake update' to update it"
    return "Locally defined" if "dockerfile" in config else ""


def _row_name(runner_name: str) -> str:
    return f"Runner '{runner_name}'"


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
    message = f"Pulling {escape(runner.image)}"
    with logger.status(message) as show:
        pulled = pull_image(
            runner.image,
            runner.platform,
            lambda done, total: show(f"{message} ({done}/{total} layers)"),
        )
    _print_row(logger, pulled.name, _what_happened(runner.image, pulled), width)


def _print_row(logger: Logger, name: str, what_happened: str, width: int) -> None:
    _print_line(logger, f"{name:<{width}}  {what_happened}")


def _print_error(logger: Logger, error: Exception) -> None:
    logger.error(f"[red]{escape(str(error))}[/red]", soft_wrap=True, highlight=False)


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
