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

from fnmatch import fnmatchcase

_ANY_DIRECTORIES = "**"


def matches(pattern: str, path: str) -> bool:
    """
    Whether a file's path matches a glob pattern.

    Both use ``/`` as the separator. An absolute pattern matches only absolute
    paths, and a relative pattern only relative ones.
    """
    if pattern.startswith("/") != path.startswith("/"):
        return False
    return _segments_match(_pattern_segments(pattern), _segments(path))


def _segments(path: str) -> list[str]:
    return [segment for segment in path.split("/") if segment not in ("", ".")]


def _pattern_segments(pattern: str) -> list[str]:
    segments = _segments(pattern)
    if segments and segments[-1] == _ANY_DIRECTORIES:
        # Only files are matched, so there must be a name after the directories
        segments.append("*")
    return segments


def _segments_match(pattern: list[str], path: list[str]) -> bool:
    if not pattern:
        return not path

    first, rest = pattern[0], pattern[1:]
    if first == _ANY_DIRECTORIES:
        return any(_segments_match(rest, path[i:]) for i in range(len(path) + 1))
    return (
        bool(path) and fnmatchcase(path[0], first) and _segments_match(rest, path[1:])
    )
