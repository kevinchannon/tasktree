"""
Reads an ad hoc script, which is the fields of one task in a file of its own, as
a recipe that has only that task.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from tasktree.parser import LoadedRecipe
from tasktree.raw_merge import MergedRecipe

__all__ = ["load_script"]

_FIELDS = ("desc", "args", "cmd")


def load_script(script: Path) -> LoadedRecipe:
    """
    Read a script, without validating its fields' values or evaluating anything.

    Args:
    script: The script. Its file name becomes the name of the task

    Returns:
    A recipe to run in the current directory

    Raises:
    ValueError: If the script cannot be read, or has fields that it cannot have
    """
    fields = _read_fields(script)
    _check_fields(script, fields)
    return LoadedRecipe(
        # Resolved, so that {{ tt.recipe_dir }} has the files that come with the
        # script even if it is run through a link from somewhere else
        path=script.resolve(),
        project_root=Path.cwd(),
        merged=MergedRecipe(
            data={"tasks": {script.name: fields}},
            task_sources={script.name: str(script)},
        ),
    )


def _read_fields(script: Path) -> dict[Any, Any]:
    try:
        fields = yaml.safe_load(script.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError(f"Script not found: {script}") from None
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as e:
        raise ValueError(f"Cannot read the script {script}: {e}") from e

    if not isinstance(fields, dict):
        raise ValueError(f"{script} is not a script: it must have a 'cmd' field")
    return fields


def _check_fields(script: Path, fields: dict[Any, Any]) -> None:
    refused = [str(name) for name in fields if name not in _FIELDS]
    if refused:
        raise ValueError(
            f"{script}: a script cannot have {_quoted(refused)}. "
            f"It can have {_quoted(_FIELDS)}"
        )
    if "cmd" not in fields:
        raise ValueError(f"{script}: a script must have a 'cmd' field")


def _quoted(names: list[str] | tuple[str, ...]) -> str:
    return ", ".join(f"'{name}'" for name in names)
