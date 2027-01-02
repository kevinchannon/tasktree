"""
The JSON schemas tasktree validates recipes against.

``schema/tasktree-schema.json`` describes a recipe *file*, which is what
editors validate as the user types. What tasktree validates at runtime is the
tree left after imports have been merged away, and that differs in exactly two
ways: imported definitions carry namespaced (dotted) names, and no ``imports``
key survives. ``merged_tree_schema`` derives the second schema from the first
so the two cannot drift apart. ``script_schema`` does the same for ad hoc
scripts, which have the fields of one task.
"""

import copy
import datetime
import json
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from tasktree.arg_names import split_declared_name

if TYPE_CHECKING:
    from jsonschema import ValidationError

SCHEMA_FILENAME = "tasktree-schema.json"

# Name-keyed sections use these patterns to forbid dots in locally-defined
# names. In a merged tree dots are how a namespace is spelled, and names are
# not the schema's business at all: the merge reports a bad local name against
# the file that defined it, and does so lazily, so a name nothing references
# never breaks a run. The rewritten patterns therefore accept any name and
# exist only to route each value to its schema -- except that 'default' must
# keep failing to match, since there it declares the default runner or
# interpreter rather than naming one. Every patternProperties key in the file
# schema must appear here -- see _rewrite_name_patterns.
_NAMESPACED_NAME_PATTERNS = {
    r"^[^.]+$": r"^.*$",
    r"^(?!default$)[^.]+$": r"^(?!default$).*$",
}


def schema_candidates() -> tuple[Path, ...]:
    """
    Where the recipe file schema may live, most-installed first.

    The schema is authored at the repository root so the raw-GitHub URL in the
    READMEs -- the one users point their editors at -- keeps working. The wheel
    build force-includes it under the package (see pyproject.toml), which is
    where an installed tasktree finds it; a source checkout falls back to the
    authored copy.
    """
    return (
        Path(__file__).parent / "schema" / SCHEMA_FILENAME,
        Path(__file__).parents[2] / "schema" / SCHEMA_FILENAME,
    )


def schema_path() -> Path:
    """
    Locate the recipe file schema.

    Raises:
    FileNotFoundError: If no copy is present, which means a broken install
    """
    for candidate in schema_candidates():
        if candidate.is_file():
            return candidate
    searched = ", ".join(str(path) for path in schema_candidates())
    raise FileNotFoundError(
        f"Recipe schema {SCHEMA_FILENAME} not found (looked in: {searched}). "
        f"This tasktree installation is incomplete."
    )


@lru_cache(maxsize=1)
def load_file_schema() -> dict[str, Any]:
    """
    Load the recipe file schema, which describes a single recipe file as the
    user authors it. Cached: it is read on every parse and never changes
    within a run.

    The cache hands every caller the *same* dict, so a caller that mutates
    it changes the schema for the whole process. Nothing does: the one
    transform, ``merged_tree_schema``, deep-copies first. Copy before
    mutating, or the next parse validates against your edit.
    """
    # Explicit UTF-8: the default is locale-dependent, and cp1252 on Windows
    return json.loads(schema_path().read_text(encoding="utf-8"))


def merged_tree_schema(file_schema: dict[str, Any]) -> dict[str, Any]:
    """
    Derive the merged-tree schema from the recipe file schema.

    Args:
    file_schema: The parsed contents of schema/tasktree-schema.json

    Returns:
    A new schema describing a merged recipe tree. The input is not modified.

    Raises:
    ValueError: If the file schema contains a name pattern the transform does
    not know how to namespace, which would silently reject valid imported
    names
    """
    schema = copy.deepcopy(file_schema)
    _rewrite_name_patterns(schema)
    _forbid_imports(schema)
    _allow_empty_tree(schema)
    return schema


def _forbid_imports(schema: dict[str, Any]) -> None:
    """
    Drop 'imports' from the schema, in place.

    The merge consumes every import, so a surviving 'imports' key is a merge
    bug rather than a recipe error. Removing the property is enough to reject
    it: the top level is additionalProperties: false.
    """
    schema.get("properties", {}).pop("imports", None)


def _allow_empty_tree(schema: dict[str, Any]) -> None:
    """
    Drop the "at least one section" requirement, in place.

    An empty recipe is valid to tt, and the file schema's requirement is
    editor guidance for someone writing a file from scratch -- not something
    a merged tree has to satisfy.
    """
    schema.pop("anyOf", None)


@lru_cache(maxsize=1)
def merged_tree_validator() -> Any:
    """
    The validator for a merged recipe tree, built once.

    Both halves of building it are pure functions of a cached input -- the
    file schema is cached, deriving the merged-tree schema from it is
    deterministic -- but neither was cached, so every parse deep-copied the
    schema and recompiled the validator. The LSP parses often enough for
    that to be worth avoiding.

    Returns:
    A ``jsonschema`` validator. Shared, like the schema behind it: validating
    does not mutate it, but do not edit its ``schema`` in place.
    """
    import jsonschema

    return jsonschema.Draft7Validator(merged_tree_schema(load_file_schema()))


@lru_cache(maxsize=1)
def config_runner_validator() -> Any:
    """
    The validator for the default runner a machine config file declares.

    A config file is not a recipe, but the runner in it is a runner, so it is
    held to the same definition. The wrapper keeps error locations spelled as
    the file spells them ('runners.default.volumes').
    """
    import jsonschema

    return jsonschema.Draft7Validator(
        {
            "properties": {
                "runners": {"properties": {"default": {"$ref": "#/$defs/runnerDef"}}}
            },
            "$defs": load_file_schema()["$defs"],
        }
    )


# What a script can have, and how to describe it, as what the recipe schema says
# mentions things that a script does not have
_SCRIPT_FIELDS = {
    "desc": "What the script is for, shown by --help",
    "args": "Arguments of the script. Each one is a name, or an object with a single "
    "key (the name) and the argument's configuration",
    "runner": "What to run the script in: a container ('type: containerised' and "
    "'engine: docker') or a Nix devShell ('type: nix'). Relative paths to a "
    "'dockerfile', 'context' or 'flake' start from the script's folder",
    "interpreter": "What runs 'cmd': a command, such as 'python3', or a definition "
    "with 'cmd', and optionally 'ext' and 'preamble'",
    "cmd": "What to run. Templates can use {{ arg.name }} for arguments, "
    "{{ env.NAME }} for environment variables and {{ tt.* }} for built-in variables",
}


def script_schema(file_schema: dict[str, Any]) -> dict[str, Any]:
    """
    Derive the schema for ad hoc scripts from the recipe file schema.

    It refers to nothing outside itself, so a copy of it works offline.

    Args:
    file_schema: The parsed contents of schema/tasktree-schema.json

    Returns:
    A new schema. The input is not modified.
    """
    recipe = copy.deepcopy(file_schema)
    (task,) = recipe["properties"]["tasks"]["patternProperties"].values()
    definitions = recipe["$defs"]

    # A script has nothing to refer to by name, so text is always a command. This
    # is not a 'oneOf', as the error for one only lists the forms it can take
    definitions["interpreterDef"]["type"] = ["string", "object"]
    # Editors name what they expected by its title, or else as it is in '$defs'
    definitions["interpreterDef"]["title"] = "command or interpreter definition"
    definitions["runnerDef"]["title"] = "runner definition"
    interpreter = {"$ref": "#/$defs/interpreterDef"}
    definitions["runnerDef"]["properties"]["interpreter"] = interpreter

    fields = {
        **task["properties"],
        "runner": {"$ref": "#/$defs/runnerDef"},
        "interpreter": interpreter,
    }
    return {
        "$schema": recipe["$schema"],
        "title": "Task Tree Ad Hoc Script Schema",
        "description": "Schema for scripts that Task Tree runs with 'tt -a <script>'",
        "type": "object",
        "properties": {
            name: {**fields[name], "description": description}
            for name, description in _SCRIPT_FIELDS.items()
        },
        "required": ["cmd"],
        "additionalProperties": False,
        "$defs": definitions,
    }


def script_schema_text() -> str:
    """
    The schema for ad hoc scripts, as it is published for editors to use.
    """
    return json.dumps(script_schema(load_file_schema()), indent=2) + "\n"


@lru_cache(maxsize=1)
def script_validator() -> Any:
    """
    The validator for an ad hoc script, as it is written.
    """
    import jsonschema

    return jsonschema.Draft7Validator(script_schema(load_file_schema()))


def schema_error_message(
    error: "ValidationError", recipe_path: Path, within: tuple[str, ...] = ()
) -> str:
    """
    Render a schema validation failure as something a recipe author can act on.

    jsonschema's own message dumps the failing subschema, which for a recipe
    means pages of JSON. This keeps the part that identifies the problem and
    says where it is in the recipe's own terms.

    Args:
    error: The validation error, ideally from jsonschema's best_match
    recipe_path: Path of the recipe being validated, for the message
    within: Where what was validated would be in a recipe, if it is only a part of
    one, so that it gets the same advice. The location does not include it

    Returns:
    A one-or-two-line message naming the file, the location and the problem
    """
    location = _recipe_location(list(error.absolute_path))
    where = f"{recipe_path}: {location}" if location else str(recipe_path)
    path_in_recipe = [*within, *error.absolute_path]
    message = f"{where}: {_plain_reason(error, path_in_recipe)}"
    hint = _remediation_hint(error, path_in_recipe)
    return f"{message}\n{hint}" if hint else message


def _remediation_hint(error: "ValidationError", path: list[str | int]) -> str:
    """
    Tasktree-specific advice for mistakes the schema can only describe.

    The schema knows `args` must be an array; it cannot know that writing it
    as a mapping is the common slip, nor show the list form. Hand-written
    checks used to carry advice like this, so it lives here as they retire.
    """
    # YAML also has dates, and what was written is lost once it has read one
    if isinstance(error.instance, datetime.date):
        return "Put the date in quotes."

    # A task's args, and only those: a runner's 'args' is a mapping of build
    # arguments, so this advice would contradict the error it follows. An
    # inline runner under a task puts 'args' deeper than three segments,
    # which is why the length is pinned rather than just the first key.
    is_task_args = len(path) == 3 and path[0] == "tasks" and path[-1] == "args"
    if is_task_args and error.validator == "type":
        example = "name"
        if isinstance(error.instance, dict) and error.instance:
            example = str(next(iter(error.instance)))
        return (
            f"Arguments are a list, one entry per line:\n"
            f"  args:\n"
            f"    - {example}: {{ type: str }}"
        )
    return ""


def _recipe_location(path: list[str | int]) -> str:
    """
    Describe where the error is, the way the recipe is written: dotted for
    mapping keys, indexed for list entries, bracketed for names that already
    contain dots ('tasks[\'build.release\']').
    """
    location = ""
    for part in path:
        if isinstance(part, int):
            location += f"[{part}]"
        elif "." in part:
            location += f"['{part}']"
        else:
            location += f".{part}" if location else part
    return location


def _plain_reason(error: "ValidationError", path: list[str | int]) -> str:
    """
    The reason a value was rejected, without schema internals.

    Some constructs need rewording; the rest of jsonschema's messages are
    already plain enough ("'cmd' is a required property").
    """
    if name_reason := _arg_name_reason(error, path):
        return name_reason
    if error.validator in {"oneOf", "anyOf"}:
        return _accepted_forms_reason(error)
    if error.validator == "not":
        return _wrong_kind_reason(error)
    return error.message


def _arg_name_reason(error: "ValidationError", path: list[str | int]) -> str:
    """
    What is wrong with the name of the task argument the error is about, or an
    empty string if that is not the problem.

    The schema can only quote the pattern that the name does not match.
    """
    if len(path) != 4 or path[0] != "tasks" or path[2] != "args":
        return ""

    arg = error.instance
    if isinstance(arg, dict) and len(arg) == 1:
        arg = next(iter(arg))
        named = {arg: {}}
    else:
        named = arg
    if not isinstance(arg, str):
        return ""

    try:
        split_declared_name(named)
    except ValueError as e:
        return str(e)
    return ""


def _short(value: Any, limit: int = 120) -> str:
    """
    A value's repr, kept to a length a person will read.

    The offending value may be an entire task, and quoting all of it back
    reintroduces the wall of output this module exists to replace.

    Args:
    value: The value to describe
    limit: Longest repr to show in full

    Returns:
    The repr, truncated with an ellipsis if it was longer
    """
    shown = repr(value)
    return shown if len(shown) <= limit else f"{shown[: limit - 1]}…"


def _accepted_forms_reason(error: "ValidationError") -> str:
    """
    Reword "is not valid under any of the given schemas", which jsonschema
    follows with every branch's full JSON.

    The branch descriptions are the useful part -- and the *enclosing*
    schema's description must not be used instead, since for a name-keyed
    section it describes the key rather than the value.
    """
    branches = error.schema.get(error.validator, []) if isinstance(error.schema, dict) else []
    forms = [
        branch["description"]
        for branch in branches
        if isinstance(branch, dict) and branch.get("description")
    ]
    if forms:
        return (
            f"{_short(error.instance)} is not valid here. "
            f"Expected one of: {'; '.join(forms)}"
        )
    return f"{_short(error.instance)} is not one of the accepted forms here"


def _wrong_kind_reason(error: "ValidationError") -> str:
    """
    Reword "should not be valid under {'required': [...]}".

    The schema uses 'not: {required: [...]}' to keep fields off runners that
    have no use for them. Usually the runner's 'type' is what rules the field
    out; where it is something else, the schema says so in a 'description'
    beside the 'not'.
    """
    negated = error.validator_value if isinstance(error.validator_value, dict) else {}
    forbidden = negated.get("required", [])
    named = ", ".join(f"'{key}'" for key in forbidden)
    reason = error.schema.get("description") if isinstance(error.schema, dict) else None
    if reason:
        return f"{named} is not valid here. {reason}"
    return (
        f"{named} is not valid for this runner's type. Set 'type' (and "
        f"'engine' for containerised runners) to a kind that supports it."
    )


def _rewrite_name_patterns(node: Any) -> None:
    """
    Replace every patternProperties name pattern with its namespaced form,
    in place, anywhere in the schema tree.
    """
    if isinstance(node, dict):
        patterns = node.get("patternProperties")
        if isinstance(patterns, dict):
            node["patternProperties"] = {
                _namespaced_pattern(pattern): subschema
                for pattern, subschema in patterns.items()
            }
        for value in node.values():
            _rewrite_name_patterns(value)
    elif isinstance(node, list):
        for item in node:
            _rewrite_name_patterns(item)


def _namespaced_pattern(pattern: str) -> str:
    if pattern not in _NAMESPACED_NAME_PATTERNS:
        raise ValueError(
            f"Recipe schema uses an unrecognised name pattern {pattern!r}. "
            f"The merged-tree schema must namespace it, otherwise imported "
            f"definitions would be rejected. Add it to "
            f"_NAMESPACED_NAME_PATTERNS in recipe_schema.py."
        )
    return _NAMESPACED_NAME_PATTERNS[pattern]
