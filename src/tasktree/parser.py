"""
Parse recipe YAML files and handle imports.
"""

from __future__ import annotations

import os
import platform
import re
import subprocess
import tempfile
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from collections.abc import Callable, Collection, Iterator, KeysView
from typing import Any, Iterable, Optional

import click
import typer
from rich.markup import escape

from tasktree.arg_names import (
    arg_name_in_recipe,
    split_declared_name,
    without_short_name,
)
from tasktree.hasher import without_description
from tasktree.logging import Logger
from tasktree.types import get_click_type, is_among
from tasktree.process_runner import TaskOutputTypes
from tasktree.interpreter import Interpreter, InterpreterError
from tasktree.raw_merge import (
    CircularImportError,
    MergedRecipe,
    collect_reachable_task_names,
    merge_recipe_files,
    prune_unreferenced_interpreters,
    prune_unreferenced_runners,
)
from tasktree.rendering import map_strings, render_references, render_variables
from tasktree.task_config import build_eval_config, build_variable_config
from tasktree.template_refs import (
    TEMPLATE_PREFIXES,
    collect_template_refs,
    expand_variable_refs,
)
from tasktree.template_spans import holds_a_template



def platform_default_interpreter() -> Interpreter:
    """The interpreter used when no runner or interpreter is configured.

    This is the single sanctioned host default: bash on Unix/macOS, cmd.exe
    (with a ``.bat`` script extension) on Windows. It is not a lookup over user
    input — it only backs bare tasks that declare no runner/interpreter.
    """
    if platform.system() == "Windows":
        return Interpreter(cmd="cmd.exe /c", ext=".bat")
    return Interpreter(cmd="bash")


def container_default_interpreter() -> Interpreter:
    """The interpreter used by a Docker runner that declares no interpreter.

    Containers default to ``sh`` (universally present) rather than the host
    default, which may not exist in a minimal image.
    """
    return Interpreter(cmd="sh")


def nix_default_interpreter() -> Interpreter:
    """The interpreter used by a Nix runner that declares no interpreter.

    devShells conventionally assume a bash-like environment, so Nix runners
    default to ``bash`` regardless of platform.
    """
    return Interpreter(cmd="bash")


@dataclass
class DockerArgs:
    """
    Arguments passed to Docker build and run commands.

    Replaces the old overloaded 'args' and 'extra_args' fields with explicit,
    named sub-keys for each Docker command.
    """

    build: list[str] = field(default_factory=list)  # Arguments for 'docker build'
    run: list[str] = field(default_factory=list)  # Arguments for 'docker run'


CONTAINERISED_RUNNER_TYPE = "containerised"
DOCKER_RUNNER_ENGINE = "docker"
NIX_RUNNER_TYPE = "nix"


@dataclass
class Runner:
    """
    Abstract base for execution runners.

    A runner is always one of the concrete subclasses: HostRunner (executes
    directly on the host) or DockerRunner (executes in a container). The class
    itself, and the intermediate ContainerisedRunner, are abstract and cannot
    be instantiated directly - build runners through runner_from_config. Every
    runner may declare an 'interpreter' used to run task scripts; when absent
    the session default interpreter is used.
    """

    name: str
    interpreter: Interpreter | None = None  # Interpreter used to run task scripts
    working_dir: str = ""  # Working directory (container or host)

    def __post_init__(self):
        if type(self) in (Runner, ContainerisedRunner):
            raise TypeError(
                f"{type(self).__name__} is abstract; construct a concrete runner "
                f"(HostRunner, DockerRunner, DockerImageRunner or NixRunner), e.g. via runner_from_config"
            )

    def hash_fields(self) -> dict:
        """
        Return the runner-specific fields that affect task execution, keyed for
        hashing. Subclasses extend this with their own execution-affecting
        fields; the runner class itself is part of the hash (see hasher).
        """
        return {}


class HostRunner(Runner):
    """A runner that executes tasks directly on the host (no container)."""

    pass


@dataclass
class ContainerisedRunner(Runner):
    """A runner that executes tasks inside a container."""

    args: DockerArgs = field(default_factory=DockerArgs)  # Build/run arguments
    volumes: list[str] = field(default_factory=list)  # Volume mounts
    ports: list[str] = field(default_factory=list)  # Port mappings
    env_vars: dict[str, str] = field(default_factory=dict)  # Environment variables
    run_as_root: bool = False  # If True, skip user mapping (run as root in container)
    platform: str = ""  # 'os/arch' of the image; empty leaves it to Docker

    def hash_fields(self) -> dict:
        return {
            "args_build": sorted(self.args.build),
            "args_run": sorted(self.args.run),
            "volumes": sorted(self.volumes),
            "ports": sorted(self.ports),
            "env_vars": dict(sorted(self.env_vars.items())),
            # Only when set, so that adding the field re-ran nothing
            **({"platform": self.platform} if self.platform else {}),
        }


@dataclass
class DockerRunner(ContainerisedRunner):
    """A containerised runner backed by the Docker engine."""

    dockerfile: str = ""  # Path to Dockerfile
    context: str = ""  # Path to build context directory

    def with_paths_filled_in(self, fill_in: Callable[[str], str]) -> DockerRunner:
        """
        A copy with the templates in its paths filled in, and its context set.

        The default context is the folder of the filled-in Dockerfile path,
        because taking the parent of a template can cut the template in half.
        """
        dockerfile = fill_in(self.dockerfile)
        return replace(
            self,
            dockerfile=dockerfile,
            context=fill_in(self.context) or str(Path(dockerfile).parent),
        )

    def hash_fields(self) -> dict:
        return {
            **super().hash_fields(),
            "dockerfile": self.dockerfile,
            "context": self.context,
        }


@dataclass
class DockerImageRunner(ContainerisedRunner):
    """
    A containerised runner that runs an existing image with the Docker engine.

    A sibling of DockerRunner rather than a variant of it: nothing is built, so
    it has no Dockerfile or build context to hold.
    """

    image: str = ""  # Image reference, e.g. 'python:3.12-slim'

    def hash_fields(self) -> dict:
        return {**super().hash_fields(), "image": self.image}


@dataclass
class NixRunner(Runner):
    """
    A runner that executes tasks on the host inside a Nix flake devShell.

    Nix provides a pinned, reproducible toolchain, not a sandbox: the task runs
    in the host process tree with the realised devShell environment merged in.
    """

    flake: str = ""  # Flakeref (local path); required for a Nix runner
    devshell: str = "default"  # devShells.<system>.<devshell> attribute
    narhashes: tuple[str, ...] = ()  # Locked input narHashes, filled at realise time

    def with_paths_filled_in(self, fill_in: Callable[[str], str]) -> NixRunner:
        """
        A copy with the templates in its flake and devshell filled in.

        Raises:
        ValueError: If the flake turns out to be a remote flakeref
        """
        flake = fill_in(self.flake)
        _reject_remote_flakeref(flake)
        return replace(self, flake=flake, devshell=fill_in(self.devshell))

    def hash_fields(self) -> dict:
        return {
            "flake": self.flake,
            "devshell": self.devshell,
            "narhashes": sorted(self.narhashes),
        }


@dataclass
class Task:
    """
    Represents a task definition.
    """

    name: str
    cmd: str
    desc: str = ""
    deps: list[str | dict[str, Any]] = field(
        default_factory=list
    )  # Can be strings or dicts with args
    inputs: list[str | dict[str, str]] = field(
        default_factory=list
    )  # Can be strings or dicts with named inputs
    outputs: list[str | dict[str, str]] = field(
        default_factory=list
    )  # Can be strings or dicts with named outputs
    working_dir: str = ""
    args: list[str | dict[str, Any]] = field(
        default_factory=list
    )  # Can be strings or dicts (each dict has single key: arg name)
    source_file: str = ""  # Track which file defined this task
    runner: str = ""  # Runner name to use for execution
    runner_def: dict[str, Any] | None = None  # Inline runner definition (materialised into a named runner in parse_recipe)
    interpreter: str = ""  # Interpreter name override (e.g. "python3", "bash")
    interpreter_def: dict[str, Any] | None = None  # Inline interpreter definition (materialised into a named interpreter in parse_recipe)
    private: bool = False  # If True, task is hidden from --list output
    pin_runner: bool = False  # If True, task's runner cannot be overridden
    task_output: TaskOutputTypes | None = None

    # The outputs of its dependencies that the task refers to, filled in:
    # dependency name -> output name -> path. Known once the order is.
    dependency_outputs: dict[str, dict[str, str]] = field(default_factory=dict)

    # Internal fields for efficient output lookup (built in __post_init__)
    _output_map: dict[str, str] = field(
        init=False, default_factory=dict, repr=False
    )  # name → path mapping
    _anonymous_outputs: list[str] = field(
        init=False, default_factory=list, repr=False
    )  # unnamed outputs

    # Internal fields for efficient input lookup (built in __post_init__)
    _input_map: dict[str, str] = field(
        init=False, default_factory=dict, repr=False
    )  # name → path mapping
    _anonymous_inputs: list[str] = field(
        init=False, default_factory=list, repr=False
    )  # unnamed inputs

    # Internal fields for positional input/output access (built in __post_init__)
    _indexed_inputs: list[str] = field(
        init=False, default_factory=list, repr=False
    )  # all inputs in YAML order
    _indexed_outputs: list[str] = field(
        init=False, default_factory=list, repr=False
    )  # all outputs in YAML order

    def __post_init__(self):
        """
        Ensure lists are always lists and build input/output maps and indexed lists.
        """
        if isinstance(self.deps, str):
            self.deps = [self.deps]
        if isinstance(self.inputs, str):
            self.inputs = [self.inputs]
        if isinstance(self.outputs, str):
            self.outputs = [self.outputs]
        if isinstance(self.args, str):
            self.args = [self.args]

        # Validate args is not a dict (common YAML mistake)
        if isinstance(self.args, dict):
            raise ValueError(
                f"Task '{self.name}' has invalid 'args' syntax.\n\n"
                f"Found dictionary syntax (without dashes):\n"
                f"  args:\n"
                f"    {list(self.args.keys())[0] if self.args else 'key'}: ...\n\n"
                f"Correct syntax uses list format (with dashes):\n"
                f"  args:\n"
                f"    - {list(self.args.keys())[0] if self.args else 'key'}: ...\n\n"
                f"Arguments must be defined as a list, not a dictionary."
            )

        # Build output maps for efficient lookup
        self._output_map = {}
        self._anonymous_outputs = []
        self._indexed_outputs = []

        for idx, output in enumerate(self.outputs):
            if isinstance(output, dict):
                # Named output: validate and store
                name, path = next(iter(output.items()))

                if not re.match(r"^[a-zA-Z_][a-zA-Z0-9_]*$", name):
                    raise ValueError(
                        f"Task '{self.name}': Named output '{name}' must be a valid identifier "
                        f"(letters, numbers, underscores, cannot start with number)"
                    )

                if name in self._output_map:
                    raise ValueError(
                        f"Task '{self.name}': Duplicate output name '{name}' at index {idx}"
                    )

                self._output_map[name] = path
                self._indexed_outputs.append(path)
            else:
                # Anonymous output
                self._anonymous_outputs.append(output)
                self._indexed_outputs.append(output)

        # Build input maps for efficient lookup
        self._input_map = {}
        self._anonymous_inputs = []
        self._indexed_inputs = []

        for idx, input_item in enumerate(self.inputs):
            if isinstance(input_item, dict):
                # Named input: validate and store
                name, path = next(iter(input_item.items()))

                if not re.match(r"^[a-zA-Z_][a-zA-Z0-9_]*$", name):
                    raise ValueError(
                        f"Task '{self.name}': Named input '{name}' must be a valid identifier "
                        f"(letters, numbers, underscores, cannot start with number)"
                    )

                if name in self._input_map:
                    raise ValueError(
                        f"Task '{self.name}': Duplicate input name '{name}' at index {idx}"
                    )

                self._input_map[name] = path
                self._indexed_inputs.append(path)
            else:
                # Anonymous input
                self._anonymous_inputs.append(input_item)
                self._indexed_inputs.append(input_item)


@dataclass
class DependencySpec:
    """
    Parsed dependency specification with potential template placeholders.

    This represents a dependency as defined in the recipe file, before template
    substitution. Argument values may contain {{ arg.* }} templates that will be
    substituted with parent task's argument values during graph construction.

    Attributes:
    task_name: Name of the dependency task
    arg_templates: Dictionary mapping argument names to string templates
    (None if no args specified). All values are strings, even
    for numeric types, to preserve template placeholders.
    """

    task_name: str
    arg_templates: dict[str, str] | None = None

    def __str__(self) -> str:
        """
        String representation for display.
        """
        if not self.arg_templates:
            return self.task_name
        args_str = ", ".join(f"{k}={v}" for k, v in self.arg_templates.items())
        return f"{self.task_name}({args_str})"


@dataclass
class DependencyInvocation:
    """
    Represents a task dependency invocation with optional arguments.

    Attributes:
    task_name: Name of the dependency task
    args: Dictionary of argument names to values (None if no args specified)
    """

    task_name: str
    args: dict[str, Any] | None = None

    def __str__(self) -> str:
        """
        String representation for display.
        """
        if not self.args:
            return self.task_name
        args_str = ", ".join(f"{k}={v}" for k, v in self.args.items())
        return f"{self.task_name}({args_str})"


@dataclass
class ArgSpec:
    """
    Represents a parsed argument specification.

    Attributes:
    name: Argument name, as arg_name_in_recipe gives it
    arg_type: Type of the argument (str, int, float, bool, path)
    default: Default value as a string (None if no default)
    is_exported: Whether the argument is exported as an environment variable
    min_val: Minimum value for numeric arguments (None if not specified)
    max_val: Maximum value for numeric arguments (None if not specified)
    choices: List of valid choices for the argument (None if not specified)
    default_error: Why the default could not be rendered, if it could not.
    'default' then holds it as written, and must be taken with usable_default
    short_name: The letter that can be typed after one dash (None if there is none)
    desc: What the argument is for (empty if it does not say)
    """

    name: str
    arg_type: str
    default: str | None = None
    is_exported: bool = False
    min_val: int | float | None = None
    max_val: int | float | None = None
    choices: list[Any] | None = None
    default_error: str | None = None
    short_name: str | None = None
    desc: str = ""

    @property
    def cli_name(self) -> str:
        """
        The name as it is typed after ``--``. A leading underscore stays, as
        ``---name`` would be hard to read.
        """
        return self.name[:1] + self.name[1:].replace("_", "-")

    @property
    def dashed_names(self) -> set[str]:
        """
        What can be typed to name the argument, such as ``-f`` and ``--file``.
        """
        short = {f"-{self.short_name}"} if self.short_name else set()
        return short | {f"--{self.cli_name}"}

    @property
    def unset_name(self) -> str | None:
        """
        What can be typed to unset the argument, if it is a bool.
        """
        return f"--no-{self.cli_name}" if self.arg_type == "bool" else None

    def usable_default(self) -> str | None:
        """
        The default, for a caller about to give the argument that value.

        Raises:
        ValueError: If the default could not be rendered
        """
        if self.default_error is not None:
            raise ValueError(
                f"Default for argument '{self.name}': {self.default_error}"
            )
        return self.default

    def allows(self, value: Any) -> bool:
        """
        Whether a value is among the choices, if there are any.
        """
        return self.choices is None or is_among(self.arg_type, value, self.choices)

    def choices_line(self) -> str:
        """
        The valid choices, as the line that an error ends with. Empty if any
        value will do.
        """
        if self.choices is None:
            return ""
        return f"Valid choices: {', '.join(map(repr, self.choices))}"


@dataclass
class Recipe:
    """
    Represents a parsed recipe file with all tasks.
    """

    tasks: dict[str, Task]
    project_root: Path
    recipe_path: Path  # Path to the recipe file
    runners: dict[str, Runner] = field(default_factory=dict)
    interpreters: dict[str, Interpreter] = field(
        default_factory=dict
    )  # Named interpreter definitions (from the 'interpreters' section)
    default_runner: str = ""  # Name of default runner
    default_interpreter: str = ""  # Name of default interpreter (from 'interpreters: default:')
    global_runner_override: str = ""  # Global runner override (set via CLI --run-in)
    global_interpreter_override: str = ""  # Global interpreter override (CLI --interpreter)
    variables: dict[str, str] = field(
        default_factory=dict
    )  # Global variables (resolved at parse time) - DEPRECATED, use evaluated_variables
    raw_variables: dict[str, Any] = field(
        default_factory=dict
    )  # Raw variable specs from YAML (not yet evaluated)
    evaluated_variables: dict[str, str] = field(
        default_factory=dict
    )  # Evaluated variable values (cached after evaluation)
    variable_templates: dict[str, str] = field(
        default_factory=dict
    )  # The text of the variables that are filled in where they are used
    _variables_evaluated: bool = False  # Track if variables have been evaluated
    _original_yaml_data: dict[str, Any] = field(
        default_factory=dict
    )  # Store original YAML data for lazy evaluation context
    _name_errors: dict[str, str] = field(
        default_factory=dict
    )  # Deferred name validation errors (checked when items are reachable)
    override_runners: frozenset[str] = frozenset()
    # Runner names the CLI selected (--runner). Nothing in the recipe
    # references them, so variable reachability has to be told.
    fallback_runner: Runner | None = None
    # The runner from a config file, if a task in the run falls back to it. It
    # is not in the recipe, so variable reachability has to be told of it too.
    is_script: bool = False  # Whether it is an ad hoc script, with one task
    defined_task_names: frozenset[str] = frozenset()
    # Full import label -> description, for every import in the tree
    namespaces: dict[str, str] = field(default_factory=dict)
    # Every task name in the merged recipe, captured before any pruning.
    # State pruning uses this to tell a deleted task's stale entry from
    # the entry of a task that simply wasn't part of this run.

    @property
    def runner_files_root(self) -> Path:
        """
        The folder that the files a runner is made from are relative to. A
        script's come with it, wherever it is run.
        """
        return self.recipe_path.parent if self.is_script else self.project_root

    def referenced_values(
        self,
        task_name: str,
        runner_name: str = "",
        interpreter: Interpreter | None = None,
    ) -> dict[str, str]:
        """
        The resolved values behind a task's ``var.*`` and ``env.*`` references.

        These go into the task hash (see the schema validation plan,
        decision 5), so that a task re-runs when a value it depends on
        changes, however that value was produced -- a literal edit, a
        different ``eval:`` result, a changed environment variable. Only
        *referenced* names count: an unrelated variable or environment
        change must not re-run anything.

        References are read from the raw merged tree rather than the built
        Task, because variable references are substituted out of the Task at
        parse time, and taken transitively, since one variable's definition
        may reference another.

        The runner the task resolves to is included: its fields are part of
        how the task runs, so an env var referenced by a preamble or a
        working_dir counts like one in the command. So is the interpreter,
        for the same reason -- and it comes in as the resolved object rather
        than a name, because the name is not the whole story: an interpreter
        may be the task's, the runner's, the section default or the
        platform's, and only the object is the same whichever. Its raw
        subtree would not do either, since a *named* interpreter's
        definition lives in the 'interpreters' section, which neither the
        task's nor the runner's subtree reaches. Left out, a preamble such
        as ``export TAG={{ env.TT_TAG }}`` never reached the hash: the
        value changed, the task was declared up to date, and its output
        kept the tag from the first run.

        Args:
        task_name: Name of the task, as it appears in the merged tree
        runner_name: Name of the runner the task resolves to, if any
        interpreter: The interpreter the task resolves to, if known

        Returns:
        Mapping of qualified reference ('var.x', 'env.HOME') to its value,
        omitting names that resolve to nothing (an unset environment
        variable is absent here, so setting it later changes the hash)
        """
        raw_task = (self._original_yaml_data.get("tasks") or {}).get(task_name)
        if raw_task is None:
            return {}

        # A description does not change what the task does
        args = list(map(without_description, raw_task.get("args") or []))
        subtrees: list[Any] = [{**raw_task, "args": args}]
        raw_runner = (self._original_yaml_data.get("runners") or {}).get(runner_name)
        if raw_runner is not None:
            subtrees.append(raw_runner)
        fallback = self.fallback_runner
        if fallback is not None and runner_name == fallback.name:
            # From a config file, so not in the raw tree
            subtrees.append(asdict(fallback))
        if interpreter is not None:
            # Exactly the fields Executor._render_interpreter renders: what
            # is rendered is what the hash has to cover.
            subtrees.append([interpreter.cmd, interpreter.preamble])

        refs = expand_variable_refs(collect_template_refs(subtrees), self.raw_variables)

        values = {
            f"var.{name}": self.evaluated_variables[name]
            for name in sorted(refs["var"])
            if name in self.evaluated_variables
        }
        values.update(
            {
                f"env.{name}": os.environ[name]
                for name in sorted(refs["env"])
                if name in os.environ
            }
        )
        return values

    def references(self, node: Any) -> dict[str, set[str]]:
        """
        What the templates in part of a task refer to, by prefix.

        That includes what is referred to by the variables they use.
        """
        return expand_variable_refs(collect_template_refs(node), self.variable_templates)

    def get_task(self, name: str) -> Task | None:
        """
        Get task by name.

        Args:
        name: Task name (may be namespaced like 'build.compile')

        Returns:
        Task if found, None otherwise
        """
        return self.tasks.get(name)

    def task_names(self) -> list[str]:
        """
        Get all task names.
        """
        return list(self.tasks.keys())

    def get_runner(self, name: str) -> Runner | None:
        """
        Get runner by name.

        Args:
        name: Runner name

        Returns:
        Runner if found, None otherwise
        """
        return self.runners.get(name)

    def evaluate_variables(self, root_task: str | None = None) -> None:
        """
        Evaluate variables lazily based on task reachability.

        This method implements lazy variable evaluation, which only evaluates
        variables that are actually reachable from the target task. This provides:
        - Performance improvement: expensive { eval: ... } commands only run when needed
        - Security improvement: sensitive { read: ... } files only accessed when needed
        - Side-effect control: commands with side effects only execute when necessary

        If root_task is provided, only variables used by reachable tasks are evaluated.
        If root_task is None, all variables are evaluated (for --list command compatibility).

        This method is idempotent - calling it multiple times is safe (uses caching).

        Args:
        root_task: Optional task name to determine reachability (None = evaluate all)

        Raises:
        ValueError: If variable evaluation or substitution fails

        Example:
        >>> recipe = parse_recipe(path)  # Variables not yet evaluated
        >>> recipe.evaluate_variables("build")  # Evaluate only reachable variables
        >>> # Now recipe.evaluated_variables contains only vars used by "build" task
        """
        if self._variables_evaluated:
            return  # Already evaluated, skip (idempotent)

        # Determine which variables to evaluate. Reachability and reference
        # discovery both run on the merged raw tree (which task invocation
        # has already pruned; --show/--tree parse unpruned but still
        # evaluate lazily). If root_task doesn't exist, fall back to eager
        # evaluation (CLI will provide its own "Task not found" error).
        tasks_data = self._original_yaml_data.get("tasks") or {}
        if root_task and isinstance(tasks_data, dict) and root_task in tasks_data:
            reachable_tasks = collect_reachable_task_names(tasks_data, root_task)
            variables_to_eval = _collect_referenced_variable_names(
                self._original_yaml_data,
                reachable_tasks,
                extra_runners=self.override_runners,
                fallback_runner=self.fallback_runner,
            )
            runners_to_check: Iterable[str] = self._collect_reachable_runners(
                reachable_tasks
            ) | {self.default_runner}
        else:
            # Eager path: evaluate all variables (for --list command)
            reachable_tasks = self.tasks.keys()
            runners_to_check = self.runners
            variables_to_eval = set(self.raw_variables.keys())

        # Check for deferred name errors on reachable items
        self._check_reachable_name_errors(reachable_tasks, variables_to_eval)

        # Evaluate the selected variables using helper function
        host_builtins = host_builtin_variables(self.project_root, self.recipe_path)
        self.evaluated_variables, self.variable_templates = _evaluate_variable_subset(
            self.raw_variables,
            variables_to_eval,
            self.recipe_path,
            self._original_yaml_data,
            builtins=host_builtins,
        )

        # Also update the deprecated 'variables' field for backward compatibility
        self.variables = self.evaluated_variables

        # Variables reach a task's command, working directory and patterns, and
        # the fields of its runner and interpreter, through the renderer, at
        # the point each is used: the patterns when they are matched against
        # the filesystem, and the rest when the task runs. Only the fields that
        # cannot wait for a point of use are rendered here -- a description is
        # printed by --list with nothing running, and an argument's value is
        # settled before the task starts.

        for task_name, task in self.tasks.items():
            if task_name not in reachable_tasks:
                continue

            # Descriptions and argument specs belong to one known task, so
            # tt.task_name is available to them even though nothing is running.
            static_builtins = {**host_builtins, "task_name": task_name}
            where = f"Task '{task_name}'"

            task.desc = _render_if_possible(
                task.desc,
                self.evaluated_variables,
                static_builtins,
                self.variable_templates,
            )
            task.args = [
                render_arg_spec(
                    arg,
                    self.evaluated_variables,
                    static_builtins,
                    where,
                    self.variable_templates,
                )
                for arg in task.args
            ]

        self._check_runner_paths(runners_to_check, host_builtins)

        # Mark as evaluated
        self._variables_evaluated = True

    def _check_runner_paths(
        self, names: Iterable[str], builtins: dict[str, str]
    ) -> None:
        """
        Check that the files the named runners are built from exist.

        The paths can hold templates, so this has to follow the evaluation of
        variables. It still comes before any task runs, so that a mistake in
        a path is reported before a task's dependencies have run.

        Raises:
        ValueError: If a path does not exist or cannot be filled in
        """
        from tasktree.rendering import render
        from tasktree.task_config import build_runner_config

        context = build_runner_config(
            variables=self.evaluated_variables,
            builtins=builtins,
            variable_templates=self.variable_templates,
        )
        for name in names:
            runner = self.runners.get(name)
            if not isinstance(runner, (DockerRunner, NixRunner)):
                continue
            try:
                filled = runner.with_paths_filled_in(lambda text: render(text, context))
            except ValueError as e:
                raise ValueError(f"Runner '{name}': {e}") from e
            if isinstance(filled, DockerRunner):
                _check_docker_paths(filled, self.runner_files_root)
            else:
                _check_flake_path(filled, self.runner_files_root)

    def schema_problem(self) -> str | None:
        """What the schema objects to, if anything."""
        try:
            _schema_validate(self._original_yaml_data, self.recipe_path)
        except ValueError as e:
            return str(e)
        return None

    def evaluate_for_display(
        self, task_names: Iterable[str], fields: Iterable[str]
    ) -> None:
        """
        Evaluate what a command that only prints needs, as far as it can.

        Only the variables the named tasks' fields reference are evaluated,
        and one that cannot be is left as written: reporting it is for a run.

        Args:
        task_names: The tasks being printed
        fields: The task fields being printed, as spelled in the recipe
        """
        names = [name for name in task_names if name in self.tasks]
        raw_tasks = self._original_yaml_data.get("tasks") or {}
        printed = [raw_tasks[name].get(f) for name in names for f in fields]
        host_builtins = host_builtin_variables(self.project_root, self.recipe_path)
        self.evaluated_variables, self.variable_templates = _evaluate_variable_subset(
            self.raw_variables,
            collect_template_refs(printed)["var"],
            self.recipe_path,
            self._original_yaml_data,
            tolerate_failures=True,
            builtins=host_builtins,
        )

        for name in names:
            _render_for_display(
                self.tasks[name],
                self.evaluated_variables,
                {**host_builtins, "task_name": name},
                self.variable_templates,
            )

    def _collect_variable_name_errors(
        self, reachable_variables: set[str]
    ) -> list[str]:
        """
        Collect name errors for reachable variables.

        Args:
            reachable_variables: Set of variable names that are reachable from target tasks

        Returns:
            List of error messages for variables with invalid names
        """
        errors = []
        if self._name_errors:
            for var_name in reachable_variables:
                if var_name in self._name_errors:
                    errors.append(self._name_errors[var_name])
        return errors

    def _collect_reachable_runners(
        self, reachable_tasks: set[str] | KeysView
    ) -> set[str]:
        """
        Collect all runner names referenced by reachable tasks.

        A runner named only by the CLI's --runner override counts: nothing
        in the recipe mentions it, but it is the one the run will use.

        Args:
            reachable_tasks: Set or KeysView of task names that are reachable from target tasks

        Returns:
            Set of runner names that are referenced by the reachable tasks
        """
        return set(self.override_runners) | {
            self.tasks[t].runner
            for t in reachable_tasks
            if t in self.tasks and self.tasks[t].runner
        }

    def _collect_runner_errors(
        self, reachable_runners: set[str], reachable_tasks: set[str] | KeysView
    ) -> list[str]:
        """
        Collect name errors and non-existent runner errors for reachable runners.

        Args:
            reachable_runners: Set of runner names referenced by reachable tasks
            reachable_tasks: Set or KeysView of task names that are reachable from target tasks

        Returns:
            List of error messages for runners with invalid names or that don't exist
        """
        errors = []
        for runner_name in reachable_runners:
            # Check for name errors (dots, empty names)
            if self._name_errors and runner_name in self._name_errors:
                errors.append(self._name_errors[runner_name])
            # Check for non-existent runners
            elif runner_name not in self.runners:
                # Find which task(s) reference this non-existent runner
                referencing_tasks = [
                    t
                    for t in reachable_tasks
                    if t in self.tasks and self.tasks[t].runner == runner_name
                ]
                for task_name in referencing_tasks:
                    errors.append(
                        f"Task '{task_name}' specifies runner with invalid runner: '{runner_name}'"
                    )
        return errors

    def _check_reachable_name_errors(
        self,
        reachable_tasks: set[str] | KeysView,
        reachable_variables: set[str],
    ) -> None:
        """Raise ValueError if any reachable variable, runner or interpreter has a name error, or if any reachable task references a non-existent runner."""
        errors = []

        # Check for name errors on reachable variables
        errors.extend(self._collect_variable_name_errors(reachable_variables))

        # Check for name errors on reachable runners AND non-existent runners
        reachable_runners = self._collect_reachable_runners(reachable_tasks)
        errors.extend(self._collect_runner_errors(reachable_runners, reachable_tasks))

        errors.extend(self._collect_interpreter_name_errors())

        if errors:
            raise ValueError("; ".join(errors))

    def _collect_interpreter_name_errors(self) -> list[str]:
        """
        Collect name errors for the interpreters that survived pruning.

        Pruning removes the interpreters nothing references, so whatever is
        left is reachable -- and on the paths that do not prune
        (``--list``, ``--show``, ``--tree``) everything is checked, which is
        what those commands do anyway.

        The merge records these errors for every named section; this was the
        one section nothing read them back for, so a locally defined
        interpreter whose name contained a dot -- the spelling reserved for
        import namespacing -- was accepted.

        Returns:
        One message per interpreter with an invalid name
        """
        if not self._name_errors:
            return []
        return [
            self._name_errors[name]
            for name in self.interpreters
            if name in self._name_errors
        ]


def find_recipe_file(start_dir: Path | None = None) -> Path | None:
    """
    Find recipe file in current or parent directories.

    Looks for recipe files matching these patterns (in order of preference):
    - tasktree.yaml
    - tasktree.yml
    - tt.yaml
    - *.tasks

    If multiple recipe files are found in the same directory, raises ValueError
    with instructions to use --tasks option.

    Args:
    start_dir: Directory to start searching from (defaults to cwd)

    Returns:
    Path to recipe file if found, None otherwise

    Raises:
    ValueError: If multiple recipe files found in the same directory
    """
    if start_dir is None:
        start_dir = Path.cwd()

    current = start_dir.resolve()

    # Search up the directory tree
    while True:
        candidates = []

        # Check for exact filenames first (these are preferred)
        for filename in ["tasktree.yaml", "tasktree.yml", "tt.yaml", "tt.yml"]:
            recipe_path = current / filename
            if recipe_path.exists():
                candidates.append(recipe_path)

        # If we found standard recipe files, use the first one
        if len(candidates) > 1:
            # Multiple standard recipe files found - ambiguous
            filenames = [c.name for c in candidates]
            raise ValueError(
                f"Multiple recipe files found in {current}:\n"
                f"  {', '.join(filenames)}\n\n"
                f"Please specify which file to use with --tasks (-T):\n"
                f"  tt --tasks {filenames[0]} <task-name>"
            )
        elif len(candidates) == 1:
            return candidates[0]

        # Only check for *.tasks files if no standard recipe files found
        # (*.tasks files are typically imports, not main recipes)
        tasks_files = []
        globs = ["*.tasks", "*.tt"]
        for g in globs:
            for tasks_file in current.glob(g):
                if tasks_file.is_file():
                    tasks_files.append(tasks_file)

        if len(tasks_files) > 1:
            # Multiple *.tasks files found - ambiguous
            filenames = [t.name for t in tasks_files]
            raise ValueError(
                f"Multiple recipe files found in {current}:\n"
                f"  {', '.join(filenames)}\n\n"
                f"Please specify which file to use with --tasks (-T):\n"
                f"  tt --tasks {filenames[0]} <task-name>"
            )
        elif len(tasks_files) == 1:
            return tasks_files[0]

        # Move to parent directory
        parent = current.parent
        if parent == current:
            # Reached root
            break
        current = parent

    return None





def _infer_variable_type(value: Any) -> str:
    """
    Infer type name from Python value.

    Args:
    value: Python value from YAML

    Returns:
    Type name string (str, int, float, bool)

    Raises:
    ValueError: If value type is not supported
    """
    type_map = {str: "str", int: "int", float: "float", bool: "bool"}
    python_type = type(value)
    if python_type not in type_map:
        raise ValueError(
            f"Variable has unsupported type '{python_type.__name__}'. "
            f"Supported types: str, int, float, bool, path, datetime, ip, ipv4, ipv6, email, hostname"
        )
    return type_map[python_type]


def _can_be_written_as(arg_type: str, value: Any) -> bool:
    """
    Whether a value in a recipe is of the kind that an argument type is written as.

    YAML only has text, numbers and booleans, so the types that it does not know,
    such as path, are written as text. This does not check that the text suits the
    type: converting it does.
    """
    written_type = _infer_variable_type(value)
    if arg_type == "float":
        return written_type in ("int", "float")
    if arg_type in ("int", "bool"):
        return written_type == arg_type
    return written_type == "str"


def _is_unfilled(value: Any) -> bool:
    """
    Whether a value from an argument spec cannot be checked yet.

    Specs are parsed again once their templates are filled in, so it is checked
    then.
    """
    return isinstance(value, str) and holds_a_template(value)


def _check_choices_are_alike(arg_name: str, choices: list[Any]) -> None:
    """
    Check that an argument's type can be told from its choices.
    """
    first_type = _infer_variable_type(choices[0]) if choices else None
    for i, choice in enumerate(choices):
        choice_type = _infer_variable_type(choice)
        if choice_type != first_type:
            raise ValueError(
                f"Argument '{arg_name}': all choice values must have the same type.\n"
                f"First choice has type '{first_type}', but choice at index {i} has type '{choice_type}'"
            )


def _check_choices_suit_type(arg_name: str, arg_type: str, choices: list[Any]) -> None:
    """
    Check that an argument's choices are of the kind that its type is written as.
    """
    for i, choice in enumerate(choices):
        if not _can_be_written_as(arg_type, choice):
            raise ValueError(
                f"Argument '{arg_name}': choice values do not match explicit type '{arg_type}'.\n"
                f"Choice at index {i} has type '{_infer_variable_type(choice)}'"
            )


def _is_env_variable_reference(value: Any) -> bool:
    """
    Check if value is an environment variable reference.

    Args:
    value: Raw value from YAML

    Returns:
    True if value is { env: VAR_NAME } dict
    """
    return isinstance(value, dict) and "env" in value


def _resolve_env_variable(var_name: str, env_var_name: str) -> str:
    """
    Resolve environment variable value.

    Args:
    var_name: Name of the variable being defined
    env_var_name: Name of environment variable to read

    Returns:
    Environment variable value as string

    Raises:
    ValueError: If environment variable is not set
    """
    value = os.environ.get(env_var_name)

    if value is None:
        raise ValueError(
            f"Environment variable '{env_var_name}' (referenced by variable '{var_name}') is not set.\n\n"
            f"Hint: Set it before running tt:\n"
            f"  {env_var_name}=value tt task\n\n"
            f"Or export it in your shell:\n"
            f"  export {env_var_name}=value\n"
            f"  tt task"
        )

    return value


def _is_file_read_reference(value: Any) -> bool:
    """
    Check if value is a file read reference.

    Args:
    value: Raw value from YAML

    Returns:
    True if value is { read: filepath } dict
    """
    return isinstance(value, dict) and "read" in value


def _resolve_file_path(filepath: str, recipe_file_path: Path) -> Path:
    """
    Resolve file path relative to recipe file location.

    Handles three path types:
    1. Tilde paths (~): Expand to user home directory
    2. Absolute paths: Use as-is
    3. Relative paths: Resolve relative to recipe file's directory

    Args:
    filepath: Path string from YAML (may be relative, absolute, or tilde)
    recipe_file_path: Path to the recipe file containing the variable

    Returns:
    Resolved absolute Path object
    """
    # Expand tilde to home directory
    if filepath.startswith("~"):
        return Path(os.path.expanduser(filepath))

    # Convert to Path for is_absolute check
    path_obj = Path(filepath)

    # Absolute paths used as-is
    if path_obj.is_absolute():
        return path_obj

    # Relative paths resolved from recipe file's directory
    return recipe_file_path.parent / filepath


def _resolve_file_variable(var_name: str, filepath: str, resolved_path: Path) -> str:
    """
    Read file contents for variable value.

    Args:
    var_name: Name of the variable being defined
    filepath: Original filepath string (for error messages)
    resolved_path: Resolved absolute path to the file

    Returns:
    File contents as string (with trailing newline stripped)

    Raises:
    ValueError: If file doesn't exist, can't be read, or contains invalid UTF-8
    """
    # Check file exists
    if not resolved_path.exists():
        raise ValueError(
            f"Failed to read file for variable '{var_name}': {filepath}\n"
            f"File not found: {resolved_path}\n\n"
            f"Note: Relative paths are resolved from the recipe file location."
        )

    # Check it's a file (not directory)
    if not resolved_path.is_file():
        raise ValueError(
            f"Failed to read file for variable '{var_name}': {filepath}\n"
            f"Path is not a file: {resolved_path}"
        )

    # Read file with UTF-8 error handling
    try:
        content = resolved_path.read_text(encoding="utf-8")
    except PermissionError:
        raise ValueError(
            f"Failed to read file for variable '{var_name}': {filepath}\n"
            f"Permission denied: {resolved_path}\n\n"
            f"Ensure the file is readable by the current user."
        )
    except UnicodeDecodeError as e:
        raise ValueError(
            f"Failed to read file for variable '{var_name}': {filepath}\n"
            f"File contains invalid UTF-8 data: {resolved_path}\n\n"
            f"The {{ read: ... }} syntax only supports text files.\n"
            f"Error: {e}"
        )

    # Strip single trailing newline if present
    if content.endswith("\n"):
        content = content[:-1]

    return content


def _is_eval_reference(value: Any) -> bool:
    """
    Check if value is an eval command reference.

    Args:
    value: Raw value from YAML

    Returns:
    True if value is { eval: command } dict
    """
    return isinstance(value, dict) and "eval" in value


def _eval_interpreter(recipe_data: dict) -> Interpreter:
    """Pick the interpreter for an { eval: ... } variable command.

    Uses the default runner's interpreter when one is configured, then the
    default interpreter ('interpreters: default:'), otherwise the platform
    default. Any malformed configuration falls back to the platform default.
    """
    if not recipe_data:
        return platform_default_interpreter()

    def default_or_platform() -> Interpreter:
        try:
            interpreters, default_name = _parse_interpreters_section(recipe_data)
            if default_name:
                return interpreters[default_name]
        except ValueError:
            pass
        return platform_default_interpreter()

    env_data = recipe_data.get("runners")
    if not isinstance(env_data, dict):
        return default_or_platform()
    default_runner_name = env_data.get("default", "")
    env_config = env_data.get(default_runner_name)
    if not isinstance(env_config, dict) or env_config.get("interpreter") is None:
        return default_or_platform()
    try:
        interpreters, _ = _parse_interpreters_section(recipe_data)
        return parse_interpreter_spec(
            env_config["interpreter"], f"Runner '{default_runner_name}'", interpreters
        )
    except (ValueError, InterpreterError):
        return platform_default_interpreter()


def _resolve_eval_variable(
    var_name: str, command: str, recipe_file_path: Path, recipe_data: dict
) -> str:
    """
    Execute command and capture output for variable value.

    Writes the command to a temporary script file and executes it via the
    configured shell (or platform default), consistent with how tasks are run.

    Args:
    var_name: Name of the variable being defined
    command: Command to execute
    recipe_file_path: Path to recipe file (for working directory)
    recipe_data: Parsed YAML data (for accessing default_runner)

    Returns:
    Command stdout as string (with trailing newline stripped)

    Raises:
    ValueError: If command fails or cannot be executed
    """
    # Resolve the interpreter to use: the default runner's interpreter if one is
    # configured, otherwise the platform default.
    interpreter = _eval_interpreter(recipe_data)

    # Write command to a temp script file (same mechanism as task execution)
    script_ext = interpreter.ext
    script_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=script_ext, delete=False, encoding="utf-8"
        ) as script_file:
            script_path = script_file.name
            if script_ext == ".bat":
                script_file.write("@echo off\n")
            script_file.write(command)

        cmd_list = interpreter.invocation + [script_path]
        working_dir = recipe_file_path.parent

        try:
            result = subprocess.run(
                cmd_list,
                capture_output=True,
                text=True,
                cwd=working_dir,
                check=False,
            )
        except FileNotFoundError:
            raise ValueError(
                f"Failed to execute command for variable '{var_name}'.\n"
                f"Interpreter not found: {interpreter.cmd}\n\n"
                f"Command: {command}\n\n"
                f"Ensure the interpreter is installed and available in PATH."
            )
        except Exception as e:
            raise ValueError(
                f"Failed to execute command for variable '{var_name}'.\n"
                f"Command: {command}\n"
                f"Error: {e}"
            )
    finally:
        if script_path:
            try:
                os.unlink(script_path)
            except OSError:
                pass

    # Check exit code
    if result.returncode != 0:
        stderr_output = result.stderr.strip() if result.stderr else "(no stderr output)"
        raise ValueError(
            f"Command failed for variable '{var_name}': {command}\n"
            f"Exit code: {result.returncode}\n"
            f"stderr: {stderr_output}\n\n"
            f"Ensure the command succeeds when run from the recipe file location."
        )

    # Get stdout and strip trailing newline
    output = result.stdout

    # Strip single trailing newline if present
    if output.endswith("\n"):
        output = output[:-1]

    return output


class EvalCommands:
    """
    Runs the commands of 'eval:' variables, each at most once, even if it fails.

    Recipes can rely on that, so whatever may evaluate the same variables more
    than once in a command has to share one of these.
    """

    def __init__(self) -> None:
        self._outcomes: dict[str, str | ValueError] = {}

    def output(
        self, var_name: str, command: str, recipe_file_path: Path, recipe_data: dict
    ) -> str:
        """
        The output of a variable's command, as _resolve_eval_variable gives it.

        Raises:
        ValueError: If the command fails, or did so before
        """
        if var_name not in self._outcomes:
            try:
                self._outcomes[var_name] = _resolve_eval_variable(
                    var_name, command, recipe_file_path, recipe_data
                )
            except ValueError as e:
                self._outcomes[var_name] = e

        outcome = self._outcomes[var_name]
        if isinstance(outcome, ValueError):
            raise outcome
        return outcome


def _resolve_variable_value(
    name: str,
    raw_value: Any,
    resolved: dict[str, str],
    file_path: Path,
    recipe_data: dict | None = None,
    builtins: dict[str, str] | None = None,
    templates: dict[str, str] | None = None,
    eval_commands: EvalCommands | None = None,
) -> str:
    """
    Work out the value of a single variable.

    Only text that is written in the recipe is filled in. A file's contents, a
    command's output and an environment variable's value are not the recipe
    author's, so they are used exactly as they are.

    Args:
    name: Variable name being resolved
    raw_value: Raw value from YAML (int, str, bool, float, dict with env/read/eval)
    resolved: Dictionary of already-resolved variables
    file_path: Path to recipe file (for resolving relative file paths in { read: ... })
    recipe_data: Parsed YAML data (for accessing default_runner in { eval: ... })
    builtins: Built-in variable values that a command in { eval: ... } can use
    templates: The text of the variables, of those before it, that are filled in
    where they are used
    eval_commands: Runs the command in { eval: ... }, or remembers its output

    Returns:
    Resolved string value. For a variable that is itself filled in where it is
    used, this is its text with as much filled in as can be.

    Raises:
    ValueError: If the variable uses itself or validation fails
    """
    if _is_eval_reference(raw_value):
        command = _fill_in(
            name,
            raw_value["eval"],
            build_eval_config(resolved, builtins or {}, templates),
        )
        eval_commands = eval_commands or EvalCommands()
        return eval_commands.output(name, command, file_path, recipe_data)

    if _is_file_read_reference(raw_value):
        filepath = raw_value["read"]
        return _resolve_file_variable(
            name, filepath, _resolve_file_path(filepath, file_path)
        )

    if _is_env_variable_reference(raw_value):
        if not _uses_default(raw_value):
            return _resolve_env_variable(name, raw_value["env"])
        return _fill_in(
            name, raw_value["default"], build_variable_config(resolved), templates or {}
        )

    validator = get_click_type(_infer_variable_type(raw_value))
    value = validator.convert(raw_value, None, None)
    # Lowercase for booleans, to match YAML and shell conventions
    text = str(value).lower() if isinstance(value, bool) else str(value)
    return _fill_in(name, text, build_variable_config(resolved), templates or {})


def _uses_default(env_reference: dict[str, Any]) -> bool:
    """Whether an { env: NAME, default: ... } falls back on its default."""
    return (
        env_reference.get("default") is not None
        and env_reference["env"] not in os.environ
    )


def _check_does_not_use_itself(name: str, text: str) -> None:
    if name in collect_template_refs(text)["var"]:
        raise ValueError(f"Circular reference detected in variables: {name} -> {name}")


def _fill_in(
    name: str, text: str, context: dict[str, Any], pending: Collection[str] = ()
) -> str:
    """Fill in a variable's own text, as far as the context allows."""
    _check_does_not_use_itself(name, text)
    try:
        return render_references(text, context, pending)
    except ValueError as e:
        raise ValueError(f"Variable '{name}' cannot be worked out: {e}") from e


def _text_using_variables(raw_value: Any) -> str:
    """
    The text of a variable's definition that may refer to other variables.

    Empty for a definition that has none, or is not valid: evaluating it
    reports what is wrong.
    """
    if isinstance(raw_value, dict):
        raw_value = raw_value.get("eval", raw_value.get("default"))
    return raw_value if isinstance(raw_value, str) else ""


def _expand_variable_dependencies(
    variable_names: set[str], raw_variables: dict[str, Any]
) -> set[str]:
    """
    Expand variable set to include all transitively referenced variables.

    If variable A references variable B, and B references C, then requesting A
    should also evaluate B and C.

    Args:
    variable_names: Initial set of variable names
    raw_variables: Raw variable definitions from YAML

    Returns:
    Expanded set including all transitively referenced variables

    Example:
    >>> raw_vars = {
    ...     "a": "{{ var.b }}",
    ...     "b": "{{ var.c }}",
    ...     "c": "value"
    ... }
    >>> _expand_variable_dependencies({"a"}, raw_vars)
    {"a", "b", "c"}
    """
    expanded = set(variable_names)
    to_process = list(variable_names)

    while to_process:
        text = _text_using_variables(raw_variables.get(to_process.pop()))
        found = collect_template_refs(text)["var"] - expanded
        expanded |= found
        to_process.extend(found)

    return expanded


def _text_that_becomes_the_value(raw_value: Any) -> str:
    """
    The recipe's own text for a variable's value.

    Empty for a value that comes from outside the recipe.
    """
    if isinstance(raw_value, dict):
        is_default = _is_env_variable_reference(raw_value) and _uses_default(raw_value)
        raw_value = raw_value["default"] if is_default else None
    return raw_value if isinstance(raw_value, str) else ""


def _needs_more_than_variables(text: str, templates: dict[str, str]) -> bool:
    """Whether text can only be filled in where the variable it is for is used."""
    refs = expand_variable_refs(collect_template_refs(text), templates)
    return any(names for prefix, names in refs.items() if prefix != "var")


def _render_if_possible(
    value: Any,
    variables: dict[str, str],
    builtins: dict[str, str],
    templates: dict[str, str],
) -> Any:
    """
    Render a field that is only printed, as far as it can be.

    A description is never used to run anything, so one that cannot be
    rendered must not stop a task.
    """
    if not isinstance(value, str):
        return value
    try:
        rendered = render_static_value(value, variables, builtins, templates=templates)
    except Exception:
        rendered = value
    # Left whole because of one part: still fill in the variables
    return render_variables(value, variables) if rendered == value else rendered


def _render_for_display(
    task: Task,
    variables: dict[str, str],
    builtins: dict[str, str],
    templates: dict[str, str],
) -> None:
    """Render a task's description and argument specs, as far as they can be."""
    task.desc = _render_if_possible(task.desc, variables, builtins, templates)
    task.args = map_strings(
        task.args,
        lambda value: _render_if_possible(value, variables, builtins, templates),
    )


def _evaluate_variable_subset(
    raw_variables: dict[str, Any],
    variable_names: set[str],
    file_path: Path,
    data: dict,
    tolerate_failures: bool = False,
    builtins: dict[str, str] | None = None,
    eval_commands: EvalCommands | None = None,
) -> tuple[dict[str, str], dict[str, str]]:
    """
    Evaluate only specified variables from raw specs (for lazy evaluation).

    Only the variables asked for are evaluated, so that an expensive or
    sensitive one runs only when something reachable needs it.

    Transitive dependencies are automatically included: if variable A references
    variable B, both will be evaluated even if only A was explicitly requested.

    Args:
    raw_variables: Raw variable definitions from YAML (not yet evaluated)
    variable_names: Set of variable names to evaluate
    file_path: Recipe file path (for relative file resolution)
    data: Full YAML data (for context in _resolve_variable_value)
    tolerate_failures: Leave out a variable that cannot be evaluated, rather
    than raising
    builtins: Built-in variable values that eval commands can use
    eval_commands: What runs the eval commands, if some may have run already

    Returns:
    The values of the specified variables and their dependencies, and the text
    of those that are filled in where they are used

    Raises:
    ValueError: For validation errors, or a use of itself or of an undefined variable

    Example:
    >>> raw_vars = {"a": "{{ var.b }}", "b": "value", "c": "unused"}
    >>> _evaluate_variable_subset(raw_vars, {"a"}, path, data)
    ({"a": "value", "b": "value"}, {})  # "a" and its dependency "b", but not "c"
    """

    # Expand variable set to include transitive dependencies
    variables_to_eval = _expand_variable_dependencies(variable_names, raw_variables)

    resolved: dict[str, str] = {}
    templates: dict[str, str] = {}

    # Evaluate variables in order (to handle references between variables)
    for var_name, raw_value in raw_variables.items():
        if var_name in variables_to_eval:
            try:
                resolved[var_name] = _resolve_variable_value(
                    var_name,
                    raw_value,
                    resolved,
                    file_path,
                    data,
                    builtins,
                    templates,
                    eval_commands,
                )
                text = _text_that_becomes_the_value(raw_value)
                if _needs_more_than_variables(text, templates):
                    templates[var_name] = text
            except Exception:
                if not tolerate_failures:
                    raise

    return resolved, templates


def _parse_inline_interpreter(value: str | dict[str, Any], context: str) -> Interpreter:
    """Parse an inline interpreter definition: {cmd, ext?, preamble?}.

    A bare string is shorthand for ``{cmd: <string>}``.
    """
    check_runner_template_refs(value, context)
    if isinstance(value, str):
        value = {"cmd": value}
    cmd = value.get("cmd", "")
    ext = value.get("ext", "")
    preamble = value.get("preamble", "")
    try:
        return Interpreter(cmd=cmd, ext=ext, preamble=preamble)
    except InterpreterError as e:
        raise ValueError(f"{context}: {e}") from e


def parse_interpreter_spec(
    value: Any, context: str, interpreters: dict[str, Interpreter]
) -> Interpreter:
    """Parse a runner's 'interpreter' field into an Interpreter.

    Accepts a bare string (shorthand for {cmd: <string>}), an inline definition
    ({cmd, ext?, preamble?}), or a reference to a named interpreter from the
    'interpreters' section ({use: name}).
    """
    if isinstance(value, str):
        return _parse_inline_interpreter(value, context)
    if "use" in value:
        name = value["use"]
        if name not in interpreters:
            known = ", ".join(sorted(interpreters)) or "(none defined)"
            raise ValueError(
                f"{context}: unknown interpreter '{name}'. "
                f"Defined interpreters: {known}"
            )
        return interpreters[name]
    return _parse_inline_interpreter(value, context)


def _parse_interpreters_section(
    data: dict[str, Any],
) -> tuple[dict[str, Interpreter], str]:
    """
    Parse the top-level 'interpreters' section into named Interpreters.

    Returns a tuple of (interpreters, default interpreter name). The 'default'
    key is a pointer to one of the named interpreters, not a definition; it is
    validated to name an interpreter defined in the same section.
    """
    interpreters: dict[str, Interpreter] = {}
    section = data.get("interpreters") if data else None
    if section is None:
        return interpreters, ""

    default_interpreter = section.get("default", "")

    for name, spec in section.items():
        if name == "default":
            continue  # Skip the default key itself
        interpreters[name] = _parse_inline_interpreter(spec, f"Interpreter '{name}'")

    if default_interpreter and default_interpreter not in interpreters:
        known = ", ".join(sorted(interpreters)) or "(none defined)"
        raise ValueError(
            f"'interpreters: default:' names unknown interpreter "
            f"'{default_interpreter}'. Defined interpreters: {known}"
        )

    return interpreters, default_interpreter


def parse_docker_args(args_value: Any, runner_name: str) -> DockerArgs:
    """
    Parse docker args configuration from YAML into a DockerArgs.

    Accepts a dict with optional 'build' and 'run' keys, each a list of strings.

    Args:
    args_value: The YAML value of the 'args' key (or None if absent)
    runner_name: Runner name (for error messages)

    Returns:
    DockerArgs with build and run argument lists
    """
    if args_value is None:
        return DockerArgs()

    return DockerArgs(
        build=args_value.get("build", []), run=args_value.get("run", [])
    )


def _parse_runners_from_data(
    data: dict[str, Any],
) -> tuple[dict[str, Runner], str, dict[str, Interpreter], str]:
    """
    Parse runner and interpreter definitions from YAML data.

    Args:
    data: Parsed YAML data containing 'runners' and/or 'interpreters' sections

    Returns:
    Tuple of (runners dict, default_runner_name, interpreters dict,
    default_interpreter_name)
    """
    runners: dict[str, Runner] = {}
    default_runner = ""

    interpreters, default_interpreter = (
        _parse_interpreters_section(data) if data else ({}, "")
    )

    if not data or "runners" not in data:
        return runners, default_runner, interpreters, default_interpreter

    env_data = data["runners"]
    if not isinstance(env_data, dict):
        return runners, default_runner, interpreters, default_interpreter

    # Extract default environment name
    default_runner = env_data.get("default", "")

    # Parse each runner definition
    for env_name, env_config in env_data.items():
        if env_name == "default":
            continue  # Skip the default key itself

        runners[env_name] = build_recipe_runner(
            env_name, env_config, interpreters
        )

    return runners, default_runner, interpreters, default_interpreter


# Runners and interpreters are shared across tasks and render once, before any
# task runs, so only task-independent template namespaces may appear in their
# definitions (see docs/plans/schema-validation-pipeline.md, decision 4).
_RUNNER_ALLOWED_TT_NAMES = frozenset(
    {"project_root", "recipe_dir", "user_home", "user_name", "uid", "gid"}
)
_RUNNER_FORBIDDEN_PREFIXES = ("arg", "dep", "self")


def host_builtin_variables(project_root: Path, recipe_path: Path) -> dict[str, str]:
    """
    The built-in variables that describe the host and the project.

    These are the ``tt.*`` values that need neither a task nor an
    invocation, so they can be resolved in any phase: runner definitions,
    descriptions, argument specs, and task fields alike. The per-task
    values (``task_name``, ``working_dir``) and the volatile ones
    (``timestamp``, ``timestamp_unix``) are the executor's to add, since
    only it knows which task is running and when it started.

    Args:
    project_root: Root directory of the project
    recipe_path: Path to the recipe file

    Returns:
    Built-in variable names mapped to their values. ``uid``/``gid`` are
    absent on Windows, where the underlying calls do not exist.

    Raises:
    ValueError: If the user's home directory cannot be determined
    """
    builtins = {
        # {{ tt.project_root }} - Absolute path to project root
        "project_root": str(project_root.resolve()),
        # {{ tt.recipe_dir }} - Absolute path to directory containing the recipe file
        "recipe_dir": str(recipe_path.parent.resolve()),
    }

    # {{ tt.user_home }} - Current user's home directory (cross-platform)
    try:
        builtins["user_home"] = str(Path.home())
    except (RuntimeError, OSError, KeyError) as e:
        # What Path.home() actually raises when it cannot find one: no
        # HOME and no password-database entry. Chained, so the cause is
        # still in the traceback.
        raise ValueError(
            f"Failed to get user home directory for {{{{ tt.user_home }}}}: {e}"
        ) from e

    # {{ tt.user_name }} - Current username (with fallback)
    try:
        builtins["user_name"] = os.getlogin()
    except OSError:
        # Fallback to environment variables if os.getlogin() fails
        builtins["user_name"] = (
            os.environ.get("USER") or os.environ.get("USERNAME") or "unknown"
        )

    # {{ tt.uid }} / {{ tt.gid }} - Host numeric UID/GID, for matching a
    # containerised runner's --user mapping to a passwd entry in the image.
    # Not defined on Windows, where os.getuid()/os.getgid() don't exist;
    # referencing them there hits the usual "not defined" error rather than
    # a platform-specific one.
    if platform.system() != "Windows":
        builtins["uid"] = str(os.getuid())
        builtins["gid"] = str(os.getgid())

    return builtins


def check_runner_template_refs(subtree: Any, where: str) -> None:
    """
    Reject per-task template references in a runner/interpreter definition.

    Args:
    subtree: The raw definition dict (or any node of it) to check
    where: Prefix for the error message, e.g. "Runner 'docker'"

    Raises:
    ValueError: If the definition references a per-task namespace (arg, dep,
    self) or a tt builtin that is not host-global
    """

    refs = collect_template_refs(subtree)
    offenders = [
        f"{prefix}.{name}"
        for prefix in _RUNNER_FORBIDDEN_PREFIXES
        for name in sorted(refs[prefix])
    ]
    offenders += [
        f"tt.{name}"
        for name in sorted(refs["tt"])
        if name not in _RUNNER_ALLOWED_TT_NAMES
    ]
    if offenders:
        allowed_tt = ", ".join(f"tt.{name}" for name in sorted(_RUNNER_ALLOWED_TT_NAMES))
        raise ValueError(
            f"{where}: {', '.join(offenders)} cannot be used in a runner or "
            f"interpreter definition. Runners and interpreters are shared "
            f"across tasks and are rendered once, before any task runs, so "
            f"per-task values are not available here. "
            f"Allowed: var.*, env.*, {allowed_tt}."
        )


def _check_docker_paths(runner: DockerRunner, project_root: Path) -> None:
    """
    Raise ValueError unless a runner's Dockerfile and build context exist.
    """
    dockerfile_path = project_root / runner.dockerfile
    if not dockerfile_path.exists():
        raise ValueError(
            f"Runner '{runner.name}': Dockerfile not found at {dockerfile_path}"
        )

    context_path = project_root / runner.context
    if not context_path.exists():
        raise ValueError(
            f"Runner '{runner.name}': context directory not found at {context_path}"
        )
    if not context_path.is_dir():
        raise ValueError(
            f"Runner '{runner.name}': context must be a directory, got {context_path}"
        )


def _check_flake_path(runner: NixRunner, project_root: Path) -> None:
    """
    Raise ValueError unless a runner's flake directory exists.
    """
    flake_path = project_root / runner.flake.removeprefix("path:")
    if not flake_path.is_dir():
        raise ValueError(
            f"Runner '{runner.name}': flake directory not found at {flake_path}"
        )


def build_recipe_runner(
    name: str,
    config: dict[str, Any],
    interpreters: dict[str, Interpreter],
) -> Runner:
    """
    Build a runner from a recipe definition dict, resolving its interpreter.

    The paths that it is built from are checked later, by
    Recipe._check_runner_paths, as they can use variables, which have no
    values yet.
    """
    # This walk covers the whole raw config, including any inline
    # 'interpreter' subtree, which _parse_inline_interpreter will check again.
    # The overlap is intentional: the inner check is what protects
    # interpreters defined outside a runner (the interpreters section and
    # task-level overrides), and skipping the key here to avoid a re-walk
    # would tie this function to that call graph for no measurable saving.
    check_runner_template_refs(config, f"Runner '{name}'")

    # Parse the optional interpreter (inline definition or {use: name}).
    interpreter_value = config.get("interpreter")
    runner_interpreter = (
        parse_interpreter_spec(interpreter_value, f"Runner '{name}'", interpreters)
        if interpreter_value is not None
        else None
    )

    # Build the concrete runner. Field extraction/validation and the
    # type/engine classification all live in the factory. Runner fields may
    # still contain {{ var.* }} placeholders - substitution is deferred.
    runner = runner_from_config(name, config, interpreter=runner_interpreter)

    return runner


def runner_from_config(
    name: str,
    config: dict,
    *,
    interpreter: Interpreter | None = None,
) -> Runner:
    """
    Build a Runner from its definition dict, dispatching on the 'type' field.

    A definition with no 'type' is a host runner; 'type: containerised' is
    dispatched to containerised_runner_from_config and 'type: nix' to
    nix_runner_from_config. The definition is taken to have passed schema
    validation, which is what keeps each kind's fields to that kind.

    The interpreter is resolved by the caller (it needs the interpreters
    registry, which differs between recipe and machine-config contexts) and
    passed in; every other field is read from ``config``.
    """
    runner_type = config.get("type", "")

    if not runner_type:
        return HostRunner(
            name=name,
            interpreter=interpreter,
            working_dir=config.get("working_dir", ""),
        )

    if runner_type == NIX_RUNNER_TYPE:
        return nix_runner_from_config(name, config, interpreter=interpreter)

    return containerised_runner_from_config(name, config, interpreter=interpreter)


def containerised_runner_from_config(
    name: str,
    config: dict,
    *,
    interpreter: Interpreter | None = None,
) -> ContainerisedRunner:
    """
    Build a ContainerisedRunner from its definition dict. Docker is the only
    engine the schema admits, so the result is a DockerImageRunner when the
    definition names an 'image' and a DockerRunner when it builds one.
    """
    shared = dict(
        name=name,
        interpreter=interpreter,
        working_dir=config.get("working_dir", ""),
        args=parse_docker_args(config.get("args"), name),
        volumes=config.get("volumes", []),
        ports=config.get("ports", []),
        env_vars=config.get("env_vars", {}),
        run_as_root=config.get("run_as_root", False),
        platform=config.get("platform", ""),
    )
    if "image" in config:
        return DockerImageRunner(**shared, image=config["image"])
    return DockerRunner(
        **shared,
        dockerfile=config.get("dockerfile", ""),
        context=config.get("context", ""),
    )


def _is_local_flakeref(flake: str) -> bool:
    """
    Only local path flakerefs are supported: '.', './sub', '/abs' or an
    explicit 'path:' ref. Anything else (github:, git+..., a bare registry
    name) is remote.
    """
    return flake.startswith(("path:", ".", "/"))


def _reject_remote_flakeref(flake: str) -> None:
    """
    Raise ValueError for a remote flakeref, which is not supported yet. That is
    checked here rather than in the schema so the message can say so.
    """
    if not _is_local_flakeref(flake):
        raise ValueError(
            f"remote flakerefs are not yet supported (planned); "
            f"'flake' must be a local path ('.', './sub' or 'path:./sub'), "
            f"got {flake!r}"
        )


def nix_runner_from_config(
    name: str,
    config: dict,
    *,
    interpreter: Interpreter | None = None,
) -> NixRunner:
    """
    Build a NixRunner from its definition dict.

    Raises:
    ValueError: If the flake is a remote flakeref. One that starts with a
    template is only known to be remote once it is filled in.
    """
    # No local or remote flakeref starts with a brace, so this can only be a
    # template or a mistake, and either is dealt with once it is filled in.
    if not config["flake"].startswith("{"):
        try:
            _reject_remote_flakeref(config["flake"])
        except ValueError as e:
            raise ValueError(f"Runner '{name}': {e}") from e

    return NixRunner(
        name=name,
        interpreter=interpreter,
        working_dir=config.get("working_dir", ""),
        flake=config["flake"],
        devshell=config.get("devshell", "default"),
    )


def _build_tasks_from_merged(merged: MergedRecipe) -> dict[str, Task]:
    """
    Construct Task objects from the merged raw tree.

    The merge has already applied every cross-file transform (namespacing,
    dep rewriting, run_in blankets, runner-name prefixing, var-reference
    rewriting) and validated task names, so this only shape-checks each
    definition and builds the object.
    """
    tasks: dict[str, Task] = {}
    tasks_data = merged.data.get("tasks") or {}

    for task_name, task_data in tasks_data.items():
        deps = task_data.get("deps", [])
        if isinstance(deps, str):
            deps = [deps]

        # The task's runner is either the name of a runner (already
        # namespaced for imported tasks) or an inline definition dict
        # (materialised into a named runner in parse_recipe, once the
        # interpreters registry exists).
        runner_value = task_data.get("runner", "")
        runner_def = None
        if isinstance(runner_value, dict):
            runner = ""
            runner_def = runner_value
        else:
            runner = runner_value

        # Task interpreter is the NAME of an interpreter from the 'interpreters'
        # section (existence validated post-parse, see _validate_task_interpreter_refs)
        # or an inline definition dict (materialised in parse_recipe).
        interpreter_value = task_data.get("interpreter", "")
        interpreter_def = None
        if isinstance(interpreter_value, dict):
            interpreter = ""
            interpreter_def = interpreter_value
        else:
            interpreter = interpreter_value

        task = Task(
            name=task_name,
            cmd=task_data["cmd"],
            desc=task_data.get("desc", ""),
            deps=deps,
            inputs=task_data.get("inputs", []),
            outputs=task_data.get("outputs", []),
            # Default working directory is the project root (where tt is
            # invoked), NOT the directory of the file defining the task
            working_dir=task_data.get("working_dir", "."),
            args=task_data.get("args", []),
            source_file=merged.task_sources.get(task_name, ""),
            runner=runner,
            runner_def=runner_def,
            interpreter=interpreter,
            interpreter_def=interpreter_def,
            private=task_data.get("private", False),
            pin_runner=task_data.get("pin_runner", False),
            task_output=_parse_task_output(task_name, task_data.get("task_output")),
        )

        if task.args:
            _check_arg_names_are_unique(task.args, task_name)
            _check_what_is_typed_means_one_arg(task.args, task_name)
            _check_case_sensitive_arg_collisions(task.args, task_name)

        tasks[task_name] = task

    return tasks


def _collect_referenced_variable_names(
    data: dict[str, Any],
    reachable_task_names: Iterable[str],
    extra_runners: Iterable[str] = (),
    fallback_runner: Runner | None = None,
) -> set[str]:
    """
    Discover the {{ var.* }} names the reachable subtree references.

    Uses the generic template-reference walker over the merged raw tree:
    every string in a reachable task's definition (inline runner and
    interpreter definitions included) plus the definitions of the runners
    those tasks reference (and the default runner), the fallback runner from
    a config file if there is one, and every interpreter left by pruning.
    Deliberately biased toward over-matching - evaluating
    an extra variable is harmless, missing one breaks rendering.
    """
    tasks_data = data.get("tasks")
    if not isinstance(tasks_data, dict):
        return set()
    task_nodes = [
        tasks_data[name] for name in reachable_task_names if name in tasks_data
    ]
    nodes: list[Any] = list(task_nodes)

    referenced_runners = set(extra_runners) | {
        task["runner"]
        for task in task_nodes
        if isinstance(task, dict)
        and isinstance(task.get("runner"), str)
        and task["runner"]
    }
    runners_data = data.get("runners")
    if isinstance(runners_data, dict):
        default_name = runners_data.get("default")
        if isinstance(default_name, str):
            referenced_runners.add(default_name)
        nodes.extend(
            config
            for name, config in runners_data.items()
            if name != "default" and name in referenced_runners
        )
    nodes.append(data.get("interpreters"))
    if fallback_runner is not None:
        # The walker reads plain dicts and lists, like the rest of the tree
        nodes.append(asdict(fallback_runner))

    return collect_template_refs(nodes)["var"]


def _variables_used(
    data: dict[str, Any],
    extra_runners: Iterable[str],
    fallback_runner: Runner | None,
) -> set[str]:
    """The variables the tree's tasks would evaluate, directly or indirectly."""
    tasks = data.get("tasks")
    referenced = _collect_referenced_variable_names(
        data,
        tasks if isinstance(tasks, dict) else (),
        extra_runners,
        fallback_runner,
    )
    return _expand_variable_dependencies(referenced, data.get("variables") or {})


def _default_runner_is_used(
    data: dict[str, Any],
    overrides: Iterable[str],
    keep_interpreters: Iterable[str],
    fallback_runner: Runner | None,
) -> bool:
    """
    Whether anything falls back on 'runners: default:'. A task naming no
    runner does, unless the CLI overrides every task's runner; so does an
    'eval:' variable, whose command runs in the default runner's shell.
    """
    tasks = data.get("tasks")
    if not overrides and isinstance(tasks, dict):
        if any(isinstance(t, dict) and not t.get("runner") for t in tasks.values()):
            return True

    variables = data.get("variables")
    if not isinstance(variables, dict):
        return False
    runners = {k: v for k, v in data["runners"].items() if k != "default"}
    without_default = {**data, "runners": runners}
    prune_unreferenced_runners(without_default, keep=overrides)
    prune_unreferenced_interpreters(without_default, keep=keep_interpreters)
    return any(
        isinstance(variables.get(name), dict) and "eval" in variables[name]
        for name in _variables_used(without_default, overrides, fallback_runner)
    )


def _prune_unused_definitions(
    data: dict[str, Any],
    keep_runners: Iterable[str],
    keep_interpreters: Iterable[str],
    fallback_runner: Runner | None,
) -> None:
    """
    Drop, in place, every runner, interpreter and variable the tree's tasks
    do not use, so that a defect in one of them cannot fail the request.
    """
    runners = data.get("runners")
    if (
        isinstance(runners, dict)
        and "default" in runners
        and not _default_runner_is_used(
            data, keep_runners, keep_interpreters, fallback_runner
        )
    ):
        del runners["default"]

    # Runners first: only the survivors contribute references to the others
    prune_unreferenced_runners(data, keep=keep_runners)
    prune_unreferenced_interpreters(data, keep=keep_interpreters)

    variables = data.get("variables")
    if isinstance(variables, dict):
        used = _variables_used(data, keep_runners, fallback_runner)
        data["variables"] = {k: v for k, v in variables.items() if k in used}


def parse_recipe(
    recipe_path: Path,
    project_root: Path | None = None,
    root_task: str | None = None,
    prune_unreachable: bool = False,
    keep_runners: Iterable[str] = (),
    keep_interpreters: Iterable[str] = (),
    for_display: bool = False,
    merged: MergedRecipe | None = None,
    fallback_runner: Runner | None = None,
) -> Recipe:
    """
    Parse a recipe file and handle imports recursively.

    This function now implements lazy variable evaluation: if root_task is provided,
    only variables reachable from that task will be evaluated. This provides significant
    performance and security benefits for recipes with many variables.

    Args:
    recipe_path: Path to the main recipe file
    project_root: Optional project root directory. If not provided, uses recipe file's parent directory.
    When using --tasks option, this should be the current working directory.
    root_task: Optional root task for lazy variable evaluation. If provided, only variables
    used by tasks reachable from root_task will be evaluated (optimization).
    If None, all variables will be evaluated (for --list command compatibility).
    prune_unreachable: If True (every CLI command), drop before construction
    what the request does not use, so its defects are tolerated: tasks not
    reachable from root_task, then the runners, interpreters and variables
    no surviving task uses. Every task survives when there is no root_task
    (--list) or it is not in the recipe (the CLI reports that itself,
    against the full task list). False validates the whole file.
    keep_runners: Runner names pruning must retain (CLI --runner override)
    keep_interpreters: Interpreter names pruning must retain (CLI
    --interpreter override)
    for_display: The command only prints, so the schema does not fail it
    unless the recipe cannot be built, and variables are left for the caller
    to evaluate with Recipe.evaluate_for_display
    merged: recipe_path already merged, to save merging it again. It is
    pruned in place, so it must not be used again afterwards
    fallback_runner: The runner from a config file, if a task falls back to it.
    The variables it uses are kept and evaluated

    Returns:
    Recipe object with all tasks (including recursively imported tasks) and evaluated variables

    Raises:
    FileNotFoundError: If recipe file doesn't exist
    CircularImportError: If circular imports are detected
    yaml.YAMLError: If YAML is invalid
    ValueError: If recipe structure is invalid
    """
    if not recipe_path.exists():
        raise FileNotFoundError(f"Recipe file not found: {recipe_path}")

    # Default project root to recipe file's parent if not specified
    if project_root is None:
        project_root = recipe_path.parent

    # Everything is built from the raw-dict merge: imported definitions
    # arrive already namespaced, with run_in / pinned-runner selection, dep
    # rewriting and var-reference rewriting applied as dict transforms.
    # Variables are NOT evaluated here (lazy evaluation).
    if merged is None:
        merged = merge_recipe_files(recipe_path)

    tasks_data = merged.data.get("tasks") or {}
    defined_task_names = (
        frozenset(tasks_data) if isinstance(tasks_data, dict) else frozenset()
    )
    if prune_unreachable and isinstance(tasks_data, dict):
        if root_task and root_task in tasks_data:
            reachable = collect_reachable_task_names(tasks_data, root_task)
            merged.data["tasks"] = {
                name: task for name, task in tasks_data.items() if name in reachable
            }
        _prune_unused_definitions(
            merged.data, keep_runners, keep_interpreters, fallback_runner
        )

    if not for_display:
        _schema_validate(merged.data, recipe_path)

    try:
        recipe = _build_recipe(
            merged,
            recipe_path,
            project_root,
            keep_runners,
            defined_task_names,
            fallback_runner,
        )
    except Exception:
        # Unchecked, so the schema may be able to name what is wrong
        _schema_validate(merged.data, recipe_path)
        raise

    if not for_display:
        # If root_task is provided: evaluate only reachable variables
        # If root_task is None: evaluate all variables
        recipe.evaluate_variables(root_task)

    return recipe


def _build_recipe(
    merged: MergedRecipe,
    recipe_path: Path,
    project_root: Path,
    keep_runners: Iterable[str],
    defined_task_names: frozenset[str],
    fallback_runner: Runner | None,
) -> Recipe:
    """Construct the Recipe, variables unevaluated, from the merged tree."""
    tasks = _build_tasks_from_merged(merged)
    runners, default_runner, interpreters, default_interpreter = (
        _parse_runners_from_data(merged.data)
    )

    _materialise_inline_definitions(tasks, runners, interpreters)

    raw_variables = merged.data.get("variables")

    # Create recipe with raw (unevaluated) variables
    recipe = Recipe(
        tasks=tasks,
        project_root=project_root,
        recipe_path=recipe_path,
        runners=runners,
        interpreters=interpreters,
        default_runner=default_runner,
        default_interpreter=default_interpreter,
        variables={},  # Empty initially (deprecated field)
        # Only a recipe nobody checked can hold anything but a mapping
        raw_variables=raw_variables if isinstance(raw_variables, dict) else {},
        evaluated_variables={},  # Empty initially
        _variables_evaluated=False,
        # The merged tree serves as the eval-variable context (default
        # runner's interpreter lookup); its root 'default:' keys survive
        # the merge, and imported interpreters are resolvable in it
        _original_yaml_data=merged.data,
        _name_errors=dict(merged.name_errors),
        override_runners=frozenset(keep_runners),
        fallback_runner=fallback_runner,
        defined_task_names=defined_task_names,
        namespaces=merged.namespaces,
        is_script=merged.is_script,
    )

    # Validate that task-level interpreter names reference defined interpreters.
    _validate_task_interpreter_refs(recipe)

    return recipe


def _schema_validate(merged_data: dict, recipe_path: Path) -> None:
    """
    Check the merged tree against the recipe schema.

    Runs on the pruned tree, so defects in tasks this invocation never
    reaches stay tolerated, and before anything is built from it: the
    construction code reads fields the schema has just guaranteed, which is
    what lets the hand-written shape checks retire (slice 8). When a task is
    run, variables are evaluated later still, so no 'eval:' command runs on
    the strength of a structurally broken recipe.

    Raises:
    ValueError: If the merged tree does not match the schema
    """
    import jsonschema

    from tasktree.recipe_schema import (
        merged_tree_validator,
        schema_error_message,
    )

    validator = merged_tree_validator()
    error = jsonschema.exceptions.best_match(validator.iter_errors(merged_data))
    if error is not None:
        raise ValueError(schema_error_message(error, recipe_path))


def check_runner_definition(name: str, config: Any, recipe_path: Path) -> None:
    """
    Check one runner against the recipe schema, whatever else is in the recipe.

    Raises:
    ValueError: If the definition does not match the schema
    """
    _schema_validate({"runners": {name: config}}, recipe_path)


def check_inline_runner_definition(
    task_name: str, config: Any, recipe_path: Path
) -> None:
    """
    Check a task's inline runner against the recipe schema, but not the task.

    Raises:
    ValueError: If the definition does not match the schema
    """
    task = {"cmd": "", "runner": config}
    _schema_validate({"tasks": {task_name: task}}, recipe_path)


def _materialise_inline_definitions(
    tasks: dict[str, Task],
    runners: dict[str, Runner],
    interpreters: dict[str, Interpreter],
) -> None:
    """
    Turn each task's inline runner/interpreter definition into a named one.

    Definitions are registered under '<task name>.__inline__' (dots are
    reserved for namespacing, so a local definition can never collide with
    that name) and the task's 'runner'/'interpreter' field is pointed at it,
    so everything downstream of parsing sees ordinary named definitions.
    """
    for task in tasks.values():
        inline_name = f"{task.name}.__inline__"
        if task.runner_def is not None:
            if inline_name in runners:
                raise ValueError(
                    f"Task '{task.name}': inline runner name '{inline_name}' "
                    f"collides with an imported runner"
                )
            runners[inline_name] = build_recipe_runner(
                inline_name, task.runner_def, interpreters
            )
            task.runner = inline_name
        if task.interpreter_def is not None:
            interpreters[inline_name] = parse_interpreter_spec(
                task.interpreter_def, f"Task '{task.name}'", interpreters
            )
            task.interpreter = inline_name


def _validate_task_interpreter_refs(recipe: Recipe) -> None:
    """Validate that each task's 'interpreter' names a defined interpreter."""
    for task in recipe.tasks.values():
        if task.interpreter and task.interpreter not in recipe.interpreters:
            known = ", ".join(sorted(recipe.interpreters)) or "(none defined)"
            raise ValueError(
                f"Task '{task.name}': unknown interpreter '{task.interpreter}'. "
                f"Defined interpreters: {known}"
            )


def _parse_task_output(task_name: str, value: object) -> TaskOutputTypes | None:
    """
    Convert a recipe's ``task_output`` value to the enum member it names.

    Left as a string it reaches the executor as the wrong type. Came from
    main (issue #223); the construction site it was written against is gone,
    so it is applied where this branch builds a task instead.

    The schema already restricts the value to the members' names, so the
    error here is for the paths that do not go through it -- and it costs
    one branch to keep.

    Args:
    task_name: Named in the error, since the recipe may define many tasks
    value: The raw ``task_output`` value, or None when unset

    Returns:
    The matching TaskOutputTypes member, or None

    Raises:
    ValueError: If the value names no member
    """
    if value is None:
        return None
    try:
        return TaskOutputTypes(value)
    except ValueError:
        valid = ", ".join(t.value for t in TaskOutputTypes)
        raise ValueError(
            f"Task '{task_name}': invalid task_output {value!r}. Valid values: {valid}"
        ) from None


def _check_case_sensitive_arg_collisions(args: list[str], task_name: str) -> None:
    """
    Check for exported arguments that differ only in case.

    On Unix systems, environment variables are case-sensitive, but having
    args that differ only in case (e.g., $Server and $server) can be confusing.
    This function emits a warning if such collisions are detected.

    Args:
    args: List of argument specifications
    task_name: Name of the task (for warning message)
    """
    import sys

    # Parse all exported arg names
    exported_names = []
    for arg_spec in args:
        parsed = parse_arg_spec(arg_spec)
        if parsed.is_exported:
            exported_names.append(parsed.name)

    # Check for case collisions
    seen_lower = {}
    for name in exported_names:
        lower_name = name.lower()
        if lower_name in seen_lower:
            # Found a collision
            other_name = seen_lower[lower_name]
            if name != other_name:  # Only warn if actual case differs
                print(
                    f"Warning: Task '{task_name}' has exported arguments that differ only in case: "
                    f"${other_name} and ${name}. "
                    f"This may be confusing on case-sensitive systems.",
                    file=sys.stderr,
                )
        else:
            seen_lower[lower_name] = name


def _check_arg_names_are_unique(
    args: list[str | dict[str, Any]], task_name: str
) -> None:
    """
    Check that no two arguments have the same name, which they also do if they
    differ only in hyphens and underscores.

    Raises:
    ValueError: If two do
    """
    declared: dict[str, str] = {}
    for arg in args:
        declared_name = arg if isinstance(arg, str) else next(iter(arg))
        written = without_short_name(declared_name).removeprefix("$")
        name = arg_name_in_recipe(written)
        other = declared.get(name)
        if other == written:
            raise ValueError(
                f"Task '{task_name}': argument '{written}' is declared more than once"
            )
        if other is not None:
            raise ValueError(
                f"Task '{task_name}': '{other}' and '{written}' are the same "
                f"argument, as hyphens in a name become underscores"
            )
        declared[name] = written


def _check_what_is_typed_means_one_arg(
    args: list[str | dict[str, Any]], task_name: str
) -> None:
    """
    Check that no two arguments have the same short name, and that none has the
    name that unsets a bool.

    Raises:
    ValueError: If two arguments clash
    """
    specs = [parse_arg_spec(arg) for arg in args]

    by_short_name: dict[str, ArgSpec] = {}
    for spec in specs:
        if spec.short_name is None:
            continue
        other = by_short_name.setdefault(spec.short_name, spec)
        if other is not spec:
            raise ValueError(
                f"Task '{task_name}': arguments '{other.cli_name}' and "
                f"'{spec.cli_name}' both have the short name '{spec.short_name}'"
            )

    flags = {f"no-{s.cli_name}": s for s in specs if s.arg_type == "bool"}
    for spec in specs:
        if spec.cli_name in flags:
            raise ValueError(
                f"Task '{task_name}': argument '{spec.cli_name}' clashes with the "
                f"--{spec.cli_name} that unsets '{flags[spec.cli_name].cli_name}'"
            )


_STATIC_RENDERABLE_PREFIXES = frozenset({"var", "env", "tt"})

# A description or argument spec belongs to one known task, so it may name
# tt.task_name as well as the host-global builtins a shared runner may use.
_STATIC_ALLOWED_TT_NAMES = _RUNNER_ALLOWED_TT_NAMES | {"task_name"}


def _is_known_before_a_task_runs(prefix: str, name: str) -> bool:
    if prefix == "tt":
        return name in _STATIC_ALLOWED_TT_NAMES
    return prefix in _STATIC_RENDERABLE_PREFIXES


def render_static_value(
    value: Any,
    variables: dict[str, str],
    builtins: dict[str, str] | None = None,
    where: str = "",
    templates: dict[str, str] | None = None,
) -> Any:
    """
    Render one value of a field that cannot depend on the invocation.

    A task's description, and the parts of an argument spec, are rendered
    here -- early and once -- rather than at the point they are used.
    Neither can name an argument: a description is printed by --list with no
    invocation at all, and an argument default cannot refer to arguments.
    Patterns are the opposite case, and render at the point of use.

    ``var``, ``env`` and the task-independent ``tt.*`` builtins are available.
    Anything else is reported rather than passed through, because passing it
    through means handing the shell a literal ``{{ tt.working_dir }}`` and
    calling it success.

    Args:
    value: One value from an argument spec (default, min, max, a choice, ...)
    variables: Evaluated recipe variables
    builtins: Built-in variable values available here, as
              host_builtin_variables returns them plus tt.task_name
    where: Names the field in errors, e.g. "Task 'build', argument 'mode'"
    templates: The text of the variables that are filled in when they are used

    Returns:
    The rendered value, or the value unchanged if it is not a string

    Raises:
    ValueError: If the value, or a variable it uses, needs a running task
    """
    if not isinstance(value, str):
        return value

    refs = expand_variable_refs(collect_template_refs(value), templates or {})
    unavailable = [
        f"{prefix}.{name}"
        for prefix in TEMPLATE_PREFIXES
        for name in sorted(refs[prefix])
        if not _is_known_before_a_task_runs(prefix, name)
    ]
    if unavailable:
        allowed = ", ".join(
            f"tt.{name}" for name in sorted(_STATIC_ALLOWED_TT_NAMES)
        )
        raise ValueError(
            f"{where}: {', '.join(unavailable)} cannot be used here, because the "
            f"values of arguments are settled before the task starts. Use it in "
            f"the task's 'cmd' instead. Allowed here: var.*, env.*, {allowed}."
        )

    from tasktree.rendering import render
    from tasktree.task_config import build_task_config

    return render(
        value,
        build_task_config(
            variables=variables, builtins=builtins, variable_templates=templates
        ),
    )


class _UnrenderedDefault(str):
    """A default as written, carrying why it could not be rendered."""

    def __init__(self, written: str):
        super().__init__()
        self.error = ""


def _render_default(
    value: Any,
    variables: dict[str, str],
    builtins: dict[str, str] | None,
    where: str,
    templates: dict[str, str] | None,
) -> Any:
    """
    Render a default, leaving the failure for whoever takes it: a caller that
    supplies the argument never does.
    """
    try:
        return render_static_value(value, variables, builtins, where, templates)
    except Exception as e:
        unrendered = _UnrenderedDefault(value)
        unrendered.error = str(e)
        return unrendered


def render_arg_spec(
    arg_spec: Any,
    variables: dict[str, str],
    builtins: dict[str, str] | None = None,
    where: str = "",
    templates: dict[str, str] | None = None,
) -> Any:
    """
    Render the templates in one argument spec.

    Args:
    arg_spec: An entry of a task's ``args`` list, in any of its shapes
    variables: Evaluated recipe variables
    builtins: Built-in variable values available here
    where: Names the task in errors, e.g. "Task 'build'"
    templates: The text of the variables that are filled in here

    Returns:
    The spec with its string values rendered, as a new object; shapes that
    hold no templates are returned as they are
    """
    if isinstance(arg_spec, str):
        return render_static_value(arg_spec, variables, builtins, where, templates)
    if not isinstance(arg_spec, dict):
        return arg_spec

    rendered: dict[str, Any] = {}
    for arg_name, details in arg_spec.items():
        where_in_task = f"{where}, argument '{arg_name}'"
        if isinstance(details, dict):
            rendered[arg_name] = {
                key: _render_if_possible(
                    value, variables, builtins or {}, templates or {}
                )
                if key == "desc"
                # Whoever takes a default that failed names the argument
                else _render_default(value, variables, builtins, where, templates)
                if key == "default"
                else map_strings(
                    value,
                    lambda text: render_static_value(
                        text, variables, builtins, where_in_task, templates
                    ),
                )
                for key, value in details.items()
            }
        else:
            rendered[arg_name] = render_static_value(
                details, variables, builtins, where_in_task, templates
            )
    return rendered


def parse_arg_spec(arg_spec: str | dict) -> ArgSpec:
    """
    Parse argument specification from YAML.

    Supports both string format and dictionary format:

    String format (simple names only):
    - Simple name: "argname"
    - Exported (becomes env var): "$argname"
    - With a short name: "a|argname" or "$a|argname", in either format

    Dictionary format:
    - argname: { default: "value" }
    - argname: { type: int, default: 42 }
    - argname: { type: int, min: 1, max: 100 }
    - argname: { type: str, choices: ["dev", "staging", "prod"] }
    - $argname: { default: "value" }  # Exported (type not allowed)

    Args:
    arg_spec: Argument specification (string or dict with single key)

    Returns:
    ArgSpec object containing parsed argument information

    Examples:
    >>> parse_arg_spec("environment")
    ArgSpec(name='environment', arg_type='str', default=None, is_exported=False, min_val=None, max_val=None, choices=None)
    >>> parse_arg_spec({"key2": {"default": "foo"}})
    ArgSpec(name='key2', arg_type='str', default='foo', is_exported=False, min_val=None, max_val=None, choices=None)
    >>> parse_arg_spec({"key3": {"type": "int", "default": 42}})
    ArgSpec(name='key3', arg_type='int', default='42', is_exported=False, min_val=None, max_val=None, choices=None)
    >>> parse_arg_spec({"replicas": {"type": "int", "min": 1, "max": 100}})
    ArgSpec(name='replicas', arg_type='int', default=None, is_exported=False, min_val=1, max_val=100, choices=None)
    >>> parse_arg_spec({"env": {"type": "str", "choices": ["dev", "prod"]}})
    ArgSpec(name='env', arg_type='str', default=None, is_exported=False, min_val=None, max_val=None, choices=['dev', 'prod'])

    Raises:
    ValueError: If argument specification is invalid
    """
    is_exported, short_name, name = split_declared_name(arg_spec)
    name = arg_name_in_recipe(name)

    if isinstance(arg_spec, dict):
        config = next(iter(arg_spec.values()))
        return replace(
            _parse_arg_dict(name, config, is_exported),
            short_name=short_name,
            desc=config.get("desc", ""),
        )

    # String format doesn't support min/max/choices/defaults
    return ArgSpec(
        name=name,
        short_name=short_name,
        arg_type="str",
        default=None,
        is_exported=is_exported,
        min_val=None,
        max_val=None,
        choices=None,
    )


def _parse_arg_dict(arg_name: str, config: dict, is_exported: bool) -> ArgSpec:
    """
    Parse argument specification from dictionary format.

    Args:
    arg_name: Name of the argument
    config: Dictionary with optional keys: type, default, min, max, choices
    is_exported: Whether argument should be exported to environment

    Returns:
    ArgSpec object containing the parsed argument specification

    Raises:
    ValueError: If dictionary format is invalid
    """
    # Extract values
    arg_type = config.get("type")
    default = config.get("default")
    default_error = getattr(default, "error", None)
    if default_error is not None:
        # Not a value, so there is nothing to infer from or validate
        written, default = str(default), None
    min_val = config.get("min")
    max_val = config.get("max")
    choices = config.get("choices")

    # Track if an explicit type was provided (for validation later)
    explicit_type = arg_type

    # Exported arguments cannot have type annotations
    if is_exported and arg_type is not None:
        raise ValueError(
            f"Type annotations not allowed on exported argument '${arg_name}'\n"
            f"Exported arguments are always strings. Remove the 'type' field"
        )

    # Exported arguments must have string defaults (if any default is provided)
    if is_exported and default is not None and not isinstance(default, str):
        raise ValueError(
            f"Exported argument '${arg_name}' must have a string default value.\n"
            f"Got: {default!r} (type: {type(default).__name__})\n"
            f"Exported arguments become environment variables, which are always strings.\n"
            f'Use a quoted string: ${arg_name}: {{ default: "{default}" }}'
        )

    # Validate choices
    if choices is not None:
        # Check for mutual exclusivity with min/max
        if min_val is not None or max_val is not None:
            raise ValueError(
                f"Argument '{arg_name}': choices and min/max are mutually exclusive.\n"
                f"Use either choices for discrete values or min/max for ranges, not both."
            )

    # Infer type from default, min, max, or choices if type not specified
    if arg_type is None:
        # Collect all values that can help infer type
        inferred_types = []

        if default is not None:
            inferred_types.append(("default", _infer_variable_type(default)))
        if min_val is not None:
            inferred_types.append(("min", _infer_variable_type(min_val)))
        if max_val is not None:
            inferred_types.append(("max", _infer_variable_type(max_val)))
        if choices is not None and len(choices) > 0:
            inferred_types.append(("choices[0]", _infer_variable_type(choices[0])))

        if inferred_types:
            # Check all inferred types are consistent
            first_name, first_type = inferred_types[0]
            for value_name, value_type in inferred_types[1:]:
                if value_type != first_type:
                    # Build error message showing the conflicting types
                    type_info = ", ".join(
                        [f"{name}={vtype}" for name, vtype in inferred_types]
                    )
                    raise ValueError(
                        f"Argument '{arg_name}': inconsistent types inferred from min, max, and default.\n"
                        f"All values must have the same type.\n"
                        f"Found: {type_info}"
                    )

            # All types are consistent, use the inferred type
            arg_type = first_type
        else:
            # No values to infer from, default to string
            arg_type = "str"
    else:
        # Explicit type was provided - validate that default matches it
        # (min/max validation happens later, after the min/max numeric check)
        if default is not None and not _can_be_written_as(explicit_type, default):
            raise ValueError(
                f"Default value for argument '{arg_name}' is incompatible with type '{explicit_type}': "
                f"default has type '{_infer_variable_type(default)}'"
            )

    # Validate min/max are only used with numeric types
    if (min_val is not None or max_val is not None) and arg_type not in (
        "int",
        "float",
    ):
        raise ValueError(
            f"Argument '{arg_name}': min/max constraints are only supported for 'int' and 'float' types, "
            f"not '{arg_type}'"
        )

    # If explicit type was provided, validate min/max match that type
    if explicit_type is not None and arg_type in ("int", "float"):
        type_mismatches = []
        if min_val is not None and not _can_be_written_as(explicit_type, min_val):
            type_mismatches.append(
                f"min value has type '{_infer_variable_type(min_val)}'"
            )
        if max_val is not None and not _can_be_written_as(explicit_type, max_val):
            type_mismatches.append(
                f"max value has type '{_infer_variable_type(max_val)}'"
            )

        if type_mismatches:
            raise ValueError(
                f"Argument '{arg_name}': explicit type '{explicit_type}' does not match value types.\n"
                + "\n".join([f"  - {mismatch}" for mismatch in type_mismatches])
            )

    # Validate min <= max
    if min_val is not None and max_val is not None:
        if min_val > max_val:
            raise ValueError(
                f"Argument '{arg_name}': min ({min_val}) must be less than or equal to max ({max_val})"
            )

    # Validate type name and get validator
    try:
        validator = get_click_type(arg_type)
    except ValueError:
        raise ValueError(
            f"Unknown type in argument '{arg_name}': {arg_type}\n"
            f"Supported types: str, int, float, bool, path, datetime, ip, ipv4, ipv6, email, hostname"
        )

    # Validate choices
    if choices is not None:
        # Boolean types cannot have choices
        if arg_type == "bool":
            raise ValueError(
                f"Argument '{arg_name}': boolean types cannot have choices.\n"
                f"Boolean values are already limited to true/false."
            )

        if explicit_type is None:
            _check_choices_are_alike(arg_name, choices)
        else:
            _check_choices_suit_type(arg_name, arg_type, choices)

        for i, choice in enumerate(choices):
            if _is_unfilled(choice):
                continue
            try:
                validator.convert(choice, None, None)
            except Exception as e:
                raise ValueError(
                    f"Argument '{arg_name}': choice at index {i} ({choice!r}) is invalid for type '{arg_type}': {e}"
                )

    # Validate and convert default value
    if default is not None:
        if arg_type != "str" and not _is_unfilled(default):
            # Validate that the default value is compatible with the type
            try:
                # Use the validator we already retrieved
                converted_default = validator.convert(default, None, None)
            except Exception as e:
                raise ValueError(
                    f"Default value for argument '{arg_name}' is incompatible with type '{arg_type}': {e}"
                )

            # Validate default is within min/max range
            if min_val is not None and converted_default < min_val:
                raise ValueError(
                    f"Default value for argument '{arg_name}' ({default}) is less than min ({min_val})"
                )
            if max_val is not None and converted_default > max_val:
                raise ValueError(
                    f"Default value for argument '{arg_name}' ({default}) is greater than max ({max_val})"
                )

        if (
            choices is not None
            and not any(map(_is_unfilled, [default, *choices]))
            and not is_among(arg_type, default, choices)
        ):
            raise ValueError(
                f"Default value for argument '{arg_name}' ({default}) is not in the choices list.\n"
                f"Valid choices: {choices}"
            )

        # After validation, convert to string for storage
        default_str = str(default)
    else:
        # None remains None (not the string "None")
        default_str = None

    return ArgSpec(
        name=arg_name,
        arg_type=arg_type,
        default=default_str if default_error is None else written,
        default_error=default_error,
        is_exported=is_exported,
        min_val=min_val,
        max_val=max_val,
        choices=choices,
    )


class InvalidDependencyValue(ValueError):
    """
    Raised when a dependency is given a value that its argument does not allow.
    """

    def __init__(self, task_name: str, arg_name: str, reason: str):
        super().__init__(
            f"invalid value for argument '{arg_name}' of dependency "
            f"'{task_name}': {reason}"
        )


def dependency_value(task_name: str, spec: ArgSpec, value: Any) -> Any:
    """
    A value for a dependency's argument, as the type that the argument has.

    Raises:
    InvalidDependencyValue: If it is not of that type, or is outside its range
    """
    click_type = get_click_type(
        spec.arg_type, min_val=spec.min_val, max_val=spec.max_val
    )
    try:
        return click_type.convert(value, None, None)
    except click.BadParameter as e:
        raise InvalidDependencyValue(task_name, spec.name, e.message) from e


def parse_dependency_spec(
    dep_spec: str | dict[str, Any], recipe: Recipe
) -> DependencyInvocation:
    """
    Parse a dependency specification into a DependencyInvocation.

    Supports three forms:
    1. Simple string: "task_name" -> DependencyInvocation(task_name, None)
    2. Positional args: {"task_name": [arg1, arg2]} -> DependencyInvocation(task_name, {name1: arg1, name2: arg2})
    3. Named args: {"task_name": {arg1: val1}} -> DependencyInvocation(task_name, {arg1: val1})

    Args:
    dep_spec: Dependency specification (string or dict)
    recipe: Recipe containing task definitions (for arg normalization)

    Returns:
    DependencyInvocation object with normalized args

    Raises:
    ValueError: If dependency specification is invalid
    """
    # Simple string case
    if isinstance(dep_spec, str):
        return DependencyInvocation(
            task_name=dep_spec, args=_bare_dependency_args(dep_spec, recipe)
        )

    # Dictionary case
    task_name, arg_spec = next(iter(dep_spec.items()))

    # Not the schema's to reject: it would do so for tasks the request never
    # reaches but has to list
    if isinstance(arg_spec, list) and len(arg_spec) == 0:
        raise ValueError(
            f"Empty argument list for dependency '{task_name}' is not allowed.\n"
            f"Use simple string form instead: '{task_name}'"
        )

    # Positional args (list)
    if isinstance(arg_spec, list):
        return _parse_positional_dependency_args(task_name, arg_spec, recipe)

    # Named args (dict)
    if isinstance(arg_spec, dict):
        return _parse_named_dependency_args(task_name, arg_spec, recipe)

    # Invalid type
    raise ValueError(
        f"Dependency arguments for '{task_name}' must be a list (positional) or dict (named), "
        f"got: {type(arg_spec).__name__}"
    )


def _bare_dependency_args(task_name: str, recipe: Recipe) -> dict[str, Any] | None:
    """
    The arguments a dependency named on its own is invoked with.

    The positional and named forms both fill in the defaults for whatever
    the caller leaves out. Naming a task on its own leaves out all of them,
    so all of them are filled: without this the task is invoked with no
    arguments at all, and a command referencing one fails with nothing to
    substitute.

    Args:
    task_name: The dependency's task name
    recipe: Recipe containing task definitions

    Returns:
    The defaults by argument name, or None when the task takes no arguments.
    None rather than an empty dict so that a dependency taking no arguments
    keeps the invocation identity -- and so the cache key -- it always had.

    A task that does not exist is left alone, so the existing "not found"
    reporting is still what the user sees.

    Raises:
    ValueError: If an argument has no default
    """
    task = recipe.get_task(task_name)
    if task is None or not task.args:
        return None

    return _parse_named_dependency_args(task_name, {}, recipe).args


def _get_validated_task(task_name: str, recipe: Recipe) -> Task:
    """
    Get and validate that a task exists in the recipe.

    Args:
    task_name: Name of the task to retrieve
    recipe: Recipe containing task definitions

    Returns:
    The validated Task object

    Raises:
    ValueError: If task is not found
    """
    task = recipe.get_task(task_name)
    if task is None:
        raise ValueError(f"Dependency task not found: {task_name}")
    return task


def _missing_dependency_argument(task_name: str, spec: ArgSpec) -> ValueError:
    """
    The error for a dependency that is not given an argument it needs.
    """
    problem = f"Task '{task_name}' requires argument '{spec.name}' (no default provided)"
    return ValueError("\n".join(filter(None, [problem, spec.choices_line()])))


def _parse_positional_dependency_args(
    task_name: str, args_list: list[Any], recipe: Recipe
) -> DependencyInvocation:
    """
    Parse positional dependency arguments.

    Args:
    task_name: Name of the dependency task
    args_list: List of positional argument values
    recipe: Recipe containing task definitions

    Returns:
    DependencyInvocation with normalized named args

    Raises:
    ValueError: If validation fails
    """
    # Get the task to validate against
    task = _get_validated_task(task_name, recipe)

    # Parse task's arg specs
    if not task.args:
        raise ValueError(
            f"Task '{task_name}' takes no arguments, but {len(args_list)} were provided"
        )

    parsed_specs = [parse_arg_spec(spec) for spec in task.args]

    # Check positional count doesn't exceed task's arg count
    if len(args_list) > len(parsed_specs):
        raise ValueError(
            f"Task '{task_name}' takes {len(parsed_specs)} arguments, got {len(args_list)}"
        )

    # Map positional args to names with type conversion
    args_dict = {}
    for i, value in enumerate(args_list):
        spec = parsed_specs[i]
        if isinstance(value, str):
            args_dict[spec.name] = dependency_value(task_name, spec, value)
        else:
            # Value is already typed (e.g., bool, int from YAML)
            args_dict[spec.name] = value

    # Fill in defaults for remaining args
    for i in range(len(args_list), len(parsed_specs)):
        spec = parsed_specs[i]
        if spec.default is not None:
            # Defaults in task specs are always strings, convert them
            args_dict[spec.name] = dependency_value(
                task_name, spec, spec.usable_default()
            )
        else:
            raise _missing_dependency_argument(task_name, spec)

    return DependencyInvocation(task_name=task_name, args=args_dict)


def _parse_named_dependency_args(
    task_name: str, args_dict: dict[str, Any], recipe: Recipe
) -> DependencyInvocation:
    """
    Parse named dependency arguments.

    Args:
    task_name: Name of the dependency task
    args_dict: Dictionary of argument names to values
    recipe: Recipe containing task definitions

    Returns:
    DependencyInvocation with normalized args (defaults filled)

    Raises:
    ValueError: If validation fails
    """
    # Get the task to validate against
    task = _get_validated_task(task_name, recipe)

    # Parse task's arg specs
    if not task.args:
        if args_dict:
            raise ValueError(
                f"Task '{task_name}' takes no arguments, but {len(args_dict)} were provided"
            )
        return DependencyInvocation(task_name=task_name, args={})

    parsed_specs = [parse_arg_spec(spec) for spec in task.args]
    spec_map = {spec.name: spec for spec in parsed_specs}

    # Validate all provided arg names exist
    given: dict[str, Any] = {}
    for arg_name, value in args_dict.items():
        name = arg_name_in_recipe(arg_name)
        if name not in spec_map:
            raise ValueError(f"Task '{task_name}' has no argument named '{arg_name}'")
        if name in given:
            raise ValueError(
                f"Task '{task_name}' is given argument '{name}' more than once"
            )
        given[name] = value

    # Build normalized args dict with defaults
    normalized_args = {}
    for spec in parsed_specs:
        if spec.name in given:
            # Use provided value with type conversion (only convert strings)
            value = given[spec.name]
            if isinstance(value, str):
                normalized_args[spec.name] = dependency_value(task_name, spec, value)
            else:
                # Value is already typed (e.g., bool, int from YAML)
                normalized_args[spec.name] = value
        elif spec.default is not None:
            # Use default value (defaults are always strings in task specs)
            normalized_args[spec.name] = dependency_value(
                task_name, spec, spec.usable_default()
            )
        else:
            # Required arg not provided
            raise _missing_dependency_argument(task_name, spec)

    return DependencyInvocation(task_name=task_name, args=normalized_args)


def locate_recipe(
    logger: Logger, recipe_file: Optional[str]
) -> Optional[tuple[Path, Optional[Path]]]:
    """
    The recipe path and project root to parse with, or None if there is no
    recipe file. A project root of None means the recipe file's parent.
    """
    if recipe_file:
        recipe_path = Path(recipe_file)
        if not recipe_path.exists():
            logger.error(f"[red]Recipe file not found: {recipe_file}[/red]")
            raise typer.Exit(1)
        # When explicitly specified, project root is current working directory
        project_root = Path.cwd()
    else:
        try:
            recipe_path = find_recipe_file()
            if recipe_path is None:
                return None
        except ValueError as e:
            # Multiple recipe files found
            logger.error(f"[red]{e}[/red]")
            raise typer.Exit(1)
        # When auto-discovered, project root is recipe file's parent
        project_root = None

    return recipe_path, project_root


@dataclass
class LoadedRecipe:
    """
    A recipe file read and merged but not yet built, for a caller that needs
    its names before deciding what to build.

    Building prunes the merge in place, so read the names first and build from
    it only once.
    """

    path: Path
    # None means the recipe file's parent
    project_root: Optional[Path]
    merged: MergedRecipe
    eval_commands: EvalCommands = field(default_factory=EvalCommands)

    def task_names(self) -> frozenset[str]:
        return frozenset(self.merged.data.get("tasks") or {})

    def labels(self) -> frozenset[str]:
        return frozenset(self.merged.namespaces)


def fill_in_runner_fields(
    loaded: LoadedRecipe, fields: dict[str, dict[str, str]]
) -> dict[str, dict[str, str]]:
    """
    Fill in the templates in some fields of some runners, without building the
    recipe. Only the variables that those fields use are checked and evaluated.

    Args:
    loaded: The recipe that the runners are in
    fields: What to call the runner in an error -> field name -> the text of
    the field

    Raises:
    ValueError: If a variable is not valid, or a template cannot be filled in
    """
    from tasktree.rendering import render
    from tasktree.task_config import build_runner_config

    for label, texts in fields.items():
        check_runner_template_refs(texts, label)

    raw_variables = loaded.merged.data.get("variables")
    if not isinstance(raw_variables, dict):
        raw_variables = {}
    used = _expand_variable_dependencies(
        collect_template_refs(fields)["var"], raw_variables
    )
    # Before any 'eval:' runs, as when a task is run
    _schema_validate(
        {"variables": {k: v for k, v in raw_variables.items() if k in used}},
        loaded.path,
    )

    builtins = host_builtin_variables(
        loaded.project_root or loaded.path.parent, loaded.path
    )
    variables, templates = _evaluate_variable_subset(
        raw_variables,
        used,
        loaded.path,
        loaded.merged.data,
        builtins=builtins,
        eval_commands=loaded.eval_commands,
    )
    context = build_runner_config(
        variables=variables, builtins=builtins, variable_templates=templates
    )

    def fill_in(label: str, text: str) -> str:
        try:
            return render(text, context)
        except ValueError as e:
            raise ValueError(f"{label}: {e}") from e

    return {
        label: {field_name: fill_in(label, text) for field_name, text in texts.items()}
        for label, texts in fields.items()
    }


def load_recipe(
    logger: Logger, recipe_file: Optional[str] = None
) -> Optional[LoadedRecipe]:
    """
    Find and merge the recipe, without validating or evaluating anything.

    Returns:
    The merged recipe, or None if there is no recipe file
    """
    located = locate_recipe(logger, recipe_file)
    if located is None:
        return None
    path, project_root = located

    try:
        merged = merge_recipe_files(path)
    except Exception as e:
        logger.error(f"[red]Error parsing recipe: {e}[/red]")
        raise typer.Exit(1)

    return LoadedRecipe(path, project_root, merged)


def get_recipe(
    logger: Logger,
    recipe_file: Optional[str] = None,
    root_task: Optional[str] = None,
    prune_unreachable: bool = False,
    keep_runners: Iterable[str] = (),
    keep_interpreters: Iterable[str] = (),
    for_display: bool = False,
    loaded: Optional[LoadedRecipe] = None,
    fallback_runner: Runner | None = None,
) -> Optional[Recipe]:
    """
    Get parsed recipe or None if not found.

    Args:
    logger_fn: Logger function for output
    recipe_file: Optional path to recipe file. If not provided, searches for recipe file.
    root_task: Optional root task for lazy variable evaluation. If provided, only variables
    reachable from this task will be evaluated (performance optimization).
    prune_unreachable: Drop what the request does not use before
    construction (see parse_recipe).
    keep_runners: Runner names pruning must retain (CLI --runner override)
    keep_interpreters: Interpreter names pruning must retain (CLI
    --interpreter override)
    for_display: The command only prints (see parse_recipe)
    loaded: The recipe already loaded by load_recipe, used in place of
    recipe_file
    fallback_runner: The runner from a config file, if a task falls back to it
    (see parse_recipe)
    """
    if loaded is None:
        loaded = load_recipe(logger, recipe_file)
    if loaded is None:
        return None

    try:
        return parse_recipe(
            loaded.path,
            loaded.project_root,
            root_task,
            prune_unreachable,
            keep_runners=keep_runners,
            keep_interpreters=keep_interpreters,
            for_display=for_display,
            merged=loaded.merged,
            fallback_runner=fallback_runner,
        )
    except Exception as e:
        logger.error(f"[red]Error parsing recipe: {e}[/red]")
        raise typer.Exit(1)


def _log_choices(logger: Logger, spec: ArgSpec) -> None:
    """
    Finish an error about an argument with its valid choices, if it has any.
    """
    if spec.choices is not None:
        logger.error(escape(spec.choices_line()))


def _convert_arg_value(
    logger: Logger, spec: ArgSpec, raw: Any, what: str
) -> Any:
    """
    Convert one argument value to the type its spec declares.

    Args:
    logger: Logger interface for output
    spec: The argument's parsed specification
    raw: The value to convert
    what: How to describe the value in an error, e.g. "value" or
          "default value"

    Returns:
    The converted value

    Raises:
    typer.Exit: If conversion fails or the value is not among the choices
    """
    try:
        click_type = get_click_type(
            spec.arg_type, min_val=spec.min_val, max_val=spec.max_val
        )
        converted = click_type.convert(raw, None, None)
    except (click.ClickException, ValueError) as e:
        # Only the two a bad *value* produces: a Click param type reports one
        # through self.fail, and get_click_type raises ValueError for a type
        # name it does not know. Anything else is a fault in Tasktree, and
        # dressing it up as "invalid value" would send the user looking in
        # their recipe for a bug that is not there.
        logger.error(f"[red]Invalid {what} for {spec.cli_name}: {e}[/red]")
        raise typer.Exit(1)

    if not spec.allows(converted):
        logger.error(f"[red]Invalid {what} for {spec.cli_name}: {converted!r}[/red]")
        _log_choices(logger, spec)
        raise typer.Exit(1)

    return converted


def _names_after_dashes(parsed_specs: list[ArgSpec]) -> set[str]:
    """
    Every ``-n``, ``--name`` and ``--no-name`` that the arguments can be given as.
    """
    flags = {s.unset_name for s in parsed_specs if s.unset_name}
    return flags.union(*(s.dashed_names for s in parsed_specs))


def _name_spelled_like(given_name: str, parsed_specs: list[ArgSpec]) -> str | None:
    """
    The name with two dashes that differs from the given one only in hyphens and
    underscores, if there is one.
    """
    for name in _names_after_dashes(parsed_specs):
        if name.startswith("--") and (
            arg_name_in_recipe(name) == arg_name_in_recipe(given_name)
        ):
            return name
    return None


def _spec_named(
    logger: Logger, parsed_specs: list[ArgSpec], given: str
) -> ArgSpec:
    """
    The argument that a ``name=value``, or a name with dashes, is for.

    Args:
    logger: Logger interface for output
    parsed_specs: The task's parsed argument specifications
    given: The text from the command line

    Raises:
    typer.Exit: If the task has no argument of that name
    """
    given_name = given.split("=", 1)[0]
    for spec in parsed_specs:
        if given_name in spec.dashed_names:
            return spec
        if not given_name.startswith("-") and (
            arg_name_in_recipe(given_name) == spec.name
        ):
            return spec

    logger.error(f"[red]Unknown argument: {escape(given_name)}[/red]")
    meant = _name_spelled_like(given_name, parsed_specs)
    if meant is not None:
        logger.error(f"Did you mean {escape(meant)}?")
        raise typer.Exit(1)
    logger.error("To pass it as a value, put it after '--':")
    logger.error(f"  -- {escape(given)}")
    raise typer.Exit(1)


_HELP_NAMES = frozenset({"--help", "-h"})


def _names_an_argument(word: str) -> bool:
    """
    Whether a word from the command line starts with the name of an argument,
    rather than being a positional value.

    A single dash needs a letter after it, as ``-5`` is a number and ``-`` often
    means standard input.
    """
    return "=" in word or re.match(r"--|-[a-zA-Z]", word) is not None


def may_ask_for_help(words: list[str]) -> bool:
    """
    Whether what was typed after a task's name has a ``--help`` or ``-h`` in it.

    It may still be the value of an argument: see asks_for_help.
    """
    return not _HELP_NAMES.isdisjoint(words)


def asks_for_help(parsed_specs: list[ArgSpec], words: list[str]) -> bool:
    """
    Whether what was typed after a task's name asks for its help.

    A ``--help`` or ``-h`` does, unless it comes after a ``--``, or is where an
    argument that was just named has its value. Nothing else has to be valid.
    """
    takes_next_word = {
        name
        for spec in parsed_specs
        if spec.arg_type != "bool"
        for name in spec.dashed_names
    }
    following = iter(words)
    for word in following:
        if word == "--":
            return False
        if word in _HELP_NAMES:
            return True
        if word in takes_next_word:
            next(following, None)
    return False


def _value_given(
    logger: Logger, spec: ArgSpec, word: str, following: Iterator[str]
) -> str:
    """
    The value for an argument that was named: the rest of the word after an
    ``=``, or else the next word, which is taken from those following. A bool
    never takes the next word, as its name is enough to set it.

    Raises:
    typer.Exit: If there is no next word
    """
    _, equals, value = word.partition("=")
    if equals:
        return value
    if spec.arg_type == "bool":
        return "true"
    try:
        return next(following)
    except StopIteration:
        logger.error(f"[red]No value given for argument: {spec.cli_name}[/red]")
        raise typer.Exit(1)


def _flag_unset_by(parsed_specs: list[ArgSpec], name: str) -> ArgSpec | None:
    """
    The bool argument that a ``--no-name`` unsets, or None if it is not one.
    """
    for spec in parsed_specs:
        if name == spec.unset_name:
            return spec
    return None


def _match_named(
    logger: Logger, parsed_specs: list[ArgSpec], word: str, following: Iterator[str]
) -> tuple[ArgSpec, str]:
    """
    The argument that a word names, and the value that it is given.

    Raises:
    typer.Exit: If the name is unknown, has no value, or has one and cannot
    """
    name, equals, _ = word.partition("=")
    flag = _flag_unset_by(parsed_specs, name)
    if flag is None:
        spec = _spec_named(logger, parsed_specs, word)
        return spec, _value_given(logger, spec, word, following)

    if equals:
        logger.error(f"[red]{name} does not take a value[/red]")
        raise typer.Exit(1)
    return flag, "false"


def _log_how_to_give_a_flag_a_value(
    logger: Logger, parsed_specs: list[ArgSpec], previous: str, word: str
) -> None:
    """
    Explain an error that comes from ``--flag true``, where the value is read as
    a positional one. Does nothing if that is not what was typed.

    Args:
    logger: Logger interface for output
    parsed_specs: The task's parsed argument specifications
    previous: The word before the one that the error is about
    word: The word that the error is about
    """
    flags = (s for s in parsed_specs if s.arg_type == "bool")
    if word.lower() in ("true", "false") and any(
        previous in flag.dashed_names for flag in flags
    ):
        logger.error(f"Did you mean {previous}={word}?")


def _match_given_args(
    logger: Logger, parsed_specs: list[ArgSpec], arg_values: list[str]
) -> dict[str, Any]:
    """
    Match the values given on the command line to the task's arguments.

    Named values (``name=value``, ``--name=value`` or ``--name value``) are
    matched by name and the rest positionally, in declaration order. A bool can
    also be given as ``--name`` or ``--no-name``. ``-n`` can stand for ``--name``
    if it is the short name. Every word after a ``--`` is a positional value.

    Args:
    logger: Logger interface for output
    parsed_specs: The task's parsed argument specifications
    arg_values: Raw argument values from the command line

    Returns:
    Converted values for the arguments that were given, by name

    Raises:
    typer.Exit: If a name is unknown, an argument is given more than once,
    a name has no value, there are too many values, or a value is invalid
    """
    args_dict: dict[str, Any] = {}
    positional_index = 0
    only_positional = False
    previous = ""

    words = iter(arg_values)
    for word in words:
        if word == "--" and not only_positional:
            only_positional = True
            continue

        if not only_positional and _names_an_argument(word):
            spec, arg_value = _match_named(logger, parsed_specs, word, words)
        else:
            if positional_index >= len(parsed_specs):
                logger.error("[red]Too many arguments[/red]")
                raise typer.Exit(1)
            spec = parsed_specs[positional_index]
            arg_value = word
            positional_index += 1

        if spec.name in args_dict:
            logger.error(f"[red]Argument given more than once: {spec.cli_name}[/red]")
            _log_how_to_give_a_flag_a_value(logger, parsed_specs, previous, word)
            raise typer.Exit(1)

        args_dict[spec.name] = _convert_arg_value(logger, spec, arg_value, "value")
        previous = word

    return args_dict


def _fill_missing_args(
    logger: Logger, parsed_specs: list[ArgSpec], args_dict: dict[str, Any]
) -> dict[str, Any]:
    """
    Supply the defaults for arguments that were not given.

    Args:
    logger: Logger interface for output
    parsed_specs: The task's parsed argument specifications
    args_dict: Values already matched from the command line

    Returns:
    args_dict with defaults filled in

    Raises:
    typer.Exit: If an argument has neither a value nor a default
    """
    for spec in parsed_specs:
        if spec.name in args_dict:
            continue
        if spec.default is None:
            logger.error(f"[red]Missing required argument: {spec.cli_name}[/red]")
            _log_choices(logger, spec)
            raise typer.Exit(1)
        try:
            default = spec.usable_default()
        except ValueError as e:
            logger.error(f"[red]{e}[/red]")
            raise typer.Exit(1)
        args_dict[spec.name] = _convert_arg_value(
            logger, spec, default, "default value"
        )

    return args_dict


def parse_task_args(
    logger: Logger,
    arg_specs: list[str],
    arg_values: list[str],
) -> dict[str, Any]:
    """
    Parse and validate task arguments from command line values.

    Args:
    logger: Logger interface for output
    arg_specs: Task argument specifications with types and defaults
    arg_values: Raw argument values from command line (positional or named)

    Returns:
    Dictionary mapping argument names to typed, validated values

    Raises:
    typer.Exit: If arguments are invalid, missing, or unknown

    """
    if not arg_specs:
        if arg_values:
            logger.error("[red]No arguments are accepted[/red]")
            raise typer.Exit(1)
        return {}

    parsed_specs = [parse_arg_spec(spec) for spec in arg_specs]
    args_dict = _match_given_args(logger, parsed_specs, arg_values)

    return _fill_missing_args(logger, parsed_specs, args_dict)
