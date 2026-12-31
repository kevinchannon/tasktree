"""
Which images a recipe's runners use, for the commands that update or check them.
"""

from __future__ import annotations

import enum
import os
import shlex
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any, Callable, NamedTuple, Optional

import typer
from rich.markup import escape

from tasktree.config import find_default_runner
from tasktree.docker import (
    DockerError,
    ImageContent,
    check_image_name,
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


class RunnerImage(NamedTuple):
    """
    An image that a runner names, with its templates filled in.
    """

    name: str  # As the recipe has it
    platform: str

    def in_full(self, full_name: str) -> str:
        """
        What to show for it, as Docker's name for it leaves the platform out.
        """
        return f"{full_name} ({self.platform})" if self.platform else full_name

    @property
    def pinned_digest(self) -> str:
        """
        The digest that the name ends with, or "" if a tag can move it.
        """
        return self.name.partition("@")[2]


class NoRegistry(enum.Enum):
    """
    Why a runner that a user might expect an update for has no image to pull.
    """

    LOCALLY_DEFINED = enum.auto()  # Built from a Dockerfile
    NIX = enum.auto()


@dataclass(frozen=True)
class FoundRunner:
    """
    What there is to know about a runner before asking Docker. Exactly one of
    the fields after the label is set.
    """

    label: str  # What to call it, as in "Runner 'py'"
    image: Optional[RunnerImage] = None
    no_registry: Optional[NoRegistry] = None
    error: str = ""


@dataclass(frozen=True)
class _Definition:
    """
    A runner as the recipe has it, from wherever in the recipe it is.
    """

    label: str
    config: Any
    check: Callable[[], None]  # Raises ValueError if it does not match the schema


def find_runners(
    logger: Logger, tasks_file: Optional[str], only: str
) -> list[FoundRunner]:
    """
    Find the runners in the recipe that have something to say about images, or
    just the named one asked for. An image that several share is given once.

    Raises:
    typer.Exit: If there is no recipe or no such runner, after saying so
    """
    # Not get_recipe: it builds the whole recipe, so a mistake in a part that
    # has nothing to do with images would get in the way
    loaded = load_recipe(logger, tasks_file)
    if loaded is None:
        logger.error(
            "[red]No recipe file found (tasktree.yaml, tasktree.yml, tt.yaml, or *.tasks)[/red]",
        )
        raise typer.Exit(1)

    try:
        definitions = _definitions(logger, loaded, only)
    except ValueError as e:
        print_error(logger, str(e))
        raise typer.Exit(1)
    return _without_repeats(_look_into(loaded, definitions))


def _look_into(
    loaded: LoadedRecipe, definitions: list[_Definition]
) -> list[FoundRunner]:
    images, errors = _images(loaded, definitions)
    found = []
    for label, config in ((d.label, d.config) for d in definitions):
        if label in errors:
            found.append(FoundRunner(label, error=str(errors[label])))
        elif label in images:
            found.append(FoundRunner(label, image=images[label]))
        elif reason := _why_no_registry(config):
            found.append(FoundRunner(label, no_registry=reason))
    return found


def _without_repeats(runners: list[FoundRunner]) -> list[FoundRunner]:
    seen = set()
    kept = []
    for runner in runners:
        if runner.image:
            same_image = (with_default_tag(runner.image.name), runner.image.platform)
            if same_image in seen:
                continue
            seen.add(same_image)
        kept.append(runner)
    return kept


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
            partial(_check_named, name, config, loaded.path),
        )
        for name, config in _section(loaded, "runners").items()
        if name != "default"  # Names the default runner, so is not one itself
    ]


def _check_named(name: Any, config: Any, recipe_path: Path) -> None:
    # YAML reads a name such as no as something other than text
    if not isinstance(name, str):
        raise ValueError(f"Runner name {name!r} is not text. Put it in quotes")
    check_runner_definition(name, config, recipe_path)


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
) -> tuple[dict[str, RunnerImage], dict[str, Exception]]:
    """
    The images that runners name, and what is wrong with the runners that have
    a mistake in them, both by the runner's label.
    """
    fields: dict[str, dict[str, str]] = {}
    errors: dict[str, Exception] = {}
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
    errors.update(template_errors)

    images = {}
    for label, texts in filled.items():
        try:
            check_image_name(texts["name"], label)
            images[label] = RunnerImage(**texts)
        except DockerError as e:
            errors[label] = e
    return images, errors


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


def _why_no_registry(config: Any) -> Optional[NoRegistry]:
    if not isinstance(config, dict):
        return None
    if config.get("type") == NIX_RUNNER_TYPE:
        return NoRegistry.NIX
    return NoRegistry.LOCALLY_DEFINED if "dockerfile" in config else None


def summary(content: ImageContent) -> str:
    """
    A short form of an image's ID or digest, with its version if it has one.
    """
    short_hash = content.id.rpartition(":")[2][:SHORT_HASH_LENGTH]
    return f"{short_hash} ({content.version})" if content.version else short_hash


def print_error(logger: Logger, message: str) -> None:
    _print_plain(logger.error, f"[red]{escape(message)}[/red]")


def print_line(logger: Logger, text: str) -> None:
    _print_plain(logger.info, escape(text))


def _print_plain(log: Callable[..., None], markup: str) -> None:
    # Not wrapped or highlighted, so that each image has one plain line. Without
    # emoji, as Rich would make one of the tag in "app:new: not found"
    log(markup, soft_wrap=True, highlight=False, emoji=False)
