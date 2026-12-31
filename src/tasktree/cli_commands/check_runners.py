from __future__ import annotations

import enum
import textwrap
from concurrent.futures import ThreadPoolExecutor
from typing import Iterator, NamedTuple, Optional

import typer

from tasktree.cli_commands.runner_images import (
    FoundRunner,
    NoRegistry,
    RunnerImage,
    find_runners,
    print_error,
    print_line,
    summary,
)
from tasktree.docker import (
    DockerError,
    ImageContent,
    check_image,
    local_image_version,
)
from tasktree.logging import Logger

# Most of a check is waiting for a registry. Few enough not to strain Docker
_CHECKS_AT_ONCE = 4


class _Group(enum.Enum):
    """
    The groups of the report, in order, by their headings.
    """

    UPDATES = "Updates available"
    NOT_PRESENT = "Not present"
    UP_TO_DATE = "Up to date"
    PINNED = "Pinned"
    LOCALLY_DEFINED = "Locally defined"
    NIX = "Nix flakes"
    FAILED = "Could not be checked"


class _Row(NamedTuple):
    group: _Group
    name: str  # For a failure, the whole message
    detail: str = ""


_GROUP_WITHOUT_REGISTRY = {
    NoRegistry.LOCALLY_DEFINED: _Group.LOCALLY_DEFINED,
    NoRegistry.NIX: _Group.NIX,
}


def check_runners(
    logger: Logger, tasks_file: Optional[str] = None, runner_name: str = ""
) -> None:
    """
    Report which runners' images have an update, or whether the one runner
    given has, without pulling anything.
    """
    runners = find_runners(logger, tasks_file, runner_name)
    if runner_name and not runners:
        print_line(
            logger,
            f"Runner '{runner_name}' does not use a container image. Nothing to check",
        )
        return

    rows = list(_check_all(logger, runners))
    _print_report(logger, rows)
    if any(row.group is _Group.FAILED for row in rows):
        raise typer.Exit(1)


def _check_all(logger: Logger, runners: list[FoundRunner]) -> Iterator[_Row]:
    message = "Checking for updates"
    with logger.status(message) as show, ThreadPoolExecutor(_CHECKS_AT_ONCE) as pool:
        for done, row in enumerate(pool.map(_check, runners), start=1):
            show(f"{message} ({done}/{len(runners)})")
            yield row


def _check(runner: FoundRunner) -> _Row:
    if runner.error:
        return _Row(_Group.FAILED, runner.error)
    if runner.no_registry:
        return _Row(_GROUP_WITHOUT_REGISTRY[runner.no_registry], runner.label)
    if runner.image.pinned_digest:
        return _pinned(runner.image)
    try:
        return _compare_with_registry(runner.image)
    except DockerError as e:
        return _Row(_Group.FAILED, str(e))


def _pinned(image: RunnerImage) -> _Row:
    version = local_image_version(image.name, image.platform)
    content = ImageContent(image.pinned_digest, version)
    return _Row(_Group.PINNED, image.in_full(image.name), summary(content))


def _compare_with_registry(image: RunnerImage) -> _Row:
    checked = check_image(image.name, image.platform)
    name = image.in_full(checked.name)
    latest = summary(checked.latest)
    if checked.present is None:
        return _Row(_Group.NOT_PRESENT, name, f"{latest} is latest")
    if checked.present.id == checked.latest.id:
        return _Row(_Group.UP_TO_DATE, name, latest)
    return _Row(_Group.UPDATES, name, f"{summary(checked.present)} -> {latest}")


def _print_report(logger: Logger, rows: list[_Row]) -> None:
    # A pinned image is left to stick out, as its name has a whole digest in it
    width = max(
        (len(row.name) for row in rows if row.detail and row.group is not _Group.PINNED),
        default=0,
    )
    for group in _Group:
        if group is not _Group.UPDATES:
            print_line(logger, "")
        print_line(logger, f"{group.value}:")
        in_group = [row for row in rows if row.group is group]
        for row in in_group:
            _print_row(logger, row, width)
        if not in_group:
            logger.info("  [bright_blue]None[/bright_blue]", highlight=False)


def _print_row(logger: Logger, row: _Row, width: int) -> None:
    if row.group is _Group.FAILED:
        print_error(logger, textwrap.indent(row.name, "  "))
    elif row.detail:
        print_line(logger, f"  {row.name:<{width}}  {row.detail}")
    else:
        print_line(logger, f"  {row.name}")
