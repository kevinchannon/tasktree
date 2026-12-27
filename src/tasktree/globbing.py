"""What Tasktree's glob patterns mean.

Patterns are interpreted here rather than by ``pathlib`` or a container's shell,
because those disagree with each other and, for ``pathlib``, between Python
versions. Nothing here reads the filesystem: a caller lists the files, wherever
they are, and asks which of them match.

- ``?`` is one character and ``*`` is any number of them, neither crossing ``/``.
- ``[abc]``, ``[a-z]`` and ``[!abc]`` are one character in, or not in, a set.
- ``**`` as a whole segment is any number of directories, including none. At the
  end of a pattern it is every file below.

Matching is case-sensitive on every platform, and hidden files are not special.
"""

from __future__ import annotations

from collections.abc import Iterable
from fnmatch import fnmatchcase
from pathlib import PurePath

_ANY_DIRECTORIES = "**"


def matches(pattern: str, path: str) -> bool:
    """
    Whether a file's path matches a glob pattern.

    An absolute pattern matches only absolute paths, and a relative pattern only
    relative ones.

    Args:
        pattern: As written in the recipe, so on Windows ``\\`` may separate.
        path: Always separated by ``/``.
    """
    pattern = _with_forward_slashes(pattern)
    if pattern.startswith("/") != path.startswith("/"):
        return False
    return _segments_match(_pattern_segments(pattern), _segments(path))


def _with_forward_slashes(pattern: str) -> str:
    # Elsewhere a backslash is an ordinary character in a file name, so which
    # characters separate is left to the platform's own path type
    return PurePath(pattern).as_posix()


def _segments(path: str) -> list[str]:
    return [segment for segment in path.split("/") if segment not in ("", ".")]


def _pattern_segments(pattern: str) -> list[str]:
    segments = _segments(pattern)
    if segments and segments[-1] == _ANY_DIRECTORIES:
        # Only files are matched, so there must be a name after the directories
        segments.append("*")
    return segments


def _segments_match(pattern: list[str], path: list[str]) -> bool:
    # Follow every way of matching at once, as the set of positions reached in
    # the pattern. Trying them one by one is far slower with several "**".
    positions = _skipping_directories(pattern, [0])
    for segment in path:
        positions = _skipping_directories(
            pattern, _advance(pattern, positions, segment)
        )
    return len(pattern) in positions


def _advance(
    pattern: list[str], positions: Iterable[int], segment: str
) -> Iterable[int]:
    for position in positions:
        if position == len(pattern):
            continue
        if pattern[position] == _ANY_DIRECTORIES:
            yield position
        elif fnmatchcase(segment, pattern[position]):
            yield position + 1


def _skipping_directories(pattern: list[str], positions: Iterable[int]) -> set[int]:
    """The positions, and those reached by letting a ``**`` match nothing."""
    reached = set()
    for position in positions:
        reached.add(position)
        while position < len(pattern) and pattern[position] == _ANY_DIRECTORIES:
            position += 1
            reached.add(position)
    return reached
