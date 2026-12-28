"""The user guide that ships with tasktree."""

from pathlib import Path


def user_guide_path() -> Path:
    """
    The README written for users, which PyPI shows. The one at the repository
    root is for developing tasktree, and is not installed.
    """
    return Path(__file__).parent / "README.md"
