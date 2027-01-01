"""The names of a task's arguments, as they are written where one is declared."""

from __future__ import annotations


def without_short_name(declared: str) -> str:
    """
    A declared name without the short name in it: ``$f|file`` gives ``$file``.
    """
    exported = "$" if declared.startswith("$") else ""
    return exported + declared.removeprefix("$").rpartition("|")[2]


def arg_name_in_recipe(name: str) -> str:
    """
    An argument's name as templates and the environment know it.

    A hyphen would be a subtraction in a template, and cannot be part of the
    name of a shell variable.
    """
    return name.replace("-", "_")


def split_short_name(declared: str) -> tuple[str | None, str]:
    """
    The short name and the longer one that ``f|file`` declares.

    A name of one letter is its own short name, unless that is ``h``, which an
    argument can be called but ``-h`` cannot mean.

    Args:
    declared: The name as declared, without a leading $

    Raises:
    ValueError: If it is not one letter and one longer name, or the letter is h
    """
    short, separator, name = declared.partition("|")
    if not separator:
        return (declared if _is_letter(declared) and declared != "h" else None), declared

    if not _is_letter(short) or len(name) < 2 or "|" in name:
        raise ValueError(
            f"Invalid argument name '{declared}': a short name is one letter "
            f"before one longer name, as in 'f|file'"
        )
    if short == "h":
        raise ValueError(f"Invalid argument name '{declared}': -h is for help")
    return short, name


def _is_letter(text: str) -> bool:
    return len(text) == 1 and text.isascii() and text.isalpha()
