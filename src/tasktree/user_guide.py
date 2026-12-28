"""The user guide that ships with tasktree."""

from pathlib import Path

# With the separator, this must fit in the 10 lines `head` and `tail` show
_AGENT_PRIMER = """\
NOTE FOR AI AGENTS: this is the full Tasktree user guide for version {version}.
It is {line_count} lines long, so your tools may truncate it. Don't read it in one go:
  List the sections:  tt --docs | grep -n '^##'
  Search it:          tt --docs | grep -n -i -C5 '<term>'
  Save it to a file:  tt --docs > <file>
For the exact recipe syntax, get the JSON schema with: tt --schema
"""

_SEPARATOR = b"\n---\n\n"


def user_guide_path() -> Path:
    """
    The README written for users, which PyPI shows. The one at the repository
    root is for developing tasktree, and is not installed.
    """
    return Path(__file__).parent / "README.md"


def user_guide(version: str) -> bytes:
    """
    The README, unchanged, with a primer for AI agents before and after it.

    The primer is at both ends because an agent's tools may keep only the
    start or the end of output this long.
    """
    readme = user_guide_path().read_bytes()
    # The count's own width does not change how many lines there are
    line_count = _between_primers(readme, version, 0).count(b"\n")
    return _between_primers(readme, version, line_count)


def _between_primers(readme: bytes, version: str, line_count: int) -> bytes:
    primer = _AGENT_PRIMER.format(version=version, line_count=line_count).encode()
    return primer + _SEPARATOR + readme + _SEPARATOR + primer
