"""Task and argument hashing for incremental execution.

Provides functions to compute deterministic hashes of task definitions,
arguments, and runner configurations. These hashes are used to detect
changes that require task re-execution in the incremental build system.
"""

import hashlib
import json
from typing import Any, Optional

from tasktree.arg_names import without_short_name


def _arg_sort_key(arg: str | dict[str, Any]) -> str:
    """
    Extract the sort key from an arg for deterministic hashing.

    Args:
    arg: Either a string arg or dict arg specification

    Returns:
    The argument name to use as a sort key
    """
    if isinstance(arg, dict):
        # Dict args have exactly one key - the argument name
        # This is validated by parse_arg_spec in parser.py
        return next(iter(arg.keys()))
    return arg


def _normalize_choices_lists(
    args: list[str | dict[str, Any]],
) -> list[str | dict[str, Any]]:
    """
    Normalize argument choices lists by sorting them for deterministic hashing.

    Args:
    args: List of argument specifications (strings or dicts)

    Returns:
    List of argument specs with sorted choices lists

    """
    normalized_args = []
    for arg in args:
        if isinstance(arg, dict):
            # Deep copy and sort choices if present
            normalized = {}
            for key, value in arg.items():
                if isinstance(value, dict) and "choices" in value:
                    normalized[key] = {
                        **value,
                        "choices": sorted(value["choices"], key=str),
                    }
                else:
                    normalized[key] = value
            normalized_args.append(normalized)
        else:
            normalized_args.append(arg)

    return normalized_args


def _without_short_name(arg: str | dict[str, Any]) -> str | dict[str, Any]:
    """
    An argument without its short name, which only changes what can be typed on
    the command line.
    """
    if isinstance(arg, str):
        return without_short_name(arg)
    return {without_short_name(name): config for name, config in arg.items()}


def without_description(arg: str | dict[str, Any]) -> str | dict[str, Any]:
    """
    An argument without its description, which only says what it is for.

    One that has nothing else is the same argument as its name alone.
    """
    if isinstance(arg, str):
        return arg
    name, config = next(iter(arg.items()))
    if "desc" not in config:
        return arg
    rest = {key: value for key, value in config.items() if key != "desc"}
    return {name: rest} if rest else name


def _what_matters_of_args(
    args: list[str | dict[str, Any]],
) -> list[str | dict[str, Any]]:
    """
    The arguments without what cannot change how the task runs.
    """
    return [
        _without_short_name(without_description(arg))
        for arg in _normalize_choices_lists(args)
    ]


def _serialize_outputs_for_hash(outputs: list[str | dict[str, str]]) -> list[str]:
    """
    Serialize outputs to consistent list of strings for hashing.

    Converts both named outputs (dicts) and anonymous outputs (strings)
    into a consistent, sortable format.

    Args:
    outputs: List of output specifications (strings or dicts)

    Returns:
    List of serialized output strings in sorted order

    Example:
    >>> _serialize_outputs_for_hash(["file.txt", {"bundle": "app.js"}])
    ['bundle:app.js', 'file.txt']
    """
    serialized = []
    for output in outputs:
        if isinstance(output, str):
            # Anonymous output: just the path
            serialized.append(output)
        elif isinstance(output, dict):
            # Named output: serialize as "name:path" for each entry
            # Sort dict items for consistent ordering
            for name, path in sorted(output.items()):
                serialized.append(f"{name}:{path}")
    return sorted(serialized)


def hash_task(
    cmd: str,
    outputs: list[str | dict[str, str]],
    working_dir: str,
    args: list[str | dict[str, Any]],
    env: str = "",
    deps: list[str | dict[str, Any]] | None = None,
    interpreter: str = "",
    referenced_values: dict[str, str] | None = None,
) -> str:
    """
    Hash task definition including dependencies.

    Args:
    cmd: Task command
    outputs: Task outputs (strings or named dicts)
    working_dir: Working directory
    args: Task argument specifications
    env: Runner name
    deps: Dependency specifications (optional, for dependency hash)
    interpreter: Resolved interpreter identity (cmd/ext/preamble) as a string
    referenced_values: Resolved values of the var.*/env.* references in the
    task's definition, so a task re-runs when a value it depends on changes
    even though its command text did not

    Returns:
    8-character hash of task definition
    """
    data = {
        "cmd": cmd,
        "outputs": _serialize_outputs_for_hash(outputs),
        "working_dir": working_dir,
        "args": sorted(_what_matters_of_args(args), key=_arg_sort_key),
        "env": env,
        "interpreter": interpreter,
    }

    # Only when there is something to record, so tasks that reference no
    # variables or environment keep the hash they already have
    if referenced_values:
        data["referenced_values"] = dict(sorted(referenced_values.items()))

    # Include dependency invocation signatures if provided
    if deps is not None:
        # Normalize deps for hashing using JSON serialization for consistency
        normalized_deps = []
        for dep in deps:
            if isinstance(dep, str):
                # Simple string dependency
                normalized_deps.append(dep)
            elif isinstance(dep, dict):
                # Dict dependency with args - normalize to canonical form
                # Sort the dict to ensure consistent hashing
                normalized_deps.append(dict(sorted(dep.items())))
            else:
                normalized_deps.append(dep)
        # Sort using JSON serialization for consistent ordering
        data["deps"] = sorted(
            normalized_deps,
            key=lambda x: json.dumps(x, sort_keys=True) if isinstance(x, dict) else x,
        )

    serialized = json.dumps(data, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode()).hexdigest()[:8]


def hash_args(args_dict: dict[str, Any]) -> str:
    """
    Hash task argument values for cache key generation.

    Args:
        args_dict: Dictionary mapping argument names to their values

    Returns:
        8-character hash of the argument dictionary

    """
    serialized = json.dumps(args_dict, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode()).hexdigest()[:8]


def hash_runner_definition(env) -> str:
    """
    Hash runner definition fields that affect task execution.

    Args:
    env: Runner to hash

    Returns:
    16-character hash of runner definition
    """
    interpreter_data = None
    if env.interpreter is not None:
        interpreter_data = {
            "cmd": env.interpreter.cmd,
            "ext": env.interpreter.ext,
            "preamble": env.interpreter.preamble,
        }

    data = {
        "interpreter": interpreter_data,
        "kind": type(env).__name__,
        "working_dir": env.working_dir,
        **env.hash_fields(),
    }
    serialized = json.dumps(data, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode()).hexdigest()[:16]


def make_cache_key(task_hash: str, args_hash: Optional[str] = None) -> str:
    """
    Combine task and argument hashes into a cache key.

    Args:
        task_hash: Hash of the task definition
        args_hash: Optional hash of task arguments

    Returns:
        Combined cache key string in format "task_hash__args_hash" or just "task_hash"

    """
    if args_hash:
        return f"{task_hash}__{args_hash}"
    return task_hash
