"""Filesystem freshness probing for incremental execution.

A :class:`FreshnessProbe` answers a single question: "which files match these
glob patterns, and what are their modification times?" relative to a base
directory.

The point of the abstraction is *where* that question is answered. For tasks
that run on the host, :class:`HostProbe` reads the local filesystem directly.
For tasks that run inside a container, the equivalent query must be evaluated in
the container's filesystem namespace (the runner implementation) so that the
declared input/output paths are resolved exactly as the task itself sees them --
otherwise a runner that remaps paths via volumes could make the host-side view
disagree with reality and cause a stale task to be skipped.
"""

from __future__ import annotations

import os
import shlex
import stat
from abc import ABC, abstractmethod
from dataclasses import dataclass
from functools import reduce
from pathlib import Path, PurePosixPath
from typing import Callable, Iterator

from tasktree.globbing import PartialMatch, split_at_first_wildcard


class CannotLookUpFiles(Exception):
    """
    Raised when the place a task runs in has no means of listing its files.

    The message says what is missing.
    """


class FreshnessProbe(ABC):
    """
    Resolves glob patterns to matching files and their mtimes against some
    filesystem view (the host, or a container).
    """

    @abstractmethod
    def stat_patterns(self, patterns: list[str]) -> dict[str, dict[str, float]]:
        """
        Resolve each glob pattern against the probe's base directory.

        Args:
            patterns: Glob patterns, each interpreted relative to the base dir.

        Returns:
            A mapping of ``pattern -> {relative_path: mtime}`` containing every
            existing regular file matched by that pattern. ``relative_path`` is
            relative to the base directory (matching the keys used in task
            state). A pattern that matches nothing maps to an empty dict.
        """
        raise NotImplementedError

    @abstractmethod
    def existing_files(self, paths: list[str]) -> set[str]:
        """
        Which of these paths, found by an earlier lookup, are still files.

        They are names and not patterns: a file can be called ``x[1].js``.
        """
        raise NotImplementedError


class HostProbe(FreshnessProbe):
    """
    A :class:`FreshnessProbe` that reads the host filesystem directly.
    """

    def __init__(self, base_dir: Path):
        """
        Args:
            base_dir: Directory that patterns are resolved relative to (typically
                ``project_root / task.working_dir``).
        """
        self._base_dir = base_dir

    def stat_patterns(self, patterns: list[str]) -> dict[str, dict[str, float]]:
        result: dict[str, dict[str, float]] = {}
        for pattern in patterns:
            matches: dict[str, float] = {}
            for match in self._files_matching(pattern):
                try:
                    matches[self._key(match)] = match.stat().st_mtime
                except FileNotFoundError:
                    # Deleted since it was listed
                    continue
            result[pattern] = matches
        return result

    def existing_files(self, paths: list[str]) -> set[str]:
        return {path for path in paths if os.path.isfile(self._base_dir / path)}

    def _files_matching(self, pattern: str) -> Iterator[Path]:
        # The part with no wildcards is opened, not searched for: listing its
        # parents would miss a Windows short name and needs permission to read
        # each of them.
        literal, wild = split_at_first_wildcard(pattern)
        start = self._base_dir / literal
        if wild:
            yield from _files_below(start, PartialMatch.start(wild))
        elif os.path.isfile(start):
            yield start

    def _key(self, match: Path) -> str:
        if match.is_relative_to(self._base_dir):
            match = match.relative_to(self._base_dir)
        return match.as_posix()


def _files_below(directory: Path, so_far: PartialMatch) -> Iterator[Path]:
    """The files that complete a match, reading only directories that could hold one."""
    for entry in _entries(directory):
        here = so_far.enter(entry.name)
        if _is_directory(entry):
            below = so_far.enter_link(entry.name) if _is_link(entry) else here
            if below.can_continue:
                yield from _files_below(Path(entry.path), below)
        elif here.is_complete and os.path.isfile(entry.path):
            yield Path(entry.path)


def _entries(directory: Path) -> list[os.DirEntry[str]]:
    try:
        with os.scandir(directory) as entries:
            return list(entries)
    except (FileNotFoundError, NotADirectoryError, PermissionError):
        return []


def _is_link(entry: os.DirEntry[str]) -> bool:
    if entry.is_symlink():
        return True
    # A Windows junction is not a symbolic link, but can lead in a circle too.
    # DirEntry.is_junction needs Python 3.12.
    junction = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)
    return (
        junction is not None
        and entry.stat(follow_symlinks=False).st_reparse_tag == junction
    )


def _is_directory(entry: os.DirEntry[str]) -> bool:
    try:
        return entry.is_dir()
    except OSError:
        # A link that leads back to itself
        return False


# Deeper than any path can be: find has no way to say "no limit"
_ANY_DEPTH = 9999

_RECORD_END = "//\n"
_MISSING = "missing "


@dataclass(frozen=True)
class _Search:
    """Somewhere in a container to look for the files that complete a match."""

    pattern: str
    start: str
    so_far: PartialMatch

    @classmethod
    def for_pattern(cls, pattern: str) -> _Search:
        literal, wild = split_at_first_wildcard(pattern)
        return cls(pattern, _as_start(literal), PartialMatch.start(wild))

    @classmethod
    def for_path(cls, path: str) -> _Search:
        return cls(path, _as_start(path), PartialMatch.start(""))

    def as_call(self) -> str:
        """A line of shell script that does this search, whatever is in the names."""
        depth = self.so_far.max_depth
        ending = self.so_far.literal_ending.replace("\\", "\\\\")
        arguments = [self.start, str(_ANY_DEPTH if depth is None else depth), f"*{ending}"]
        return f"look {shlex.join(arguments)}\n"

    def finds(self, path: str) -> bool:
        return self._entering(self._below_start(path)).is_complete

    def through_link(self, path: str) -> _Search | None:
        """Where to look next, given that this path is a link to a directory."""
        *parents, name = self._below_start(path) or [""]
        beyond = self._entering(parents).enter_link(name)
        return _Search(self.pattern, path, beyond) if beyond.can_continue else None

    def _entering(self, segments: list[str]) -> PartialMatch:
        return reduce(PartialMatch.enter, segments, self.so_far)

    def _below_start(self, path: str) -> list[str]:
        return [part for part in path[len(self.start) :].split("/") if part]


def _as_start(path: str) -> str:
    # The "./" keeps find from reading a name that starts with "-" as an option
    return path if path.startswith("/") else f"./{path}"


class RunnerProbe(FreshnessProbe):
    """
    A :class:`FreshnessProbe` that resolves patterns inside a container.

    The container only lists files, using ``sh``, ``find`` and ``stat``. Which of
    them match is decided here, so a pattern means what it means on the host
    whatever shell the image has. An image without those tools raises
    :class:`CannotLookUpFiles`. Paths are resolved in the container's filesystem
    view -- correct even when a runner remaps the working directory to a
    non-project-root volume.

    A pattern that names a link to a directory costs a second container, because
    whether to look beyond a link is also decided here.

    Mtimes come from ``stat -c %Y`` (whole seconds), so a file rewritten within the
    same second as the previous capture may not be detected. This is internally
    consistent: a task's state never mixes host and runner mtimes because the
    runner is part of the task's cache key.
    """

    # Takes the base dir, and is followed by a call to "look" for each search: where
    # to start, how deep to go, and a name to look for. Prints a record for each file
    # and for each link to a directory: "<search number> <f|d> <mtime> <path>//".
    # The shell reads all this from its input, as Windows limits the length of a
    # command. So nothing run here may read that input: it would take the searches
    # still to come.
    # A line break can be part of a name, but "//" is never part of a path that
    # find prints, so the two together end a record.
    # Names are printed by the shell, because the stat of Ubuntu 26.04 replaces any
    # bytes in them that are not valid text. Two files could then look like one, and
    # a change to the other be missed. The times are asked for together, and one by
    # one only if a file has gone since it was listed, so that each keeps its own.
    # An image that cannot do this has to say so: no files found would look like
    # nothing having changed.
    # Directories that cannot be read are passed over, as they are on the host, so
    # find's exit status is not of interest.
    # Do not group the two halves of the find with parentheses: BusyBox silently
    # never runs an "-exec ... +" inside them.
    _SCRIPT = r"""
if [ "$(find -H / -maxdepth 0 -exec stat -L -c ok {} + 2>/dev/null)" != ok ]; then
  for tool in find stat; do
    command -v "$tool" >/dev/null || { echo "missing $tool"; exit 0; }
  done
  echo "missing a version of find and stat with the options it needs"
  exit 0
fi
cd "$1" 2>/dev/null || exit 0
files='
  set -f
  n=$1
  shift
  if times=$(stat -L -c %Y "$@"); then
    for time in $times; do
      printf "%s f %s %s//\n" "$n" "$time" "$1"
      shift
    done
  else
    for path in "$@"; do
      time=$(stat -L -c %Y "$path") && printf "%s f %s %s//\n" "$n" "$time" "$path"
    done
  fi
'
links='
  n=$1
  shift
  for path in "$@"; do
    if [ -d "$path" ]; then
      printf "%s d 0 %s//\n" "$n" "$path"
    elif [ -f "$path" ]; then
      time=$(stat -L -c %Y "$path") && printf "%s f %s %s//\n" "$n" "$time" "$path"
    fi
  done
'
n=0
look() {
  if [ -e "$1" ]; then
    find -H "$1" -maxdepth "$2" \
      -type f -name "$3" -exec sh -c "$files" sh "$n" {} + -o \
      -type l -exec sh -c "$links" sh "$n" {} + 2>/dev/null </dev/null
  fi
  n=$((n + 1))
}
"""

    def __init__(self, base_dir: str, run: Callable[[list[str], str], str]):
        """
        Args:
            base_dir: Container path that patterns are resolved relative to (the
                task's container working directory).
            run: Callable that executes an argv inside the container, given its
                stdin, and returns its stdout.
        """
        self._base_dir = base_dir
        self._run = run

    def stat_patterns(self, patterns: list[str]) -> dict[str, dict[str, float]]:
        result: dict[str, dict[str, float]] = {pattern: {} for pattern in patterns}
        self._search([_Search.for_pattern(pattern) for pattern in result], result)
        return result

    def existing_files(self, paths: list[str]) -> set[str]:
        result: dict[str, dict[str, float]] = {path: {} for path in paths}
        self._search([_Search.for_path(path) for path in result], result)
        return {path for path, matches in result.items() if matches}

    def _search(
        self, searches: list[_Search], result: dict[str, dict[str, float]]
    ) -> None:
        while searches:
            links = []
            for search, kind, mtime, path in self._list(searches):
                if kind == "d":
                    links.append(search.through_link(path))
                elif search.finds(path):
                    result[search.pattern][PurePosixPath(path).as_posix()] = mtime
            searches = [search for search in links if search]

    def _list(
        self, searches: list[_Search]
    ) -> Iterator[tuple[_Search, str, float, str]]:
        script = self._SCRIPT + "".join(search.as_call() for search in searches)
        output = self._run(["sh", "-s", self._base_dir], script)
        if output.startswith(_MISSING):
            raise CannotLookUpFiles(output.removeprefix(_MISSING).strip())
        for record in output.split(_RECORD_END):
            try:
                number, kind, mtime, path = record.split(" ", 3)
                yield searches[int(number)], kind, float(mtime), path
            except (ValueError, IndexError):
                # What follows the last record, or an mtime that stat did not give
                continue
