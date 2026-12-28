"""
Dependency resolution using topological sorting.
"""

import graphlib
import re
from collections.abc import Callable
from typing import Any

from tasktree.hasher import hash_args
from tasktree.parser import (
    ArgSpec,
    Recipe,
    Task,
    DependencyInvocation,
    InvalidDependencyValue,
    dependency_value,
    host_builtin_variables,
    parse_arg_spec,
    parse_dependency_spec,
)
from tasktree.raw_merge import dep_task_names
from tasktree.rendering import map_strings, render
from tasktree.substitution import substitute_arguments
from tasktree.task_config import build_dependency_arg_config


def _get_exported_arg_names(task: Task) -> set[str]:
    """
    Extract names of exported arguments from a task.

    Exported arguments are identified by the '$' prefix in their definition.

    Args:
    task: Task to extract exported arg names from

    Returns:
    Set of exported argument names (without the '$' prefix)

    Example:
    Task with args: ["$server", "port"]
    Returns: {"server"}
    """
    if not task.args:
        return set()

    exported = set()
    for arg_spec in task.args:
        if isinstance(arg_spec, str):
            # Simple string format: "$argname" or "argname"
            if arg_spec.startswith("$"):
                exported.add(arg_spec[1:])  # Remove '$' prefix
        elif isinstance(arg_spec, dict):
            # Dictionary format: {"$argname": {...}} or {"argname": {...}}
            for arg_name in arg_spec.keys():
                if arg_name.startswith("$"):
                    exported.add(arg_name[1:])  # Remove '$' prefix

    return exported


def resolve_dependency_invocation(
    dep_spec: str | dict[str, Any],
    parent_task_name: str,
    parent_args: dict[str, Any],
    parent_exported_args: set[str],
    recipe: Recipe,
) -> DependencyInvocation:
    """
    Fill in the templates in a dependency's arguments, and parse the result.

    The arguments can use the parent task's arguments, recipe variables,
    environment variables and most built-in variables. parse_dependency_spec then
    converts and validates them.

    Args:
    dep_spec: Dependency specification (str or dict with task name and args)
    parent_task_name: Name of the parent task (for error messages)
    parent_args: Parent task's argument values (for template substitution)
    parent_exported_args: Set of parent's exported argument names
    recipe: Recipe containing task definitions

    Returns:
    DependencyInvocation with typed, validated arguments

    Raises:
    ValueError: If template substitution fails, argument validation fails,
    or dependency task doesn't exist

    Examples:
    Simple string:
    >>> resolve_dependency_invocation("build", "test", {}, set(), recipe)
    DependencyInvocation("build", None)

    Literal arguments (no templates):
    >>> resolve_dependency_invocation({"build": ["debug"]}, "test", {}, set(), recipe)
    DependencyInvocation("build", {"mode": "debug"})

    Template substitution:
    >>> resolve_dependency_invocation(
    ...     {"build": ["{{ arg.env }}"]},
    ...     "test",
    ...     {"env": "production"},
    ...     set(),
    ...     recipe
    ... )
    DependencyInvocation("build", {"mode": "production"})
    """
    filled_in = _fill_in_dependency_args(
        dep_spec, parent_task_name, parent_args, parent_exported_args, recipe
    )
    try:
        invocation = parse_dependency_spec(filled_in, recipe)
        _check_dependency_args(invocation, recipe)
    except InvalidDependencyValue as e:
        raise ValueError(f"Task '{parent_task_name}': {e}") from e
    return invocation


def _fill_in_dependency_args(
    dep_spec: str | dict[str, Any],
    parent_task_name: str,
    parent_args: dict[str, Any],
    parent_exported_args: set[str],
    recipe: Recipe,
) -> str | dict[str, Any]:
    """
    The dependency specification with the templates in its arguments filled in.
    """
    # Anything of another shape is for parse_dependency_spec to accept or refuse
    if not isinstance(dep_spec, dict) or len(dep_spec) != 1:
        return dep_spec

    context = build_dependency_arg_config(
        variables=recipe.evaluated_variables,
        variable_templates=recipe.variable_templates,
        args=parent_args,
        exported_args=parent_exported_args,
        builtins={
            **host_builtin_variables(recipe.project_root, recipe.recipe_path),
            "task_name": parent_task_name,
        },
    )

    def fill(value: str) -> str:
        return _render_dependency_arg(value, parent_task_name, context)

    task_name, arg_spec = next(iter(dep_spec.items()))
    return {task_name: map_strings(arg_spec, fill)}


def _check_dependency_args(invocation: DependencyInvocation, recipe: Recipe) -> None:
    """
    Check that a dependency is given values that its arguments allow.

    Not part of parse_dependency_spec, because --tree uses that on arguments
    whose templates are not filled in.
    """
    task = recipe.get_task(invocation.task_name)
    if task is None or not invocation.args:
        return

    for spec in map(parse_arg_spec, task.args):
        if spec.name in invocation.args:
            _check_dependency_value(
                invocation.task_name, spec, invocation.args[spec.name]
            )


def _check_dependency_value(task_name: str, spec: ArgSpec, value: Any) -> None:
    """
    Check one value against the argument's choices, or its min and max.

    A value can be of another type than the argument, such as a number written
    without quotes for a str argument. It is converted from text, as it would be
    on the command line, because converting 1.5 itself to an int gives 1.
    """
    if spec.choices is None and spec.min_val is None and spec.max_val is None:
        return

    # This refuses a value outside min and max
    typed = dependency_value(task_name, spec, str(value))
    if spec.choices is not None and typed not in spec.choices:
        raise InvalidDependencyValue(
            task_name,
            spec.name,
            f"{value!r}\nValid choices: {', '.join(map(repr, spec.choices))}",
        )


def _render_dependency_arg(
    value: str, parent_task_name: str, context: dict[str, Any]
) -> str:
    """
    Fill in the templates in one argument that a task passes to a dependency.
    """
    try:
        return render(value, context, parent_task_name)
    except ValueError as e:
        raise ValueError(
            f"Task '{parent_task_name}': cannot fill in an argument for a dependency\n"
            f"Template: {value}\n"
            f"Error: {e}"
        ) from e


class CycleError(Exception):
    """
    Raised when a dependency cycle is detected.
    """

    pass


class TaskNotFoundError(Exception):
    """
    Raised when a task dependency doesn't exist.
    """

    pass


class TaskNode:
    """
    Represents a node in the dependency graph (task + arguments).

    Each node represents a unique invocation of a task with specific arguments.
    Tasks invoked with different arguments are considered different nodes.
    """

    def __init__(self, task_name: str, args: dict[str, Any] | None = None):
        """
        """
        self.task_name = task_name
        self.args = args  # Keep None as None

    def __hash__(self):
        """
        Hash based on task name and sorted args.
        """
        # Treat None and {} as equivalent for hashing
        if not self.args:
            return hash(self.task_name)
        args_hash = hash_args(self.args)
        return hash((self.task_name, args_hash))

    def __eq__(self, other):
        """
        Equality based on task name and args.
        """
        if not isinstance(other, TaskNode):
            return False
        # Treat None and {} as equivalent
        self_args = self.args if self.args else {}
        other_args = other.args if other.args else {}
        return self.task_name == other.task_name and self_args == other_args

    def __repr__(self):
        """
        """
        if not self.args:
            return f"TaskNode({self.task_name})"
        args_str = ", ".join(f"{k}={v}" for k, v in sorted(self.args.items()))
        return f"TaskNode({self.task_name}, {{{args_str}}})"

    def __str__(self):
        """
        """
        if not self.args:
            return self.task_name
        args_str = ", ".join(f"{k}={v}" for k, v in sorted(self.args.items()))
        return f"{self.task_name}({args_str})"


def _check_dependencies_exist(task: Task, recipe: Recipe) -> None:
    """
    Raise TaskNotFoundError if a task depends on one that is not in the recipe.
    """
    for name in dep_task_names(task.deps):
        if name not in recipe.tasks:
            raise TaskNotFoundError(
                f"Task '{task.name}' depends on '{name}', which does not exist"
            )


def resolve_execution_order(
    recipe: Recipe, target_task: str, target_args: dict[str, Any] | None = None
) -> list[tuple[str, dict[str, Any]]]:
    """
    Resolve execution order for a task and its dependencies.

    Args:
    recipe: Parsed recipe containing all tasks
    target_task: Name of the task to execute
    target_args: Arguments for the target task (optional)

    Returns:
    List of (task_name, args_dict) tuples in execution order (dependencies first)

    Raises:
    TaskNotFoundError: If target task or any dependency doesn't exist
    CycleError: If a dependency cycle is detected
    """
    if target_task not in recipe.tasks:
        raise TaskNotFoundError(f"Task not found: {target_task}")

    # Build dependency graph using TaskNode objects
    graph: dict[TaskNode, set[TaskNode]] = {}

    # Track seen nodes to detect duplicates
    seen_invocations: dict[
        tuple[str, str], TaskNode
    ] = {}  # (task_name, args_hash) -> node

    def get_or_create_node(task_name: str, args: dict[str, Any] | None) -> TaskNode:
        """Get existing node or create new one for this invocation."""
        args_hash = hash_args(args) if args else ""
        key = (task_name, args_hash)

        if key not in seen_invocations:
            seen_invocations[key] = TaskNode(task_name, args)
        return seen_invocations[key]

    def build_graph(node: TaskNode) -> None:
        """Recursively build dependency graph with template substitution."""
        if node in graph:
            # Already processed
            return

        task = recipe.tasks[node.task_name]
        _check_dependencies_exist(task, recipe)

        # Get parent task's exported argument names
        parent_exported_args = _get_exported_arg_names(task)

        # Parse and normalize dependencies with template substitution
        dep_nodes = set()
        for dep_spec in task.deps:
            # Resolve dependency specification with parent context
            dep_inv = resolve_dependency_invocation(
                dep_spec,
                parent_task_name=node.task_name,
                parent_args=node.args or {},
                parent_exported_args=parent_exported_args,
                recipe=recipe,
            )

            # Create or get node for this dependency invocation
            dep_node = get_or_create_node(dep_inv.task_name, dep_inv.args)
            dep_nodes.add(dep_node)

        # Add task to graph with its dependency nodes
        graph[node] = dep_nodes

        # Recursively process dependencies
        for dep_node in dep_nodes:
            build_graph(dep_node)

    # Create root node for target task
    root_node = get_or_create_node(target_task, target_args)

    # Build graph starting from target task
    build_graph(root_node)

    # Use TopologicalSorter to resolve execution order
    try:
        sorter = graphlib.TopologicalSorter(graph)
        ordered_nodes = list(sorter.static_order())

        # Convert TaskNode objects to (task_name, args_dict) tuples
        return [(node.task_name, node.args) for node in ordered_nodes]
    except graphlib.CycleError as e:
        # The error's second argument is the loop it found. It lists each task
        # before the one that depends on it, so reversed it reads as the
        # recipe does. The arrow is ASCII because printing "→" fails, with a
        # traceback, where the output's encoding lacks it.
        loop = " -> ".join(str(node) for node in reversed(e.args[1]))
        raise CycleError(f"Dependencies form a loop: {loop}") from e


def resolve_dependency_output_references(
    recipe: Recipe,
    ordered_tasks: list[tuple[str, dict[str, Any]]],
    render_pattern: Callable[[str, Task, dict[str, Any]], str] | None = None,
) -> None:
    """
    Work out the paths behind each task's {{ dep.<task>.outputs.<name> }}.

    They are kept with the task, for the renderer to put in as data. Tasks are
    taken in dependency order, since one's outputs can name another's. This is
    also where a reference that cannot work is reported, before anything runs.

    An argument's default is the exception. It is needed as a value before its
    task is rendered, so the paths are put into its text here.

    Args:
    recipe: Recipe containing task definitions
    ordered_tasks: List of (task_name, args) tuples in topological order
    render_pattern: Renders a dependency's output path against that
    dependency's own invocation. Supplied by the executor, which owns
    rendering; without it paths are used as they stand.

    Raises:
    ValueError: If a reference cannot be resolved (missing task, missing
    output, task not in dependencies, a path that cannot be filled in, etc.)
    """
    from tasktree.substitution import (
        dependency_output_path,
        substitute_dependency_outputs,
    )

    resolved_tasks: dict[str, Task] = {}
    resolved_args: dict[str, dict[str, Any]] = {}

    def render_output(path: str, dep_task: Task) -> str:
        if render_pattern is None:
            return path
        try:
            return render_pattern(path, dep_task, resolved_args.get(dep_task.name))
        except ValueError as e:
            raise ValueError(
                f"Cannot work out the output '{path}' of task '{dep_task.name}': {e}"
            ) from e

    for task_name, task_args in ordered_tasks:
        task = recipe.tasks.get(task_name)
        if task is None:
            continue

        dep_task_names = [
            dep_spec if isinstance(dep_spec, str) else next(iter(dep_spec))
            for dep_spec in task.deps
        ]

        outputs: dict[str, dict[str, str]] = {}
        fields = [task.cmd, task.working_dir, task.inputs, task.outputs]
        for dep_name, output_name in _dependency_outputs_used(recipe, fields):
            outputs.setdefault(dep_name, {})[output_name] = dependency_output_path(
                dep_name,
                output_name,
                task_name,
                dep_task_names,
                resolved_tasks,
                render_output,
            )
        task.dependency_outputs = outputs

        for details in _argument_details(task):
            if isinstance(details.get("default"), str):
                details["default"] = substitute_dependency_outputs(
                    details["default"],
                    task_name,
                    dep_task_names,
                    resolved_tasks,
                    render_output,
                )

        resolved_tasks[task_name] = task
        resolved_args[task_name] = task_args or {}


_DEPENDENCY_OUTPUT = re.compile(r"(.+)\.outputs\.([A-Za-z_][A-Za-z0-9_]*)")


def _dependency_outputs_used(recipe: Recipe, node: Any) -> list[tuple[str, str]]:
    """The (task name, output name) pairs that part of a task refers to."""
    references = sorted(recipe.references(node)["dep"])
    matches = (_DEPENDENCY_OUTPUT.match(reference) for reference in references)
    return [(match[1], match[2]) for match in matches if match]


def _argument_details(task: Task) -> list[dict[str, Any]]:
    """The definitions of a task's arguments, of those that are more than a name."""
    return [
        details
        for arg_spec in task.args or ()
        if isinstance(arg_spec, dict)
        for details in arg_spec.values()
        if isinstance(details, dict)
    ]


def resolve_self_references(
    recipe: Recipe,
    ordered_tasks: list[tuple[str, dict[str, Any]]],
) -> None:
    """
    Resolve {{ self.inputs.name }} and {{ self.inputs.0 }} style references.

    This function walks through tasks and resolves self-references to task's own
    inputs/outputs. Supports both named access ({{ self.inputs.name }}) and
    positional access ({{ self.inputs.0 }}, {{ self.inputs.1 }}, etc.).

    Only argument defaults are resolved here. They are converted to their
    declared types while the CLI is still assembling arguments, before any
    task render, so they cannot wait for the renderer the way cmd and
    working_dir now do (slice 10c moves them).

    Must be called AFTER resolve_dependency_output_references() so that
    dependency outputs are already resolved in output paths.

    Args:
    recipe: Recipe containing task definitions
    ordered_tasks: List of (task_name, args) tuples in topological order

    Raises:
    ValueError: If self-reference cannot be resolved (missing name, out of bounds index, etc.)

    Example:
    If task.cmd contains "{{ self.inputs.src }}" and task has input {src: "*.txt"},
    it will be resolved to "*.txt" (literal string, no glob expansion).
    If task.cmd contains "{{ self.inputs.0 }}" and task has inputs ["*.txt", "*.md"],
    it will be resolved to "*.txt" (first input in YAML order).
    """
    from tasktree.substitution import substitute_self_references

    for task_name, task_args in ordered_tasks:
        task = recipe.tasks.get(task_name)
        if task is None:
            continue

        # cmd and working_dir are not resolved here: the executor renders
        # them with the self namespace in scope, against paths that are
        # already rendered. Substituting them textually first would inject
        # an unrendered path into text that is about to be rendered, so a
        # value containing a template would be executed as one.

        # Resolve self-references in argument defaults
        if task.args:
            for arg_spec in task.args:
                if isinstance(arg_spec, dict):
                    for arg_name, arg_details in arg_spec.items():
                        if isinstance(arg_details, dict) and "default" in arg_details:
                            if isinstance(arg_details["default"], str):
                                arg_details["default"] = substitute_self_references(
                                    arg_details["default"],
                                    task_name,
                                    task._input_map,
                                    task._output_map,
                                    task._indexed_inputs,
                                    task._indexed_outputs,
                                )


def get_implicit_inputs(
    recipe: Recipe,
    task: Task,
    task_args: dict[str, Any] | None = None,
    render_pattern: Callable[[str, Task, dict[str, Any]], str] | None = None,
) -> list[str]:
    """
    Get implicit inputs for a task based on its dependencies.

    Tasks automatically inherit inputs from dependencies:
    1. All outputs from dependency tasks become implicit inputs
    2. All inputs from dependency tasks that don't declare outputs are inherited
    3. If task uses a Docker environment, Docker artifacts become implicit inputs:
    - Dockerfile
    - .dockerignore (if present)
    - Special markers for context directory and base image digests

    Inherited paths are rendered using the resolved arguments of the
    *dependency's* invocation, not the dependent's, so that parameterised
    tasks (e.g. build with config=debug) produce the correct concrete paths.

    Args:
    recipe: Parsed recipe containing all tasks
    task: Task to get implicit inputs for
    task_args: Argument values for the current task execution (used to
               fill in templates in dependency arg specs)
    render_pattern: Renders one inherited pattern, given the dependency it
               came from and that dependency's arguments. Supplied by the
               executor, which owns rendering; without it only {{ arg.* }}
               is substituted, which is all this function could do before
               rendering moved to the point of use.

    Returns:
    List of glob patterns for implicit inputs, including Docker-specific markers
    """
    implicit_inputs = []
    parent_args = task_args or {}
    parent_exported_args = _get_exported_arg_names(task)

    # Inherit from dependencies
    for dep_spec in task.deps:
        # Resolve the dependency invocation, filling in any templates in the
        # dep's argument values.
        dep_inv = resolve_dependency_invocation(
            dep_spec,
            parent_task_name=task.name,
            parent_args=parent_args,
            parent_exported_args=parent_exported_args,
            recipe=recipe,
        )
        dep_task = recipe.tasks.get(dep_inv.task_name)
        if dep_task is None:
            continue

        # Build the args dict used to render output path templates.
        # dep_inv.args holds the explicitly passed args; fill in defaults
        # for any arg the dep task declares but the caller didn't override.
        dep_args: dict[str, Any] = {}
        if dep_task.args:
            for arg_spec in dep_task.args:
                parsed = parse_arg_spec(arg_spec)
                if parsed.default is not None:
                    dep_args[parsed.name] = parsed.default
        if dep_inv.args:
            dep_args.update(dep_inv.args)

        def _render(path: str, dep_task: Task = dep_task, dep_args=dep_args) -> str:
            # A pattern that cannot be resolved is inherited as it stands:
            # a dependency path naming an argument the caller never passed
            # should not fail the freshness check for the whole task.
            try:
                if render_pattern is not None:
                    return render_pattern(path, dep_task, dep_args)
                return substitute_arguments(path, dep_args)
            except (ValueError, KeyError):
                return path

        def _inherit(patterns: list) -> None:
            for pattern in patterns:
                if isinstance(pattern, str):
                    implicit_inputs.append(_render(pattern))
                elif isinstance(pattern, dict):
                    # Named input or output: inherit the path value(s)
                    implicit_inputs.extend(_render(v) for v in pattern.values())

        # A dependency passes down its outputs, or its inputs when it
        # declares no outputs: either way they are this task's inputs, and
        # are matched against the filesystem, so either way they render.
        if dep_task.outputs:
            _inherit(dep_task.outputs)
        elif dep_task.inputs:
            _inherit(dep_task.inputs)

    # Note: Docker build artifacts (Dockerfile, .dockerignore, context files,
    # base image) are deliberately NOT implicit inputs. Environment changes are
    # detected by comparing the built image's ID (see the
    # executor), which is what Docker's own layer cache assesses -- more accurate
    # than tracking host-side file mtimes, and it avoids resolving host build
    # artifacts inside the container's filesystem view.

    return implicit_inputs


def build_dependency_tree(
    recipe: Recipe, target_task: str, target_args: dict[str, Any] | None = None
) -> dict:
    """
    Build a tree structure representing dependencies for visualization.

    Note: This builds a true tree representation where shared dependencies may
    appear multiple times. Each dependency is shown in the context of its parent,
    allowing the full dependency path to be visible from any node.

    Args:
    recipe: Parsed recipe containing all tasks
    target_task: Name of the task to build tree for
    target_args: Arguments for the target task (optional)

    Returns:
    Nested dictionary representing the dependency tree
    """
    if target_task not in recipe.tasks:
        raise TaskNotFoundError(f"Task not found: {target_task}")

    current_path = set()  # Track current recursion path for cycle detection

    def build_tree(task_name: str, args: dict[str, Any] | None) -> dict:
        """Recursively build dependency tree."""
        task = recipe.tasks[task_name]
        _check_dependencies_exist(task, recipe)

        # Create node identifier for cycle detection
        from tasktree.hasher import hash_args

        args_dict = args or {}
        node_id = (task_name, hash_args(args_dict) if args_dict else "")

        # Detect cycles in current recursion path
        if node_id in current_path:
            display_name = (
                task_name
                if not args_dict
                else f"{task_name}({', '.join(f'{k}={v}' for k, v in sorted(args_dict.items()))})"
            )
            return {"name": display_name, "deps": [], "cycle": True}

        current_path.add(node_id)

        # Parse dependencies
        dep_trees = []
        for dep_spec in task.deps:
            dep_inv = parse_dependency_spec(dep_spec, recipe)
            dep_tree = build_tree(dep_inv.task_name, dep_inv.args)
            dep_trees.append(dep_tree)

        # Create display name (include args if present)
        display_name = task_name
        if args_dict:
            args_str = ", ".join(f"{k}={v}" for k, v in sorted(args_dict.items()))
            display_name = f"{task_name}({args_str})"

        tree = {
            "name": display_name,
            "deps": dep_trees,
        }

        current_path.remove(node_id)

        return tree

    return build_tree(target_task, target_args)
