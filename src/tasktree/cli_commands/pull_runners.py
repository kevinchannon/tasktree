from __future__ import annotations

import os
import shlex
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any, Callable, Iterable, NamedTuple, Optional

import typer
from rich.markup import escape

from tasktree.config import find_default_runner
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
    CONTAINERISED_RUNNER_TYPE,
    NIX_RUNNER_TYPE,
    DockerImageRunner,
    DockerRunner,
    LoadedRecipe,
    NixRunner,
    Runner,
    check_inline_runner_definition,
    check_runner_definition,
    fill_in_runner_fields,
    load_recipe,
)

SHORT_HASH_LENGTH = 8

# What to call the runner from a config file. No recipe runner can have the name
CONFIG_RUNNER_NAME = "default"


@dataclass(frozen=True)
class _Definition:
    """
    A runner as the recipe has it, from wherever in the recipe it is.
    """

    label: str  # What to call it, as in "Runner 'py'"
    config: Any
    check: Callable[[], None]  # Raises ValueError if it does not match the schema


class _Image(NamedTuple):
    """
    An image to pull, with its templates filled in.
    """

    name: str  # As the recipe has it
    platform: str

    def in_full(self, full_name: str) -> str:
        """
        What to show for it, as Docker's name for it leaves the platform out.
        """
        return f"{full_name} ({self.platform})" if self.platform else full_name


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
        definitions = _definitions(logger, loaded, runner_name)
    except ValueError as e:
        _print_error(logger, e)
        raise typer.Exit(1)

    if runner_name and _runs_on_the_host(definitions[0].config):
        _print_line(
            logger,
            f"{definitions[0].label} does not use a container image. Nothing pulled",
        )
    elif not _pull_each(logger, loaded, definitions):
        raise typer.Exit(1)


def _pull_each(
    logger: Logger, loaded: LoadedRecipe, definitions: list[_Definition]
) -> bool:
    """
    Pull each image once, however many runners share it.

    Returns:
    Whether all went well. A failure is reported, and does not stop the rest
    """
    not_pulled = {
        definition.label: reason
        for definition in definitions
        if (reason := _why_not_pulled(definition.config))
    }
    images, errors = _images(loaded, definitions)
    width = _name_width(images.values(), not_pulled)
    all_well = True
    seen = set()

    for label in (definition.label for definition in definitions):
        try:
            if label in not_pulled:
                _print_row(logger, label, not_pulled[label], width)
            elif label in errors:
                raise errors[label]
            elif label in images:
                image = images[label]
                check_image_name(image.name, label)
                same_image = (with_default_tag(image.name), image.platform)
                if same_image not in seen:
                    seen.add(same_image)
                    _pull(logger, image, width)
        except (DockerError, ValueError) as e:
            _print_error(logger, e)
            all_well = False

    return all_well


def _definitions(logger: Logger, loaded: LoadedRecipe, only: str) -> list[_Definition]:
    """
    Every runner that the recipe's tasks can use, or just the named one asked for.
    """
    if not only:
        return [
            *_named_definitions(loaded),
            *_inline_definitions(loaded),
            *_config_file_definition(logger, loaded),
        ]

    if only == CONFIG_RUNNER_NAME:
        found = _config_file_definition(logger, loaded)
        hint = (
            "\nThis name is for the default runner in a config file. Either there "
            "is none, or no task in this recipe uses it."
        )
    else:
        found = [
            definition
            for definition in _named_definitions(loaded)
            if definition.label == _runner_label(only)
        ]
        hint = _where_to_pull(loaded, only)
    if not found:
        raise ValueError(f"Unknown runner: '{only}'{hint}")
    return found


def _runner_label(name: str) -> str:
    return f"Runner '{name}'"


def _named_definitions(loaded: LoadedRecipe) -> list[_Definition]:
    """
    The runners in the recipe's 'runners' section.
    """
    return [
        _Definition(
            _runner_label(name),
            config,
            partial(check_runner_definition, name, config, loaded.path),
        )
        for name, config in _section(loaded, "runners").items()
        if name != "default"  # Names the default runner, so is not one itself
    ]


def _config_file_definition(logger: Logger, loaded: LoadedRecipe) -> list[_Definition]:
    """
    The default runner from a config file, if there is one that a task uses.
    """
    if not _uses_config_file_runner(loaded):
        return []
    runner = find_default_runner(logger, Path.cwd())
    if runner is None:
        return []
    return [
        _Definition(
            _runner_label(CONFIG_RUNNER_NAME),
            _config_of(runner),
            lambda: None,  # Checked when the file was read
        )
    ]


def _uses_config_file_runner(loaded: LoadedRecipe) -> bool:
    """
    Whether any task falls back to the runner that a config file can give.

    Has to agree with Executor.resolve_environment.
    """
    runners = _section(loaded, "runners")
    recipe_default = runners.get("default")
    default_config = runners.get(recipe_default) if recipe_default else None
    default_is_container = (
        isinstance(default_config, dict)
        and default_config.get("type") == CONTAINERISED_RUNNER_TYPE
    )
    return any(
        not recipe_default or (default_is_container and task.get("interpreter"))
        for task in _section(loaded, "tasks").values()
        if isinstance(task, dict) and not task.get("runner")
    )


def _config_of(runner: Runner) -> dict[str, str]:
    """
    As much of a runner's definition as decides what to pull for it.
    """
    if isinstance(runner, DockerImageRunner):
        return {
            "type": CONTAINERISED_RUNNER_TYPE,
            "image": runner.image,
            "platform": runner.platform,
        }
    if isinstance(runner, DockerRunner):
        return {"type": CONTAINERISED_RUNNER_TYPE, "dockerfile": runner.dockerfile}
    if isinstance(runner, NixRunner):
        return {"type": NIX_RUNNER_TYPE}
    return {}


def _where_to_pull(loaded: LoadedRecipe, name: str) -> str:
    """
    How to pull a runner that an imported file has but the recipe does not,
    or "" if there is no such runner.
    """
    source = loaded.merged.imported_runner_sources.get(name)
    if source is None:
        return ""
    recipe_file = shlex.quote(_from_current_directory(source))
    local_name = name.rpartition(".")[2]
    return (
        f"\nNo pinned task uses it, so it is not part of this recipe. "
        f"To pull it from the file that defines it:\n"
        f"  tt -T {recipe_file} --pull-runners {local_name}"
    )


def _from_current_directory(path: Path) -> str:
    try:
        return os.path.relpath(path)
    except ValueError:  # On another drive, on Windows
        return str(path)


def _inline_definitions(loaded: LoadedRecipe) -> list[_Definition]:
    """
    The runners that tasks define for themselves.
    """
    return [
        _Definition(
            f"Task '{name}'",
            task["runner"],
            partial(check_inline_runner_definition, name, task["runner"], loaded.path),
        )
        for name, task in _section(loaded, "tasks").items()
        if isinstance(task, dict) and isinstance(task.get("runner"), dict)
    ]


def _section(loaded: LoadedRecipe, name: str) -> dict[str, Any]:
    section = loaded.merged.data.get(name)
    return section if isinstance(section, dict) else {}


def _images(
    loaded: LoadedRecipe, definitions: list[_Definition]
) -> tuple[dict[str, _Image], dict[str, ValueError]]:
    """
    The images that runners name, and what is wrong with the runners that have
    a mistake in them, both by the runner's label.
    """
    fields: dict[str, dict[str, str]] = {}
    errors: dict[str, ValueError] = {}
    for label, config, check in (
        (d.label, d.config, d.check) for d in definitions if _names_an_image(d.config)
    ):
        try:
            check()
        except ValueError as e:
            errors[label] = e
            continue
        fields[label] = {
            "name": config["image"],
            "platform": config.get("platform", ""),
        }

    filled, template_errors = _fill_in(loaded, fields)
    images = {label: _Image(**texts) for label, texts in filled.items()}
    return images, {**errors, **template_errors}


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
    for label, texts in fields.items():
        try:
            filled.update(fill_in_runner_fields(loaded, {label: texts}))
        except ValueError as e:
            errors[label] = e
    return filled, errors


def _names_an_image(config: Any) -> bool:
    return isinstance(config, dict) and "image" in config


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


def _name_width(images: Iterable[_Image], labels: Iterable[str]) -> int:
    """
    How wide to make the column of names, which are printed one at a time.

    A pinned image is left to stick out: its digest would push what happened
    to every other image far to the right.
    """
    names = [
        image.in_full(likely_full_name(image.name))
        for image in images
        if not _pinned_digest(image.name)
    ]
    return max(map(len, [*names, *labels]), default=0)


def _pull(logger: Logger, image: _Image, width: int) -> None:
    message = f"Pulling {escape(image.in_full(image.name))}"
    with logger.status(message) as show:
        pulled = pull_image(
            image.name,
            image.platform,
            lambda done, total: show(f"{message} ({done}/{total} layers)"),
        )
    name = image.in_full(pulled.name)
    _print_row(logger, name, _what_happened(image.name, pulled), width)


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
