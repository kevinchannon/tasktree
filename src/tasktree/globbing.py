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

from dataclasses import dataclass
from fnmatch import fnmatchcase
from functools import reduce
from pathlib import PurePath

_ANY_DIRECTORIES = "**"
_WILDCARDS = frozenset("*?[")


def matches(pattern: str, path: str) -> bool:
    """
    Whether a file's path matches a glob pattern.

    An absolute pattern matches only absolute paths, and a relative pattern only
    relative ones. The path is taken to be a file's, so a pattern's trailing
    separator says nothing and is ignored.

    Args:
        pattern: As written in the recipe, so on Windows ``\\`` may separate.
        path: Always separated by ``/``.
    """
    pattern = _with_forward_slashes(pattern)
    if pattern.startswith("/") != path.startswith("/"):
        return False
    return reduce(
        PartialMatch.enter, _segments(path), PartialMatch.start(pattern)
    ).is_complete


def split_at_first_wildcard(pattern: str) -> tuple[str, str]:
    """
    Split a pattern into the path to search from and the pattern to look for there.

    The second part is empty if there are no wildcards. Both use ``/``.
    """
    parts = PurePath(pattern).parts
    literal = next(
        (i for i, part in enumerate(parts) if _WILDCARDS & set(part)), len(parts)
    )
    return (
        PurePath(*parts[:literal]).as_posix(),
        "/".join(parts[literal:]),
    )


@dataclass(frozen=True)
class PartialMatch:
    """
    How much of a pattern the leading segments of a path have matched.

    ``positions`` holds every place in the pattern they could have reached.
    Following them all at once, rather than one by one, keeps a pattern with
    several ``**`` fast.
    """

    pattern: tuple[str, ...]
    positions: frozenset[int]

    @classmethod
    def start(cls, pattern: str) -> PartialMatch:
        segments = _segments(_with_forward_slashes(pattern))
        if segments and segments[-1] == _ANY_DIRECTORIES:
            # Only files are matched, so there must be a name after the directories
            segments.append("*")
        return cls(tuple(segments), frozenset())._at({0})

    @property
    def is_complete(self) -> bool:
        """Whether a file at this point in the path matches."""
        return len(self.pattern) in self.positions

    @property
    def can_continue(self) -> bool:
        """Whether something further down the path could match."""
        return any(position < len(self.pattern) for position in self.positions)

    def enter(self, segment: str) -> PartialMatch:
        """Match one more segment of the path."""
        within_any_directories = {
            position
            for position in self.positions
            if self._segment_at(position) == _ANY_DIRECTORIES
        }
        return self._at(within_any_directories | self._named(segment))

    def enter_link(self, segment: str) -> PartialMatch:
        """
        Match one more segment, which is a link to a directory.

        ``**`` does not pass through links, as they can lead in a circle.
        """
        return self._at(self._named(segment))

    def _named(self, segment: str) -> set[int]:
        return {
            position + 1
            for position in self.positions
            if self._segment_at(position) not in (None, _ANY_DIRECTORIES)
            and fnmatchcase(segment, self.pattern[position])
        }

    def _segment_at(self, position: int) -> str | None:
        return self.pattern[position] if position < len(self.pattern) else None

    def _at(self, positions: set[int]) -> PartialMatch:
        """At these positions, and any reached by letting a ``**`` match nothing."""
        reached = set()
        for position in positions:
            reached.add(position)
            while self._segment_at(position) == _ANY_DIRECTORIES:
                position += 1
                reached.add(position)
        return PartialMatch(self.pattern, frozenset(reached))


def _with_forward_slashes(pattern: str) -> str:
    # Elsewhere a backslash is an ordinary character in a file name, so which
    # characters separate is left to the platform's own path type
    return PurePath(pattern).as_posix()


def _segments(path: str) -> list[str]:
    return [segment for segment in path.split("/") if segment not in ("", ".")]
