"""
Reads an ad hoc script, which is the fields of one task in a file of its own, as
a recipe that has only that task.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from jsonschema.exceptions import best_match

from tasktree.parser import LoadedRecipe
from tasktree.raw_merge import MergedRecipe
from tasktree.recipe_schema import (
    merged_tree_validator,
    schema_error_message,
    script_definitions_validators,
)
from tasktree.template_refs import collect_template_refs

__all__ = ["load_script"]

_FIELDS = ("desc", "args", "runner", "interpreter", "cmd")

_RUNS_EVERY_TIME = (
    "A script runs every time. To run something only when files have changed, "
    "make it a task in a recipe"
)
_ONLY_IN_RECIPES = "It only makes a difference to a task in a recipe"

# Why a script does not have what a recipe or its tasks do, and what to do instead
_WHY_NOT = {
    "tasks": "A script is one task, with its fields at the top level. "
    "To run a task from a recipe, use 'tt --tasks <recipe> <task>'",
    "deps": "Run what it needs in 'cmd', such as 'tt build'",
    "imports": "A script is one task, so it has no use for others",
    "inputs": _RUNS_EVERY_TIME,
    "outputs": _RUNS_EVERY_TIME,
    "runners": "A script only needs one, so define it with 'runner'",
    "interpreters": "A script only needs one, so define it with 'interpreter'",
    "variables": "Set them in 'cmd', in the language that it is written in",
    "working_dir": "A script runs in the folder that it is called from. "
    "To run it in another, use 'cd' in 'cmd'",
    "task_output": "Redirect the output of the script instead",
    "private": _ONLY_IN_RECIPES,
    "pin_runner": _ONLY_IN_RECIPES,
}

# The same, for what a template can use in a recipe
_WHY_NOT_IN_TEMPLATES = {
    "var": f"A script has no variables. {_WHY_NOT['variables']}",
    "dep": f"A script has no dependencies. {_WHY_NOT['deps']}",
    "self": "A script has no inputs or outputs. Write their paths in 'cmd'",
}


def load_script(script: Path) -> LoadedRecipe:
    """
    Read and validate a script, without evaluating anything.

    Args:
    script: The script. Its file name becomes the name of the task

    Returns:
    A recipe to run in the current directory

    Raises:
    ValueError: If the script cannot be read, or is not valid
    """
    fields = _read_fields(script)
    _check_names(script, fields)
    fields = _with_definitions_in_full(script, fields)
    _check_values(script, fields)
    _check_templates(script, fields)
    return LoadedRecipe(
        # Resolved, so that {{ tt.recipe_dir }} has the files that come with the
        # script even if it is run through a link from somewhere else
        path=script.resolve(),
        project_root=Path.cwd(),
        merged=MergedRecipe(
            data={"tasks": {script.name: fields}},
            task_sources={script.name: str(script)},
            is_script=True,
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


def _check_names(script: Path, fields: dict[Any, Any]) -> None:
    # A whole recipe is one mistake, whatever sections it has
    refused = ["tasks"] if "tasks" in fields else [f for f in fields if f not in _FIELDS]
    if refused:
        raise ValueError("\n".join(_why_refused(script, str(name)) for name in refused))
    if "cmd" not in fields:
        raise ValueError(f"{script}: a script must have a 'cmd' field")


def _why_refused(script: Path, name: str) -> str:
    can_have = ", ".join(f"'{field}'" for field in _FIELDS)
    reason = _WHY_NOT.get(name, f"It can have {can_have}")
    return f"{script}: a script cannot have '{name}'. {reason}"


def _with_definitions_in_full(script: Path, fields: dict[Any, Any]) -> dict[Any, Any]:
    """
    The fields, with each interpreter that is only a command as a definition. In
    a task it would be the name of one that the recipe defines.

    Raises:
    ValueError: If the runner or an interpreter is not a valid definition
    """
    fields = _with_interpreter_in_full(script, fields, "interpreter")
    if "runner" in fields:
        runner = fields["runner"]
        if not isinstance(runner, dict):
            raise ValueError(
                f"{script}: 'runner' must be a definition, such as "
                "{ type: containerised, engine: docker, image: 'python:3.14' }"
            )
        runner = _with_interpreter_in_full(script, runner, "runner.interpreter")
        fields = {**fields, "runner": runner}

    for validator in script_definitions_validators():
        error = best_match(validator.iter_errors(fields))
        if error is not None:
            raise ValueError(schema_error_message(error, script))
    return fields


def _with_interpreter_in_full(
    script: Path, fields: dict[Any, Any], where: str
) -> dict[Any, Any]:
    if "interpreter" not in fields:
        return fields

    interpreter = fields["interpreter"]
    if isinstance(interpreter, str):
        interpreter = {"cmd": interpreter}
    if not isinstance(interpreter, dict) or "use" in interpreter:
        raise ValueError(
            f"{script}: '{where}' must be a command, such as 'python3', or "
            "define one with 'cmd', and optionally 'ext' and 'preamble'"
        )
    return {**fields, "interpreter": interpreter}


def _check_values(script: Path, fields: dict[Any, Any]) -> None:
    """
    Check the fields as those of a task in a recipe, but report them as they are
    in the script.
    """
    task = ("tasks", script.name)
    validator = merged_tree_validator()
    error = best_match(validator.iter_errors({"tasks": {script.name: fields}}))
    if error is not None:
        raise ValueError(schema_error_message(error, script, within=task))


def _check_templates(script: Path, fields: dict[Any, Any]) -> None:
    refs = collect_template_refs(fields)
    refused = [
        f"{script}: a script cannot use '{prefix}.{name}'. {reason}"
        for prefix, reason in _WHY_NOT_IN_TEMPLATES.items()
        for name in sorted(refs[prefix])
    ]
    if refused:
        raise ValueError("\n".join(refused))
