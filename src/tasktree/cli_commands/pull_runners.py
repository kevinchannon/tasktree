from __future__ import annotations

from typing import Optional

import typer
from rich.markup import escape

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
    PulledImage,
    likely_full_name,
    pull_image,
)
from tasktree.logging import Logger

_WHY_NOT_PULLED = {
    NoRegistry.LOCALLY_DEFINED: "Locally defined",
    # Its flake.lock is a pin, in a file that is usually committed
    NoRegistry.NIX: "Nix flake. Run 'nix flake update' to update it",
}


def pull_runners(
    logger: Logger, tasks_file: Optional[str] = None, runner_name: str = ""
) -> None:
    """
    Pull the image of every runner that names one, or of only the runner given,
    and say what changed. A failure is reported, and does not stop the rest.
    """
    runners = find_runners(logger, tasks_file, runner_name)
    if runner_name and not runners:
        print_line(
            logger,
            f"Runner '{runner_name}' does not use a container image. Nothing pulled",
        )

    width = _name_width(runners)
    all_well = True
    for runner in runners:
        try:
            _update(logger, runner, width)
        except DockerError as e:
            print_error(logger, str(e))
            all_well = False
    if not all_well:
        raise typer.Exit(1)


def _update(logger: Logger, runner: FoundRunner, width: int) -> None:
    if runner.error:
        raise DockerError(runner.error)
    if runner.image:
        _pull(logger, runner.image, width)
    else:
        _print_row(logger, runner.label, _WHY_NOT_PULLED[runner.no_registry], width)


def _name_width(runners: list[FoundRunner]) -> int:
    """
    How wide to make the column of names, which are printed one at a time.

    A pinned image is left to stick out: its digest would push what happened
    to every other image far to the right.
    """
    names = [
        runner.image.in_full(likely_full_name(runner.image.name))
        if runner.image
        else runner.label
        for runner in runners
        if not runner.error and not (runner.image and runner.image.pinned_digest)
    ]
    return max(map(len, names), default=0)


def _pull(logger: Logger, image: RunnerImage, width: int) -> None:
    message = f"Pulling {escape(image.in_full(image.name))}"
    with logger.status(message) as show:
        pulled = pull_image(
            image.name,
            image.platform,
            lambda done, total: show(f"{message} ({done}/{total} layers)"),
        )
    name = image.in_full(pulled.name)
    _print_row(logger, name, _what_happened(image, pulled), width)


def _print_row(logger: Logger, name: str, what_happened: str, width: int) -> None:
    print_line(logger, f"{name:<{width}}  {what_happened}")


def _what_happened(image: RunnerImage, pulled: PulledImage) -> str:
    if image.pinned_digest:
        # Without the containerd image store, the ID is not the digest
        content = ImageContent(image.pinned_digest, pulled.new.version)
        return f"pinned at {summary(content)}"
    if pulled.old and pulled.old.id == pulled.new.id:
        return f"no update needed. {summary(pulled.new)} is latest"
    old = summary(pulled.old) if pulled.old else "(none)"
    return f"{old} -> {summary(pulled.new)}"
