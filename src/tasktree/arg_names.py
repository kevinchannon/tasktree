"""The names of a task's arguments, as they are written where one is declared."""

from __future__ import annotations

import re
from typing import Any

# What a name can be made of: letters of any language, digits, hyphens and
# underscores, which is everything but spaces and other punctuation. The
# pattern in the schema's argName is the same, and is written with only what
# editors' regular expressions have too.
_NAME = re.compile(r"[^\s!-/:-@\[-^`{-~][^\s!-,./:-@\[-^`{-~]*")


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


def split_declared_name(arg: str | dict[str, Any]) -> tuple[bool, str | None, str]:
    """
    Whether an argument is exported, its short name, and its longer one.

    Args:
    arg: The argument as declared, which is its name or has that as its key

    Raises:
    ValueError: If the name could not be typed or used in a template, or is reserved
    """
    declared = arg if isinstance(arg, str) else next(iter(arg))
    if isinstance(arg, str):
        _check_has_no_settings(declared)

    short, name = split_short_name(declared.removeprefix("$"))
    _check_name(name, declared)
    return declared.startswith("$"), short, name


def _check_has_no_settings(declared: str) -> None:
    if "=" in declared or ":" in declared:
        name = re.split("[=:]", declared)[0]
        raise ValueError(
            f"Invalid argument syntax: {declared}\n\n"
            f"String format only supports simple argument names.\n"
            f"Use YAML dict format for type annotations, defaults, or constraints:\n"
            f"  args:\n"
            f"    - {name}: {{ default: value }}"
        )


def _check_name(name: str, declared: str) -> None:
    if name == "help":
        raise ValueError(f"Invalid argument name '{declared}': --help is for help")
    if _NAME.fullmatch(name):
        return

    without_dashes = name.lstrip("-")
    if name.startswith("-") and _NAME.fullmatch(without_dashes):
        raise ValueError(
            f"Invalid argument name '{declared}': the dashes are only for the "
            f"command line. Declare it as "
            f"'{declared.removesuffix(name)}{without_dashes}'"
        )
    raise ValueError(
        f"Invalid argument name '{declared}': a name can only have letters, "
        f"digits, hyphens and underscores, and cannot start with a hyphen"
    )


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
