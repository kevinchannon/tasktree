"""What Tasktree's glob patterns mean.

Patterns are interpreted here rather than by ``pathlib`` or a container's shell,
because those disagree with each other and, for ``pathlib``, between Python
versions. Nothing here reads the filesystem: a caller lists the files, wherever
they are, and asks which of them match.

- ``?`` is one character and ``*`` is any number of them, neither crossing ``/``.
- ``[abc]``, ``[a-z]`` and ``[!abc]`` are one character in, or not in, a set.
- ``**`` as a whole segment is any number of directories, including none. At the
  end of a pattern it is every file below.
- ``{a,b}`` is either alternative, as if each were written as its own pattern.

Matching is case-sensitive on every platform, and hidden files are not special.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import PurePath

_ANY_DIRECTORIES = "**"
_WILDCARDS = frozenset("*?[")
_ALTERNATIVES = re.compile(r"(?<!\[)\{([^{}]*,[^{}]*)\}")


def expand_braces(pattern: str) -> list[str]:
    """
    Turn a pattern with alternatives, as in ``*.{c,h}``, into one pattern for each.

    Braces that hold no comma are literal, as is one in a set (``[{]``).
    """
    innermost = _ALTERNATIVES.search(pattern)
    if innermost is None:
        return [pattern]

    before, after = pattern[: innermost.start()], pattern[innermost.end() :]
    expanded = [
        result
        for alternative in innermost[1].split(",")
        for result in expand_braces(before + alternative + after)
    ]
    return list(dict.fromkeys(expanded))


def split_at_first_wildcard(pattern: str) -> tuple[str, str]:
    """
    Split a pattern into the path to search from and the pattern to look for there.

    The second part is empty if there are no wildcards. Both use ``/``, though on
    Windows the pattern itself may use ``\\``.
    """
    # Elsewhere a backslash is an ordinary character in a file name, so which
    # characters separate is left to the platform's own path type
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
        segments = _without_wild_parents(_segments(PurePath(pattern).as_posix()))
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

    @property
    def max_depth(self) -> int | None:
        """How many more segments a matching path can have, or None for any number."""
        remaining = self.pattern[min(self.positions, default=len(self.pattern)) :]
        return None if _ANY_DIRECTORIES in remaining else len(remaining)

    @property
    def literal_ending(self) -> str:
        """What the name of every matching file ends with, as far as is plain to see."""
        return re.split(r"[*?\[\]]", self.pattern[-1])[-1] if self.pattern else ""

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


def _segments(path: str) -> list[str]:
    return [segment for segment in path.split("/") if segment not in ("", ".")]


def _without_wild_parents(segments: list[str]) -> list[str]:
    """
    Resolve each ``..`` that follows a wildcard, as in ``src/*/../a.c``.

    No listing contains a ``..``, so it could never be matched. ``**/..`` becomes
    ``**``: the parent of any directory below is itself any directory.
    """
    resolved: list[str] = []
    for segment in segments:
        follows_wildcard = any(_WILDCARDS & set(previous) for previous in resolved)
        if segment != ".." or not follows_wildcard:
            resolved.append(segment)
        elif resolved[-1] != _ANY_DIRECTORIES:
            resolved.pop()
    return resolved
