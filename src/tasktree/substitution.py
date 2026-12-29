"""
Finds the output that a dependency reference names, and fills in arguments in
text that is not rendered with Jinja.
"""

import re
from collections.abc import Callable
from typing import Any

# Pattern matches: {{ prefix.name }} with optional whitespace
# Groups: (1) prefix (var|arg|env|tt), (2) name (any non-whitespace chars, supports arbitrary Unicode including emojis)
PLACEHOLDER_PATTERN = re.compile(
    r"\{\{\s*(var|arg|env|tt)\.([^\s}]+)\s*}}"
)


def substitute_arguments(text: str, args: dict[str, Any]) -> str:
    """
    Substitute {{ arg.name }} placeholders with argument values.

    Args:
    text: Text containing {{ arg.name }} placeholders
    args: Dictionary mapping argument names to their values

    Returns:
    Text with all {{ arg.name }} placeholders replaced

    Raises:
    ValueError: If a referenced argument is not provided
    """

    def replace_match(match: re.Match) -> str:
        prefix = match.group(1)
        name = match.group(2)

        # Only substitute arg: placeholders
        if prefix != "arg":
            return match.group(0)  # Return unchanged

        if name not in args:
            raise ValueError(
                f"Argument '{name}' is not defined. "
                f"Required arguments must be provided."
            )

        # Convert to string (lowercase for booleans to match YAML/shell conventions)
        value = args[name]
        if isinstance(value, bool):
            return str(value).lower()
        return str(value)

    return PLACEHOLDER_PATTERN.sub(replace_match, text)


def dependency_output_path(
    dep_task_name: str,
    output_name: str,
    current_task_name: str,
    current_task_deps: list[str],
    resolved_tasks: dict[str, Any],
    render_output: Callable[[str, Any], str] | None = None,
) -> str:
    """
    The path that ``{{ dep.<task>.outputs.<name> }}`` stands for.

    Args:
    dep_task_name: The task it names
    output_name: The output it names
    current_task_name: The task it is written in (for error messages)
    current_task_deps: The dependencies of the task it is written in
    resolved_tasks: The tasks before that one, by name
    render_output: Renders the dependency's output path, given the path and the
    dependency's Task. Without it the path is used as it stands.

    Raises:
    ValueError: If the task doesn't exist, isn't a dependency, or doesn't have
    the named output
    """
    if dep_task_name not in resolved_tasks:
        raise ValueError(
            f"Task '{current_task_name}' references output from unknown task '{dep_task_name}'.\n"
            f"Check the task name in {{{{ dep.{dep_task_name}.outputs.{output_name} }}}}"
        )

    if dep_task_name not in current_task_deps:
        raise ValueError(
            f"Task '{current_task_name}' references output from '{dep_task_name}' "
            f"but does not list it as a dependency.\n"
            f"Add '{dep_task_name}' to the deps list:\n"
            f"  deps: [{', '.join(current_task_deps + [dep_task_name])}]"
        )

    dep_task = resolved_tasks[dep_task_name]

    if output_name not in dep_task._output_map:
        available = list(dep_task._output_map.keys())
        available_msg = (
            ", ".join(available)
            if available
            else "(none - all outputs are anonymous)"
        )
        raise ValueError(
            f"Task '{current_task_name}' references output '{output_name}' "
            f"from task '{dep_task_name}', but '{dep_task_name}' has no output named '{output_name}'.\n"
            f"Available named outputs in '{dep_task_name}': {available_msg}\n"
            f"Hint: Define named outputs like: outputs: [{{ {output_name}: 'path/to/file' }}]"
        )

    path = dep_task._output_map[output_name]
    return render_output(path, dep_task) if render_output else path
