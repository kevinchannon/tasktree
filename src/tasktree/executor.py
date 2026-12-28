"""Task execution and staleness detection."""

from __future__ import annotations

import io
import os
import platform
import posixpath
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from functools import cached_property
from pathlib import Path
from typing import Any, Callable, Container, Iterable

from tasktree import docker as docker_module
from tasktree import nix as nix_module
from tasktree.config import ConfigError
from tasktree.freshness import CannotLookUpFiles, FreshnessProbe, HostProbe, RunnerProbe
from tasktree.globbing import expand_braces
from tasktree.graph import (
    get_implicit_inputs,
    resolve_execution_order,
    resolve_dependency_output_references,
    resolve_self_references,
)
from tasktree.hasher import hash_args, hash_task, make_cache_key
from tasktree.logging import Logger, LogLevel
from tasktree.parser import ArgSpec, DockerArgs, Recipe, Task, Runner, HostRunner, ContainerisedRunner, DockerImageRunner, NixRunner, platform_default_interpreter, container_default_interpreter, nix_default_interpreter
from tasktree.interpreter import Interpreter
from tasktree.process_runner import ProcessRunner, TaskOutputTypes
from tasktree.state import StateManager, TaskState
from tasktree.hasher import hash_runner_definition
from tasktree.temp_script import TempScript


def _with_braces_expanded(patterns: Iterable[str]) -> list[str]:
    # Before the lookup, not in it, so that each alternative of an output has to
    # exist: a lookup only reports a pattern that matches nothing at all
    return [expanded for pattern in patterns for expanded in expand_braces(pattern)]


def _deleted_files(
    probe: FreshnessProbe, tracked: list[str], found: Container[str]
) -> list[str]:
    """
    The tracked files that are gone, given those that the patterns just found.

    A file no longer found may still be there, if it is the pattern that changed.
    Only those are asked about, as for a container that means starting another.
    """
    not_found = [path for path in tracked if path not in found]
    if not not_found:
        return []
    existing = probe.existing_files(not_found)
    return [path for path in not_found if path not in existing]


def _supports_fileno(stream) -> bool:
    """Check if a stream has a working fileno() method."""
    try:
        stream.fileno()
        return True
    except (AttributeError, OSError, io.UnsupportedOperation):
        return False


def _extract_shebang_interpreter(shebang_line: str) -> str | None:
    """Extract the interpreter name from a shebang line.

    Returns None when no interpreter can be deduced from the line.

    Examples:
        '#!/usr/bin/env bash'       -> 'bash'
        '#!/usr/bin/env -S python3' -> 'python3'
        '#!/usr/bin/env'            -> None
        '#!/bin/bash'               -> 'bash'
        '#!/usr/bin/python3'        -> 'python3'
    """
    path_part = shebang_line[2:].strip()
    parts = path_part.split()
    if not parts:
        return None
    if os.path.basename(parts[0]) == "env":
        # Skip any env flags (e.g. '-S') to find the real interpreter; an env
        # with no following interpreter (just flags, or nothing) has nothing
        # to compare against.
        for token in parts[1:]:
            if not token.startswith("-"):
                return token
        return None
    return os.path.basename(parts[0])


@dataclass
class TaskStatus:
    """
    Status of a task for execution planning.
    """

    task_name: str
    will_run: bool
    reason: str  # "fresh", "inputs_changed", "definition_changed",
    # "never_run", "no_inputs", "outputs_missing", "forced", "environment_changed"
    changed_files: list[str] = field(default_factory=list)
    last_run: datetime | None = None


class ExecutionError(Exception):
    """
    Raised when task execution fails.
    """

    pass


@dataclass(frozen=True)
class ResolvedEnvironment:
    """
    The fully resolved execution environment for a task: which runner it will
    use (by name and as a concrete object) and the interpreter that will run
    its command. Resolved once, before hashing, so that freshness checks,
    state tracking and execution all agree on the same answer.
    """

    runner_name: str  # Effective runner name (used for state keys and task hashing)
    runner: Runner | None  # Concrete runner (None if the name is not defined in the recipe)
    interpreter: Interpreter
    host_bypassed: bool = False  # True when an implied containerised runner was bypassed to the host


# Name of the synthetic session runner used when no config file provides one.
# Its interpreter is the platform fallback, not a user choice, so the
# interpreter resolution chain ranks it below the recipe's default_interpreter.
PLATFORM_DEFAULT_RUNNER_NAME = "__platform_default__"


class Executor:
    """
    Executes tasks with incremental execution logic.
    """

    # Environment variable for tracking task call chain (recursion detection)
    TT_CALL_CHAIN_ENV_VAR = "TT_CALL_CHAIN"

    # Protected environment variables that cannot be overridden by exported args
    PROTECTED_ENV_VARS = {
        "PATH",
        "LD_LIBRARY_PATH",
        "LD_PRELOAD",
        "PYTHONPATH",
        "HOME",
        "SHELL",
        "USER",
        "LOGNAME",
    }

    def __init__(
        self,
        recipe: Recipe,
        state_manager: StateManager,
        logger: Logger,
        process_runner_factory: Callable[[TaskOutputTypes, Logger], ProcessRunner],
    ):
        """
        Initialize executor.

        Args:
        recipe: Parsed recipe containing all tasks
        state_manager: State manager for tracking task execution
        logger_fn: Logger function for output (matches Console.print signature)
        process_runner_factory: Factory function for creating ProcessRunner instances
        """
        self.recipe = recipe
        self.state = state_manager
        self.logger = logger
        self._process_runner_factory = process_runner_factory
        self.docker_manager = docker_module.DockerManager(recipe.project_root, logger)
        self.nix_manager = nix_module.NixManager(recipe.project_root, logger)

    @staticmethod
    def _has_regular_args(task: Task) -> bool:
        """
        Check if a task has any regular (non-exported) arguments.

        Args:
        task: Task to check

        Returns:
        True if task has at least one regular (non-exported) argument, False otherwise
        """
        if not task.args:
            return False

        # Check if any arg is not exported (doesn't start with $)
        for arg_spec in task.args:
            # Handle both string and dict arg specs
            if isinstance(arg_spec, str):
                # Remove default value part if present
                arg_name = arg_spec.split("=")[0].split(":")[0].strip()
                if not arg_name.startswith("$"):
                    return True
            elif isinstance(arg_spec, dict):
                # Dict format: { argname: { ... } } or { $argname: { ... } }
                for key in arg_spec.keys():
                    if not key.startswith("$"):
                        return True

        return False

    @staticmethod
    def _filter_regular_args(task: Task, task_args: dict[str, Any]) -> dict[str, Any]:
        """
        Filter task_args to only include regular (non-exported) arguments.

        Args:
        task: Task definition
        task_args: Dictionary of all task arguments

        Returns:
        Dictionary containing only regular (non-exported) arguments
        """
        if not task.args or not task_args:
            return {}

        # Build set of exported arg names (without the $ prefix)
        exported_names = set()
        for arg_spec in task.args:
            if isinstance(arg_spec, str):
                arg_name = arg_spec.split("=")[0].split(":")[0].strip()
                if arg_name.startswith("$"):
                    exported_names.add(arg_name[1:])  # Remove $ prefix
            elif isinstance(arg_spec, dict):
                for key in arg_spec.keys():
                    if key.startswith("$"):
                        exported_names.add(key[1:])  # Remove $ prefix

        # Filter out exported args
        return {k: v for k, v in task_args.items() if k not in exported_names}

    def _collect_early_builtin_variables(
        self, task: Task, timestamp: datetime
    ) -> dict[str, str]:
        """
        Collect built-in variables that don't depend on working_dir.

        These variables can be used in the working_dir field itself.

        Args:
        task: Task being executed
        timestamp: Timestamp when task started execution

        Returns:
        Dictionary mapping built-in variable names to their string values

        Raises:
        ExecutionError: If any built-in variable fails to resolve
        """
        from tasktree.parser import host_builtin_variables

        try:
            builtin_vars = host_builtin_variables(
                self.recipe.project_root, self.recipe.recipe_path
            )
        except ValueError as e:
            raise ExecutionError(str(e))

        # The values only a running task can supply.
        builtin_vars.update(
            {
                # {{ tt.task_name }} - Name of currently executing task
                "task_name": task.name,
                # {{ tt.timestamp }} - ISO8601 timestamp when task started execution
                "timestamp": timestamp.strftime("%Y-%m-%dT%H:%M:%SZ"),
                # {{ tt.timestamp_unix }} - Unix epoch timestamp when task started
                "timestamp_unix": str(int(timestamp.timestamp())),
            }
        )

        return builtin_vars

    def _collect_builtin_variables(
        self, task: Task, working_dir: Path, timestamp: datetime
    ) -> dict[str, str]:
        """
        Collect built-in variables for task execution.

        Args:
        task: Task being executed
        working_dir: Resolved working directory for the task
        timestamp: Timestamp when task started execution

        Returns:
        Dictionary mapping built-in variable names to their string values

        Raises:
        ExecutionError: If any built-in variable fails to resolve
        """
        # Get early builtin vars (those that don't depend on working_dir)
        builtin_vars = self._collect_early_builtin_variables(task, timestamp)

        # {{ tt.working_dir }} - Absolute path to task's effective working directory
        # This is added after working_dir is resolved to avoid circular dependency
        builtin_vars["working_dir"] = str(working_dir.resolve())

        return builtin_vars

    def _prepare_env_with_exports(
        self,
        exported_env_vars: dict[str, str] | None = None,
        call_chain: str | None = None,
        extra_env: dict[str, str] | None = None,
    ) -> dict[str, str]:
        """
        Prepare environment with exported arguments and call chain.

        Args:
        exported_env_vars: Exported arguments to set as environment variables
        call_chain: TT_CALL_CHAIN value for recursion detection
        extra_env: Runner-provided environment layered over the host
            environment; exported args and the call chain still win

        Returns:
        Environment dict with exported args and call chain merged

        Raises:
        ValueError: If an exported arg attempts to override a protected environment variable
        """
        env = os.environ.copy()
        if extra_env:
            env.update(extra_env)
        if exported_env_vars:
            # Check for protected environment variable overrides
            for key in exported_env_vars:
                if key in self.PROTECTED_ENV_VARS:
                    raise ValueError(
                        f"Cannot override protected environment variable: {key}\n"
                        f"Protected variables are: {', '.join(sorted(self.PROTECTED_ENV_VARS))}"
                    )
            env.update(exported_env_vars)

        # Add call chain for recursion detection
        if call_chain is not None:
            env[self.TT_CALL_CHAIN_ENV_VAR] = call_chain

        return env

    def _try_load_config(
        self,
        config_path: Path,
        config_level: str,
        treat_permission_as_trace: bool = False,
    ) -> Runner | None:
        """
        Helper to load a config file with standardized error handling.

        Args:
            config_path: Path to the config file
            config_level: Description of config level (e.g., "machine", "user", "project")
            treat_permission_as_trace: If True, PermissionError logs at trace level instead of warn

        Returns:
            Runner if config exists and is valid, None otherwise

        Note:
            Relative paths in config files are stored as-is and resolved at task
            execution time. See parse_config_file() for details.
        """
        # Import here to avoid circular dependency
        from tasktree.config import parse_config_file

        try:
            if config_path.exists():
                runner = parse_config_file(config_path)
                if runner:
                    self.logger.debug(
                        f"Using runner from {config_level} config at '{config_path}' as session default runner"
                    )
                    return runner
            else:
                self.logger.trace(f"No {config_level} config found at '{config_path}'")
        except (ConfigError, OSError) as e:
            # PermissionError (subclass of OSError) may be expected for some configs
            # (e.g., machine-level on Unix) - log at trace level if requested
            # Other errors indicate real problems - log at warn level
            if treat_permission_as_trace and isinstance(e, PermissionError):
                self.logger.trace(f"Cannot read {config_level} config (permission denied): {e}")
            else:
                self.logger.warn(f"Failed to load {config_level} config: {e}")
        return None

    @cached_property
    def _session_default_runner(self) -> Runner:
        """Kept, as loading a config file with a mistake in it prints a warning."""
        return self.get_session_default_runner()

    def get_session_default_runner(self, start_dir: Path = None) -> Runner:
        """
        Get the session default runner based on configuration hierarchy.

        Search (i.e. precedence) order (first encountered wins):
        1. Project-level config (checked here)
        2. User-level config (checked here)
        3. Machine-level config (checked here)
        4. Platform default (baseline)

        Args:
            start_dir: Directory to start searching for project config.
                      Defaults to current working directory.

        Returns:
            Runner: Session default runner configuration

        Note:
            Relative paths in config files (e.g., dockerfile paths) are resolved
            relative to project_root at task execution time. If a relative path
            cannot be resolved (e.g., dockerfile doesn't exist), the error will
            occur during task execution, not during config loading.

        """
        # Import here to avoid circular dependency
        from tasktree.config import (
            find_project_config,
            get_machine_config_path,
            get_user_config_path,
        )

        # Start with platform default
        platform_default = HostRunner(
            name=PLATFORM_DEFAULT_RUNNER_NAME,
            interpreter=platform_default_interpreter(),
        )

        session_default = platform_default

        # Get project root for path resolution
        project_root = self.recipe.project_root

        # Check for machine-level config (higher precedence than platform default)
        machine_config_path = get_machine_config_path()
        machine_runner = self._try_load_config(
            machine_config_path, "machine", treat_permission_as_trace=True
        )
        if machine_runner:
            session_default = machine_runner

        # Check for user-level config (higher precedence than machine config)
        user_config_path = get_user_config_path()
        user_runner = self._try_load_config(user_config_path, "user")
        if user_runner:
            session_default = user_runner

        # Determine starting directory for project config
        if start_dir is None:
            start_dir = Path.cwd()

        # Check for project-level config (highest precedence)
        project_config_path = find_project_config(start_dir)
        if project_config_path:
            project_runner = self._try_load_config(
                project_config_path, "project"
            )
            if project_runner:
                session_default = project_runner

        if session_default == platform_default:
            self.logger.debug("Using platform default runner for session")

        return session_default

    def resolve_environment(self, task: Task) -> ResolvedEnvironment:
        """
        Resolve the full execution environment (runner + interpreter) for a task.

        Runner resolution order (highest to lowest precedence):
        1. Recipe's global_runner_override (from CLI --runner)
        2. Task's explicit runner field (includes blanket runner if applied)
        3. Recipe's default_runner
        4. Session default runner (from get_session_default_runner)

        Tiers 1-2 are explicit, 3-4 are implied. A task that sets its own
        ``interpreter`` under a merely *implied* containerised runner runs on
        the host with that interpreter instead: the container was never asked
        for, so it is bypassed rather than launched.

        Interpreter resolution order (highest to lowest precedence):
        1. CLI --interpreter override (a name in the interpreters section)
        2. Task's explicit ``interpreter`` (a name in the interpreters section)
        3. The resolved runner's ``interpreter``
        4. Recipe's default_interpreter (from 'interpreters: default:')
        5. sh, for a containerised runner with no interpreter of its own
        6. The session/platform default interpreter

        Note: Pinned tasks (pin_runner=true) must have runner specified.

        Args:
        task: Task to resolve the environment for

        Returns:
        ResolvedEnvironment with the effective runner name, the concrete
        runner (None if the name is not defined in the recipe), and the
        interpreter that will run the task's command
        """
        # Validate pinned tasks have a runner specified
        if task.pin_runner and not task.runner:
            raise ValueError(
                f"Task '{task.name}' has pin_runner=true but no runner specified. "
                f"Pinned tasks must explicitly declare their runner."
            )

        runner_explicit = True
        if self.recipe.global_runner_override:
            runner_name = self.recipe.global_runner_override
            runner = self.recipe.get_runner(runner_name)
        elif task.runner:
            runner_name = task.runner
            runner = self.recipe.get_runner(runner_name)
        else:
            runner_explicit = False
            if self.recipe.default_runner:
                runner_name = self.recipe.default_runner
                runner = self.recipe.get_runner(runner_name)
            else:
                runner = self._session_default_runner
                runner_name = runner.name

        host_bypassed = False
        if (
            task.interpreter
            and not runner_explicit
            and isinstance(runner, ContainerisedRunner)
        ):
            runner = self._session_default_runner
            runner_name = runner.name
            host_bypassed = True

        if self.recipe.global_interpreter_override:
            interpreter = self.recipe.interpreters[self.recipe.global_interpreter_override]
        elif task.interpreter:
            interpreter = self.recipe.interpreters[task.interpreter]
        elif (
            runner is not None
            and runner.interpreter is not None
            # The platform-default session runner's interpreter is a fallback,
            # not a user choice - it must not shadow default_interpreter.
            and runner.name != PLATFORM_DEFAULT_RUNNER_NAME
        ):
            interpreter = runner.interpreter
        elif self.recipe.default_interpreter:
            interpreter = self.recipe.interpreters[self.recipe.default_interpreter]
        elif isinstance(runner, ContainerisedRunner):
            # A Docker runner with no interpreter defaults to sh (always
            # present in a container).
            interpreter = container_default_interpreter()
        elif isinstance(runner, NixRunner):
            # A Nix runner with no interpreter defaults to bash (devShells
            # conventionally assume a bash-like environment).
            interpreter = nix_default_interpreter()
        else:
            interpreter = (
                self._session_default_runner.interpreter
                or platform_default_interpreter()
            )

        return ResolvedEnvironment(
            runner_name=runner_name,
            runner=runner,
            interpreter=interpreter,
            host_bypassed=host_bypassed,
        )

    def _get_effective_runner_name(self, task: Task) -> str:
        """The effective runner name for a task (see resolve_environment)."""
        return self.resolve_environment(task).runner_name

    def _resolve_interpreter(self, task: Task) -> Interpreter:
        """The Interpreter that runs a task's command (see resolve_environment)."""
        return self.resolve_environment(task).interpreter

    @staticmethod
    def _interpreter_identity(interpreter: Interpreter) -> str:
        """A stable string identity for hashing (cmd + ext + preamble)."""
        return f"{interpreter.cmd}\x00{interpreter.ext}\x00{interpreter.preamble}"

    def check_task_status(
        self,
        task: Task,
        args_dict: dict[str, Any],
        process_runner: ProcessRunner,
        force: bool = False,
    ) -> TaskStatus:
        """
        Check if a task needs to run.

        A task executes if ANY of these conditions are met:
        1. Force flag is set (--force)
        2. Task definition hash differs from cached state
        3. Runner definition has changed
        4. Any explicit inputs have newer mtime than last_run
        5. Any implicit inputs (from deps) have changed
        6. No cached state exists for this task+args combination
        7. Task has no inputs (always runs)
        8. Different arguments than any cached execution

        Args:
        task: Task to check
        args_dict: Arguments for this task execution
        process_runner: ProcessRunner instance for subprocess execution
        force: If True, ignore freshness and force execution

        Returns:
        TaskStatus indicating whether task will run and why
        """
        # If force flag is set, always run
        if force:
            self.logger.debug(f"Task '{task.name}' will run: force flag specified")
            return TaskStatus(
                task_name=task.name,
                will_run=True,
                reason="forced",
            )

        # Compute hashes (include effective environment and dependencies)
        resolved = self.resolve_environment(task)
        effective_env = resolved.runner_name
        task_hash = self.task_hash(task, resolved)
        self.logger.trace(f"Task hash for '{task.name}': {task_hash}")
        args_hash = hash_args(args_dict) if args_dict else None
        if args_hash:
            self.logger.trace(f"Args hash: {args_hash}")
        cache_key = make_cache_key(task_hash, args_hash)
        self.logger.trace(f"Cache key: {cache_key}")

        # Check if task has no inputs (always runs)
        # This check happens early to match original behavior
        all_inputs = self._get_all_inputs(task, args_dict)
        if not all_inputs:
            cached_state = self.state.get(cache_key)
            self.logger.debug(f"Task '{task.name}' will run: task has no inputs (always runs)")
            return TaskStatus(
                task_name=task.name,
                will_run=True,
                reason="no_inputs",
                last_run=datetime.fromtimestamp(cached_state.last_run) if cached_state else None,
            )

        # Check cached state
        cached_state = self.state.get(cache_key)
        if cached_state is None:
            self.logger.trace(f"No cached state found for cache key: {cache_key}")
            self.logger.debug(f"Task '{task.name}' will run: no previous execution found")
            return TaskStatus(
                task_name=task.name,
                will_run=True,
                reason="never_run",
            )

        self.logger.trace(f"Found cached state for '{task.name}' (last run: {datetime.fromtimestamp(cached_state.last_run).isoformat()})")

        env_changed = self._check_runner_changed(
            task, cached_state, effective_env, process_runner
        )
        if env_changed:
            self.logger.debug(f"Task '{task.name}' will run: runner definition changed")
            return TaskStatus(
                task_name=task.name,
                will_run=True,
                reason="environment_changed",
                last_run=datetime.fromtimestamp(cached_state.last_run),
            )

        try:
            stale = self._check_files(
                task, args_dict, cached_state, all_inputs, process_runner
            )
        except CannotLookUpFiles as e:
            self.logger.debug(f"Task '{task.name}' will run: cannot look up its files, for want of {e}")
            return TaskStatus(
                task_name=task.name,
                will_run=True,
                reason="cannot_look_up_files",
                last_run=datetime.fromtimestamp(cached_state.last_run),
            )
        if stale:
            return stale

        # Inputs/outputs are fresh. For a containerised task, the probe above will
        # have (cache-aware) built the image; if its ID differs
        # from the stored one, the environment changed and the task must re-run.
        if self._image_fingerprint_changed(task, cached_state, process_runner):
            self.logger.debug(f"Task '{task.name}' will run: container image changed")
            return TaskStatus(
                task_name=task.name,
                will_run=True,
                reason="environment_changed",
                last_run=datetime.fromtimestamp(cached_state.last_run),
            )

        # Task is fresh
        self.logger.debug(f"Task '{task.name}' is up-to-date, skipping")
        return TaskStatus(
            task_name=task.name,
            will_run=False,
            reason="fresh",
            last_run=datetime.fromtimestamp(cached_state.last_run),
        )

    def _check_files(
        self,
        task: Task,
        args_dict: dict[str, Any],
        cached_state: TaskState,
        all_inputs: list[str],
        process_runner: ProcessRunner,
    ) -> TaskStatus | None:
        """
        Why the task's input or output files mean it has to run, or None if they
        do not.

        Raises:
            CannotLookUpFiles: If the task's runner has no means of listing files.
        """
        changed_files = self._check_inputs_changed(
            task, cached_state, all_inputs, process_runner, args_dict
        )
        if changed_files:
            files_list = ", ".join(changed_files)
            self.logger.debug(f"Task '{task.name}' will run: inputs changed: {files_list}")
            return TaskStatus(
                task_name=task.name,
                will_run=True,
                reason="inputs_changed",
                changed_files=changed_files,
                last_run=datetime.fromtimestamp(cached_state.last_run),
            )

        # Check if declared outputs are missing
        missing_outputs = self._check_outputs_missing(
            task, cached_state, process_runner, args_dict
        )
        if missing_outputs:
            outputs_list = ", ".join(missing_outputs)
            self.logger.debug(f"Task '{task.name}' will run: outputs missing: {outputs_list}")
            return TaskStatus(
                task_name=task.name,
                will_run=True,
                reason="outputs_missing",
                changed_files=missing_outputs,
                last_run=datetime.fromtimestamp(cached_state.last_run),
            )

        return None

    @staticmethod
    def _get_task_output_type(
        user_inputted_value: TaskOutputTypes | None, task: Task
    ) -> TaskOutputTypes:
        if user_inputted_value is None:
            if task.task_output is not None:
                return task.task_output

            return TaskOutputTypes.ALL

        return user_inputted_value

    def execute_task(
        self,
        task_name: str,
        user_inputted_task_output_types: TaskOutputTypes | None,
        args_dict: dict[str, Any] | None = None,
        force: bool = False,
        only: bool = False,
    ) -> dict[str, TaskStatus]:
        """
        Execute a task and its dependencies.

        Args:
        task_name: Name of task to execute
        task_output_type: TaskOutputTypes enum value for controlling subprocess output
        args_dict: Arguments to pass to the task
        force: If True, ignore freshness and re-run all tasks
        only: If True, run only the specified task without dependencies (implies force=True)

        Returns:
        Dictionary of task names to their execution status

        Raises:
        ExecutionError: If task execution fails
        """
        if args_dict is None:
            args_dict = {}

        # When only=True, force execution (ignore freshness)
        if only:
            force = True

        # The target can name its dependencies' outputs even if they don't run
        full_order = resolve_execution_order(self.recipe, task_name, args_dict)
        if only:
            # Only execute the target task, skip dependencies
            execution_order = [(task_name, args_dict)]
            self.logger.debug(f"Skipping dependencies (--only mode)")
        else:
            # Execute task and all dependencies
            execution_order = full_order
            task_names = [name for name, _ in execution_order]
            self.logger.debug(f"Execution order: {' -> '.join(task_names)}")

        # Work out the paths behind {{ dep.*.outputs.* }}, in topological order
        resolve_dependency_output_references(
            self.recipe, full_order, render_pattern=self.render_pattern
        )

        # Resolve self-references in topological order
        # This substitutes {{ self.inputs.* }} and {{ self.outputs.* }} templates
        resolve_self_references(self.recipe, execution_order)

        # Single phase: Check and execute incrementally
        statuses: dict[str, TaskStatus] = {}
        for name, task_args in execution_order:
            task = self.recipe.tasks[name]

            # Convert None to {} for internal use (None is used to distinguish simple deps in graph)
            args_dict_for_execution = task_args if task_args is not None else {}

            process_runner = self._process_runner_factory(
                self._get_task_output_type(user_inputted_task_output_types, task),
                self.logger,
            )

            # Check if task needs to run (based on CURRENT filesystem state)
            status = self.check_task_status(
                task, args_dict_for_execution, process_runner, force=force
            )

            # Use a key that includes args for status tracking
            # Only include regular (non-exported) args in status key for parameterized dependencies
            # For the root task (invoked from CLI), status key is always just the task name
            # For dependencies with parameterized invocations, include the regular args
            is_root_task = name == task_name
            if (
                not is_root_task
                and args_dict_for_execution
                and self._has_regular_args(task)
            ):
                import json

                # Filter to only include regular (non-exported) args
                regular_args = self._filter_regular_args(task, args_dict_for_execution)
                if regular_args:
                    args_str = json.dumps(
                        regular_args, sort_keys=True, separators=(",", ":")
                    )
                    status_key = f"{name}({args_str})"
                else:
                    status_key = name
            else:
                status_key = name
            statuses[status_key] = status

            # Execute immediately if needed
            if status.will_run:
                # Warn if re-running due to missing outputs
                if status.reason == "outputs_missing":
                    self.logger.log(
                        LogLevel.WARN,
                        f"Warning: Re-running task '{name}' because declared outputs are missing",
                    )

                self._run_task(task, args_dict_for_execution, process_runner)

        return statuses

    @staticmethod
    def _parse_call_chain(call_chain: str) -> list[tuple[str, str]]:
        """
        Parse TT_CALL_CHAIN environment variable into list of (cache_key, task_name) tuples.

        Args:
        call_chain: Comma-separated entries in 'cache_key:task_name' format

        Returns:
        List of (cache_key, task_name) tuples in the call chain (empty list if chain is empty)
        """
        if not call_chain.strip():
            return []

        entries = []
        for entry in call_chain.split(","):
            entry = entry.strip()
            if not entry:
                continue
            # Split on first ':' to separate cache_key from task_name
            parts = entry.split(":", 1)
            if len(parts) == 2:
                cache_key, task_name = parts
                entries.append((cache_key, task_name))
        return entries

    @staticmethod
    def _make_call_chain_entry(cache_key: str, task_name: str) -> str:
        """
        Create call chain entry in format 'cache_key:task_name'.

        Args:
            cache_key: Unique cache key for this task execution (hash of task + args)
            task_name: Human-readable task name for error messages

        Returns:
            Formatted call chain entry
        """
        return f"{cache_key}:{task_name}"

    @staticmethod
    def _resolve_container_path(host_path: Path, volumes: list[str]) -> Path:
        """
        Resolve the container path for a given host path based on volume mounts.

        Args:
            host_path: Host file system path
            volumes: List of volume mount specifications (e.g., ["./src:/app/src", ".:/workspace"])

        Returns:
            Container path if a matching volume mount is found, otherwise the host path
        """
        # Resolve host_path to absolute to handle relative paths like "."
        host_path = host_path.resolve()

        # Check each volume mount to see if it covers the host_path
        for volume in volumes:
            # Parse volume specification: "host:container[:mode]"
            parts = volume.split(":")
            if len(parts) < 2:
                continue

            mount_host = parts[0]
            mount_container = parts[1]

            # Resolve mount_host to absolute
            mount_host_path = Path(mount_host).resolve()

            # Check if host_path is within or equal to mount_host_path
            try:
                # Get the relative path from mount_host to host_path
                rel_path = host_path.relative_to(mount_host_path)
                # Return the corresponding container path
                if str(rel_path) == ".":
                    return Path(mount_container)
                else:
                    return Path(mount_container) / rel_path
            except ValueError:
                # host_path is not relative to mount_host_path, try next volume
                continue

        # No matching volume mount found, return host path
        return host_path

    def _validate_nested_docker_runner(
        self, task: Task, current_containerized_runner: str
    ) -> bool:
        """
        Validate runner compatibility when already inside a container.

        Args:
            task: Task to validate
            current_containerized_runner: Name of the current containerized runner

        Returns:
            bool: True if shell execution should be forced (compatible scenario)

        Raises:
            ExecutionError: If task requires incompatible Docker runner

        """
        resolved = self.resolve_environment(task)
        task_runner_name = resolved.runner_name

        # Task specifies a runner - check if it's compatible
        if task_runner_name and task_runner_name != current_containerized_runner:
            task_runner = resolved.runner

            # REFINED REJECTION LOGIC:
            # Only reject if:
            # 1. Task has runner specified (checked above via task_runner_name)
            # 2. The specified runner is Docker-based
            # 3. The runner differs from current container's runner
            # 4. We're in the same project (cross-project invocations are allowed)
            if task_runner and isinstance(task_runner, ContainerisedRunner):
                # Check if this is a cross-project invocation
                parent_project_root = os.environ.get("TT_PROJECT_ROOT", "").strip()
                current_project_root = str(self.recipe.project_root)

                # Allow Docker runner transition if we're in a different project
                if parent_project_root and parent_project_root != current_project_root:
                    # Different project - allow the Docker runner transition
                    return True

                raise ExecutionError(
                    f"Task '{task.name}' requires containerized runner '{task_runner_name}' "
                    f"but is currently executing inside runner '{current_containerized_runner}'. "
                    f"Nested Docker-in-Docker invocations across different containerized runners are not supported. "
                    f"Either remove the runner specification from '{task.name}', ensure it matches "
                    f"the parent task's runner, or use a shell-only runner."
                )

        # If we get here, either:
        # - Same containerized runner name → use it directly
        # - Different shell-only runner → allowed, use its shell/preamble
        # - No runner specified → use shell execution in current container
        return True

    def _run_task(
        self, task: Task, args_dict: dict[str, Any], process_runner: ProcessRunner
    ) -> None:
        """
        Execute a single task.

        Args:
        task: Task to execute
        args_dict: Arguments to substitute in command
        process_runner: ProcessRunner instance for subprocess execution

        Raises:
        ExecutionError: If task execution fails
        """
        # Capture timestamp at task start for consistency (in UTC)
        task_start_time = datetime.now(timezone.utc)

        # Check for recursion via TT_CALL_CHAIN
        current_chain = os.environ.get(self.TT_CALL_CHAIN_ENV_VAR, "")
        chain_list = self._parse_call_chain(current_chain)

        # Use fully-qualified task name (includes import prefix if any)
        task_fqn = task.name  # Already includes import prefix from parser

        # Generate cache key for this task execution (includes args hash)
        cache_key = self._cache_key(task, args_dict)

        # Check if this task execution (same task + args) is already in the call chain
        cache_keys_in_chain = [entry[0] for entry in chain_list]
        if cache_key in cache_keys_in_chain:
            # Recursion detected - build cycle path for error message
            cycle_start_idx = cache_keys_in_chain.index(cache_key)
            # Extract task names from tuples for display
            task_names_in_cycle = [entry[1] for entry in chain_list[cycle_start_idx:]]
            cycle_path = task_names_in_cycle + [task_fqn]
            cycle_str = " -> ".join(cycle_path)

            raise ExecutionError(
                f"Recursion detected in task invocation chain:\n"
                f"{cycle_str}\n\n"
                f"Task '{task_fqn}' is already running in the call chain.\n"
                f"This would create an infinite loop."
            )

        # Add current task to chain for child processes
        current_entry = self._make_call_chain_entry(cache_key, task_fqn)
        # Build chain string from existing entries plus current
        chain_entries = [f"{k}:{n}" for k, n in chain_list] + [current_entry]
        updated_chain = ",".join(chain_entries) if chain_entries else current_entry

        # Check if we're already inside a containerized runner
        # Note: Only proceed if the variable is set AND non-empty
        # An empty string means we're not in a containerized environment
        current_containerized_runner = os.environ.get("TT_CONTAINERIZED_RUNNER", "").strip()
        force_shell_execution = False

        if current_containerized_runner:
            # We're inside a container - validate runner compatibility
            force_shell_execution = self._validate_nested_docker_runner(
                task, current_containerized_runner
            )

        # Record the state file's hash before execution
        # This allows us to skip re-reading if no nested tt calls modified it
        initial_state_hash = self.state.get_hash()

        regular_args, exported_args, exported_env_vars = self._split_task_args(
            task, args_dict
        )

        self_maps = self._rendered_self_maps(task, args_dict)
        task_working_dir = self._rendered_working_dir(task, args_dict, task_start_time)
        working_dir = self._host_working_dir(task, args_dict, task_start_time)

        # Collect all built-in variables (including tt.working_dir now that it's resolved)
        builtin_vars = self._collect_builtin_variables(
            task, working_dir, task_start_time
        )

        # Render built-in variables, arguments, and environment variables in command.
        # Variables (var.*), dependency outputs (dep.*) and self-references (self.*)
        # were already resolved in earlier phases, so only tt/arg/env remain here.
        cmd = self._render_field(
            task.cmd, builtin_vars, regular_args, exported_args, task.name, self_maps
        )

        # Resolve the execution environment (runner + interpreter) once; the
        # shebang check compares against the interpreter and routing follows
        # the resolved runner (host-bypass included).
        resolved = self.resolve_environment(task)
        # Rendered here rather than in resolve_environment, which runs before
        # the task is hashed: the hash holds the unrendered definition plus
        # the values behind its references (decision 5), so rendering earlier
        # would fold rendered text into it. A containerised runner's
        # interpreter is rendered on the way into the container; this is the
        # same step for the path that stays on the host.
        interpreter = self._render_interpreter(resolved.interpreter, builtin_vars)

        # Warn if the user wrote a shebang in cmd: it has no effect because the
        # interpreter is always invoked explicitly, not by running the script directly.
        self._warn_if_cmd_has_shebang(cmd, interpreter)

        env = resolved.runner

        # Execute command
        self.logger.log(LogLevel.INFO, f"Running: {task.name}")

        # Route to Docker execution or regular execution
        if not force_shell_execution and env and isinstance(env, ContainerisedRunner):
            # Docker execution path - launch container
            self._check_is_a_folder(self._folder_to_run_docker_from(env, working_dir))
            self._run_task_in_docker(
                task,
                env,
                cmd,
                working_dir,
                interpreter,
                process_runner,
                exported_env_vars,
                updated_chain,
                task_working_dir,
            )
        else:
            # Shell execution path - either local or inside an existing container.
            # The interpreter (and its preamble) is resolved the same way in both
            # cases; a nested-in-container task uses its runner's interpreter.
            # A Nix runner stays on this path: it only adds the realised
            # devShell environment, it provides no isolation.
            self._check_is_a_folder(working_dir)
            extra_env = None
            if env and isinstance(env, NixRunner):
                env = env.with_paths_filled_in(
                    lambda text: self._render_runner_field(text, builtin_vars)
                )
                devshell_env = self.nix_manager.realise_env(env, process_runner)
                extra_env = nix_module.merge_devshell_path(
                    devshell_env, os.environ.get("PATH")
                )
            self._run_command_as_script(
                cmd,
                working_dir,
                task.name,
                interpreter,
                process_runner,
                exported_env_vars,
                updated_chain,
                extra_env=extra_env,
            )

        # Reload state from disk to capture any updates from nested tt calls
        # Only reload if the state file contents have changed since we started
        current_state_hash = self.state.get_hash()
        if current_state_hash != initial_state_hash:
            self.state.load()

        # Update state
        try:
            self._update_state(task, args_dict, process_runner)
        except CannotLookUpFiles as e:
            # With no state recorded the task runs next time, which is always safe
            self._warn_that_files_cannot_be_looked_up(task, args_dict, e)

    @staticmethod
    def _check_is_a_folder(working_dir: Path) -> None:
        """
        Checked before a task runs, as the operating system reports a missing
        folder in the same way as a missing program.
        """
        if not working_dir.exists():
            raise ExecutionError(f"The working directory '{working_dir}' does not exist")
        if not working_dir.is_dir():
            raise ExecutionError(f"The working directory '{working_dir}' is not a folder")

    def _warn_that_files_cannot_be_looked_up(
        self, task: Task, args_dict: dict[str, Any], missing: CannotLookUpFiles
    ) -> None:
        if not self._get_all_inputs(task, args_dict):
            # It runs every time in any case
            return
        self.logger.warn(
            f"[yellow]Warning: task '{task.name}' will run every time. Whether its "
            f"files have changed cannot be checked, because the image of runner "
            f"'{self._get_effective_runner_name(task)}' does not have {missing}.[/yellow]"
        )

    def _warn_if_cmd_has_shebang(self, cmd: str, interpreter: Interpreter) -> None:
        """Warn if a shebang in the task cmd field will be ineffective.

        On Windows shebangs are ignored entirely. On other platforms the
        shebang has no effect because the interpreter is invoked explicitly;
        warn only when the shebang specifies a different interpreter than the
        one that will actually run the script (a silent mismatch is confusing).
        """
        stripped = cmd.lstrip()
        if not stripped.startswith("#!"):
            return

        shebang_line = stripped.split("\n")[0]

        if platform.system() == "Windows":
            self.logger.warn(
                "[yellow]Shebang detected in cmd. "
                "On Windows, shebangs are ignored entirely.[/yellow]"
            )
            return

        shebang_interpreter = _extract_shebang_interpreter(shebang_line)
        # interpreter.cmd is stored verbatim from YAML and may be a full path
        # and/or carry arguments (e.g. '/bin/bash', 'python3 -u'). Compare bare
        # interpreter names so an agreeing shebang doesn't trip a false warning.
        cmd_tokens = shlex.split(interpreter.cmd)
        interpreter_name = os.path.basename(cmd_tokens[0]) if cmd_tokens else ""
        if shebang_interpreter is not None and shebang_interpreter != interpreter_name:
            self.logger.warn(
                f"[yellow]Shebang in cmd specifies '{shebang_interpreter}' but the task will "
                f"run with '{interpreter.cmd}'. The shebang has no effect — set 'interpreter:' "
                f"to choose a non-default interpreter.[/yellow]"
            )

    def _run_command_as_script(
        self,
        cmd: str,
        working_dir: Path,
        task_name: str,
        interpreter: Interpreter,
        process_runner: ProcessRunner,
        exported_env_vars: dict[str, str] | None = None,
        call_chain: str | None = None,
        extra_env: dict[str, str] | None = None,
    ) -> None:
        """
        Execute a command via temporary script file (unified execution path).

        This method handles both single-line and multi-line commands by writing
        them to a temporary script file and executing the script. This provides
        consistent behavior and applies the interpreter's preamble to all commands.

        The interpreter's invocation is prepended to the script path when
        invoking the subprocess, e.g. ["python"] + ["/tmp/script"] →
        ["python", "/tmp/script"], used verbatim on any platform.

        Args:
        cmd: Command string (single-line or multi-line)
        working_dir: Working directory
        task_name: Task name (for error messages)
        interpreter: Interpreter used to invoke the temp script
        process_runner: ProcessRunner instance to use for subprocess execution
        exported_env_vars: Exported arguments to set as environment variables
        call_chain: TT_CALL_CHAIN value for recursion detection
        extra_env: Runner-provided environment (e.g. a realised Nix devShell)
            layered between the host environment and the exported args

        Raises:
        ExecutionError: If command execution fails
        """
        # Prepare environment with exported args and call chain
        env = self._prepare_env_with_exports(exported_env_vars, call_chain, extra_env)

        # Create temporary script using context manager. The interpreter is passed
        # explicitly in the subprocess call, so no shebang is needed. The script
        # extension is the interpreter's literal ext (empty = no extension).
        with TempScript(
            logger=self.logger,
            cmd=cmd,
            preamble=interpreter.preamble,
            interpreter=interpreter,
        ) as script_path:
            run_cmd = interpreter.invocation + [str(script_path)]

            # Execute script file
            try:
                # If streams support fileno, pass them directly (most efficient).
                # CliRunner uses StringIO which has fileno() but raises on call,
                # so capture and write manually in that case.
                if not (_supports_fileno(sys.stdout) and _supports_fileno(sys.stderr)):
                    # CliRunner path: capture and write manually
                    result = process_runner.run(
                        run_cmd,
                        cwd=working_dir,
                        check=True,
                        capture_output=True,
                        text=True,
                        env=env,
                    )
                    if result.stdout:
                        sys.stdout.write(result.stdout)
                    if result.stderr:
                        sys.stderr.write(result.stderr)
                else:
                    process_runner.run(
                        run_cmd,
                        cwd=working_dir,
                        check=True,
                        stdout=sys.stdout,
                        stderr=sys.stderr,
                        env=env,
                    )
            except FileNotFoundError as e:
                # Check if this is a containerized environment
                # Note: Only proceed if the variable is set AND non-empty
                current_containerized_runner = os.environ.get("TT_CONTAINERIZED_RUNNER", "").strip()
                if current_containerized_runner and ("tt" in cmd or "tasktree" in cmd):
                    raise ExecutionError(
                        f"Task '{task_name}' failed: Command not found. "
                        f"When running nested tasks inside Docker container '{current_containerized_runner}', "
                        f"the 'tt' binary must be installed in the container image. "
                        f"Add 'RUN pip install tasktree' to your Dockerfile, or use an image that has "
                        f"the tasktree package installed."
                    ) from e
                else:
                    raise ExecutionError(
                        f"Task '{task_name}' failed: Command not found. {e}"
                    ) from e
            except subprocess.CalledProcessError as e:
                raise ExecutionError(
                    f"Task '{task_name}' failed with exit code {e.returncode}"
                )

    def _substitute_builtin_in_runner(
        self, env: Runner, builtin_vars: dict[str, str]
    ) -> Runner:
        """
        Substitute builtin and environment variables in runner fields.

        Args:
        env: Runner to process
        builtin_vars: Built-in variable values

        Returns:
        New Runner with builtin and environment variables substituted

        Raises:
        ValueError: If builtin variable or environment variable is not defined
        """
        # Substitute in volumes
        substituted_volumes = (
            [self._render_runner_field(vol, builtin_vars) for vol in env.volumes]
            if env.volumes
            else []
        )

        # Substitute in env_vars values
        substituted_env_vars = (
            {
                key: self._render_runner_field(value, builtin_vars)
                for key, value in env.env_vars.items()
            }
            if env.env_vars
            else {}
        )

        # Substitute in ports
        substituted_ports = (
            [self._render_runner_field(port, builtin_vars) for port in env.ports]
            if env.ports
            else []
        )

        # Substitute in working_dir
        substituted_working_dir = (
            self._render_runner_field(env.working_dir, builtin_vars)
            if env.working_dir
            else ""
        )

        def subst(s: str) -> str:
            return self._render_runner_field(s, builtin_vars)

        # Substitute in docker build args
        substituted_build_args = [subst(arg) for arg in env.args.build]

        # Substitute in docker run args
        substituted_run_args = [subst(arg) for arg in env.args.run]

        # Substitute in the interpreter (cmd and preamble)
        substituted_interpreter = None
        if env.interpreter is not None:
            substituted_interpreter = replace(
                env.interpreter,
                cmd=subst(env.interpreter.cmd),
                preamble=subst(env.interpreter.preamble) if env.interpreter.preamble else "",
            )

        # Where the image comes from differs by kind of runner
        if isinstance(env, DockerImageRunner):
            image_source = {"image": subst(env.image)}
        else:
            filled = env.with_paths_filled_in(subst)
            image_source = {"dockerfile": filled.dockerfile, "context": filled.context}

        # Create new environment with substituted values
        return replace(
            env,
            platform=subst(env.platform),
            volumes=substituted_volumes,
            env_vars=substituted_env_vars,
            ports=substituted_ports,
            working_dir=substituted_working_dir,
            args=DockerArgs(build=substituted_build_args, run=substituted_run_args),
            interpreter=substituted_interpreter,
            **image_source,
        )

    def _run_task_in_docker(
        self,
        task: Task,
        env: Any,
        cmd: str,
        working_dir: Path,
        interpreter: Interpreter,
        process_runner: ProcessRunner,
        exported_env_vars: dict[str, str] | None = None,
        call_chain: str | None = None,
        task_working_dir: str = ".",
    ) -> None:
        """
        Execute task inside Docker container.

        Args:
        task: Task to execute
        env: Docker environment configuration
        cmd: Command to execute
        working_dir: Host working directory
        interpreter: Resolved interpreter for the task
        process_runner: ProcessRunner instance to use for subprocess execution
        exported_env_vars: Exported arguments to set as environment variables
        call_chain: TT_CALL_CHAIN value for recursion detection
        task_working_dir: The task's own working_dir, rendered

        Raises:
        ExecutionError: If Docker execution fails
        """
        # Get builtin variables for substitution in environment fields
        task_start_time = datetime.now(timezone.utc)
        builtin_vars = self._collect_builtin_variables(
            task, working_dir, task_start_time
        )

        # Substitute builtin variables in environment fields (volumes, env_vars, etc.)
        env = self._substitute_builtin_in_runner(env, builtin_vars)

        # Resolve container working directory (see _container_working_dir).
        container_working_dir = self._container_working_dir(
            task_working_dir, env, working_dir
        )

        # Validate and merge exported args with env vars (exported args take precedence)
        docker_env_vars = env.env_vars.copy() if env.env_vars else {}

        # Add nested invocation support environment variables
        docker_env_vars["TT_CONTAINERIZED_RUNNER"] = env.name

        # Resolve container path for project root from volume mounts
        container_project_root = self._resolve_container_path(
            self.recipe.project_root, env.volumes or []
        )
        docker_env_vars["TT_PROJECT_ROOT"] = str(container_project_root)

        # Add call chain for recursion detection
        if call_chain:
            docker_env_vars[self.TT_CALL_CHAIN_ENV_VAR] = call_chain

        if exported_env_vars:
            # Check for protected environment variable overrides
            for key in exported_env_vars:
                if key in self.PROTECTED_ENV_VARS:
                    raise ValueError(
                        f"Cannot override protected environment variable: {key}\n"
                        f"Protected variables are: {', '.join(sorted(self.PROTECTED_ENV_VARS))}"
                    )
            docker_env_vars.update(exported_env_vars)

        # The state file lives in the project root, which is bind-mounted into the
        # container, so nested `tt` calls read/write the same .tasktree-state with no
        # special mount. Ensure it exists so the bind mount (the repo) already
        # contains it before the container starts.
        if not self.state.state_path.exists():
            self.state.state_path.touch()

        # Create modified environment with merged env vars using dataclass replace
        modified_env = replace(env, env_vars=docker_env_vars)

        # Execute in container
        try:
            self.docker_manager.run_in_container(
                env=modified_env,
                cmd=cmd,
                working_dir=self._folder_to_run_docker_from(env, working_dir),
                container_working_dir=container_working_dir,
                process_runner=process_runner,
                interpreter=interpreter,
            )
        except docker_module.DockerError as e:
            raise ExecutionError(str(e)) from e

    def _host_working_dir(
        self,
        task: Task,
        args_dict: dict[str, Any] | None = None,
        start_time: datetime | None = None,
    ) -> Path:
        """The folder on the host that a task runs in, and its patterns are under."""
        return (
            self.recipe.project_root
            / self._host_runner_folder(task, start_time)
            / self._rendered_working_dir(task, args_dict, start_time)
        )

    def _host_runner_folder(self, task: Task, start_time: datetime | None) -> str:
        """
        The working_dir of a task's runner, or empty if it has none or if it is a
        folder in a container.
        """
        runner = self.resolve_environment(task).runner
        if runner is None or isinstance(runner, ContainerisedRunner):
            return ""
        return self._render_runner_field(
            runner.working_dir,
            self._collect_early_builtin_variables(
                task, start_time or datetime.now(timezone.utc)
            ),
        )

    def _rendered_working_dir(
        self,
        task: Task,
        args_dict: dict[str, Any] | None = None,
        start_time: datetime | None = None,
    ) -> str:
        """
        A task's own working_dir, with its templates filled in.

        A task that is running gives its start_time, so that a timestamp here is
        the same as in its command.

        Raises:
        ExecutionError: If it refers to itself, as {{ tt.working_dir }}
        """
        self._validate_no_working_dir_circular_ref(task.working_dir)
        regular_args, exported_args, _ = self._split_task_args(task, args_dict or {})
        return self._render_field(
            task.working_dir,
            self._collect_early_builtin_variables(
                task, start_time or datetime.now(timezone.utc)
            ),
            regular_args,
            exported_args,
            task.name,
            self._rendered_self_maps(task, args_dict),
        )

    def _validate_no_working_dir_circular_ref(self, text: str) -> None:
        """
        Validate that working_dir field does not contain {{ tt.working_dir }}.

        Using {{ tt.working_dir }} in the working_dir field creates a circular dependency.

        Args:
        text: The working_dir field value to validate

        Raises:
        ExecutionError: If {{ tt.working_dir }} placeholder is found
        """
        if "working_dir" in self.recipe.references(text)["tt"]:
            raise ExecutionError(
                "Cannot use {{ tt.working_dir }} in the 'working_dir' field.\n\n"
                "This creates a circular dependency (working_dir cannot reference itself).\n"
                "Other built-in variables like {{ tt.task_name }} or {{ tt.timestamp }} are allowed."
            )

    def _render_field(
        self,
        text: str,
        builtin_vars: dict[str, str],
        regular_args: dict[str, Any],
        exported_args: set[str] | None,
        task_name: str,
        self_maps: dict[str, Any] | None = None,
    ) -> str:
        """
        Render a task field against the namespaces available to it.

        Those are built-ins, arguments, the environment, variables, the outputs
        of dependencies, and -- for fields given self_maps -- the task's own
        inputs and outputs.

        Args:
        text: Field text containing remaining {{ ... }} placeholders
        builtin_vars: Built-in variable values (the tt namespace)
        regular_args: Non-exported argument values (the arg namespace)
        exported_args: Exported argument names (referencing one is an error)
        task_name: Current task name, used in error messages
        self_maps: The task's own rendered inputs and outputs, as
                   _rendered_self_maps returns them, for fields where
                   {{ self.* }} is meaningful. Omitted for the patterns
                   those maps are built from, which cannot refer to
                   themselves.

        Returns:
        The rendered field text

        Raises:
        ValueError: If a placeholder cannot be resolved or the template is malformed
        """
        from tasktree.rendering import render
        from tasktree.task_config import build_task_config

        config = build_task_config(
            variables=self.recipe.evaluated_variables,
            variable_templates=self.recipe.variable_templates,
            dep_outputs=self._dependency_outputs(task_name),
            args=regular_args,
            exported_args=exported_args,
            builtins=builtin_vars,
            task_name=task_name,
            **(self_maps or {}),
        )
        return render(text, config, task_name=task_name)

    def _dependency_outputs(self, task_name: str) -> dict[str, dict[str, str]]:
        """The outputs of dependencies that a task refers to, by dependency."""
        task = self.recipe.get_task(task_name)
        return task.dependency_outputs if task else {}

    def _rendered_self_maps(
        self, task: Task, args_dict: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """
        The task's own inputs and outputs, rendered, for the self namespace.

        A self-reference puts one of the task's own paths into another of
        its fields. The path has to go in rendered: it is data by the time
        it lands, and a value that happens to contain a template -- an
        env-sourced variable, say -- would otherwise be rendered a second
        time and executed as one.

        A pattern may itself name another of the task's patterns, so the
        order they render in matters; field_order works it out and reports
        a loop. Nothing is cached: the patterns are few and small, and a
        cache keyed on the invocation would be a correctness risk out of
        proportion to the saving.

        Args:
        task: Task whose inputs and outputs form the namespace
        args_dict: Argument values for this invocation

        Returns:
        Keyword arguments for build_task_config's self namespace
        """
        from tasktree.field_order import render_own_patterns

        regular_args, exported_args, _ = self._split_task_args(task, args_dict or {})
        builtin_vars = self._collect_early_builtin_variables(task, datetime.now())

        def render(pattern: str, resolved_so_far: dict[str, Any]) -> str:
            return self._render_field(
                pattern,
                builtin_vars,
                regular_args,
                exported_args,
                task.name,
                resolved_so_far,
            )

        return render_own_patterns(
            task.name, task.inputs, task.outputs, render, self.recipe.references
        )

    @staticmethod
    def _split_task_args(
        task: Task, args_dict: dict[str, Any]
    ) -> tuple[dict[str, Any], set[str], dict[str, str]]:
        """
        Split a task's arguments into the three forms its callers need.

        Exported arguments are deliberately absent from the rendering
        context: they reach the task as environment variables, and
        referencing one as {{ arg.name }} is an error the renderer reports.

        Note: args_dict already has defaults applied by the CLI
        (cli.py:413-424).

        Args:
        task: Task whose argument specs say which name is exported
        args_dict: Argument values for this invocation

        Returns:
        (regular args by name, exported arg names, exported args as strings)
        """
        from tasktree.parser import parse_arg_spec

        regular_args: dict[str, Any] = {}
        exported_args: set[str] = set()
        exported_env_vars: dict[str, str] = {}

        for arg_spec in task.args:
            parsed = parse_arg_spec(arg_spec)
            if parsed.is_exported:
                exported_args.add(parsed.name)
                if parsed.name in args_dict:
                    exported_env_vars[parsed.name] = str(args_dict[parsed.name])
            elif parsed.name in args_dict:
                regular_args[parsed.name] = args_dict[parsed.name]

        return regular_args, exported_args, exported_env_vars

    def render_pattern(
        self, pattern: str, task: Task, args_dict: dict[str, Any] | None = None
    ) -> str:
        """
        Render one pattern belonging to a task.

        Public because the pieces that walk the dependency graph need it
        without owning rendering: graph.py says which pattern belongs to
        which invocation, and the CLI hands it to them. Used for the
        patterns a task inherits from a dependency, and for a dependency's
        output path on its way into another task's text -- both belong to
        the dependency, so they render in its context and against its own
        set of patterns rather than the dependent's.

        A pattern is matched, not executed, so a template left unrendered
        becomes a literal that matches nothing -- which looks like a task
        with no changed inputs rather than like an error.

        Only the built-ins that don't depend on working_dir are available:
        the working directory is resolved later, during execution, and a
        freshness check that resolved it early would be doing execution's
        work.

        Args:
        pattern: Input or output pattern, possibly containing templates
        task: Task the pattern belongs to
        args_dict: Argument values for that task's invocation

        Returns:
        The rendered pattern
        """
        regular_args, exported_args, _ = self._split_task_args(task, args_dict or {})
        return self._render_field(
            pattern,
            self._collect_early_builtin_variables(task, datetime.now()),
            regular_args,
            exported_args,
            task.name,
            self._rendered_self_maps(task, args_dict),
        )

    @staticmethod
    def _spec_templates(spec: ArgSpec) -> list[str]:
        """The string values of one argument spec that may hold templates."""
        values = [spec.default, spec.min_val, spec.max_val]
        values += list(spec.choices or ())
        return [value for value in values if isinstance(value, str)]

    def _spec_names_self(self, spec: ArgSpec) -> bool:
        """Whether an argument spec names one of the task's own patterns."""
        from tasktree.template_refs import collect_template_refs

        return any(
            collect_template_refs(value)["self"]
            for value in self._spec_templates(spec)
        )

    def _pattern_args(self, task: Task) -> set[str]:
        """The arguments the task's own patterns name."""
        named: set[str] = set()
        for pattern in self._own_pattern_texts(task):
            named |= {
                reference.split(".")[0]
                for reference in self.recipe.references(pattern)["arg"]
            }
        return named

    @staticmethod
    def _own_pattern_texts(task: Task) -> list[str]:
        """Every input and output pattern of a task, as text."""
        texts = []
        for pattern in list(task.inputs) + list(task.outputs):
            if isinstance(pattern, dict):
                texts += [v for v in pattern.values() if isinstance(v, str)]
            elif isinstance(pattern, str):
                texts.append(pattern)
        return texts

    def resolve_arg_specs(
        self, task: Task, parsed_specs: list[ArgSpec], given_args: dict[str, Any]
    ) -> list[ArgSpec]:
        """
        Settle the argument defaults that name one of the task's own inputs.

        This is the only order that can work. Resolving such a default needs
        the pattern rendered; rendering a pattern may need argument values;
        and those come from the defaults. So the arguments that were given
        on the command line and the defaults that name no self-reference are
        settled first, the patterns are rendered against those, and the
        remaining defaults are settled last.

        A pattern that names an argument still waiting on its own default is
        a genuine loop, and is reported as one.

        Args:
        task: The task whose arguments these are
        parsed_specs: The task's parsed argument specifications
        given_args: The values supplied on the command line, by name

        Returns:
        The specs, with the self-references in their values resolved. The
        list is returned unchanged when none of them names a self-reference,
        and when an argument a pattern needs has no value yet for a reason
        other than a loop -- the ordinary "missing required argument" report
        is the better error there.

        Raises:
        ValueError: If a pattern and an argument default wait on each other
        """
        pending = {spec.name for spec in parsed_specs if self._spec_names_self(spec)}
        if not pending:
            return parsed_specs

        settled = dict(given_args)
        for spec in parsed_specs:
            if spec.name in settled or spec.name in pending:
                continue
            if spec.default is not None:
                settled[spec.name] = spec.default

        needed = self._pattern_args(task)
        in_a_loop = sorted(needed & pending)
        if in_a_loop:
            waiting = ", ".join(in_a_loop)
            raise ValueError(
                f"Task '{task.name}': argument '{in_a_loop[0]}' has a default that "
                f"names one of the task's own inputs or outputs, and one of those "
                f"patterns names '{in_a_loop[0]}' in turn, so neither can be "
                f"resolved first (waiting on: {waiting}). Write one of them out in "
                f"full."
            )
        if needed - settled.keys():
            return parsed_specs

        self_maps = self._rendered_self_maps(task, settled)
        regular_args, exported_args, _ = self._split_task_args(task, settled)
        builtin_vars = self._collect_early_builtin_variables(task, datetime.now())

        def render(value: Any) -> Any:
            if not isinstance(value, str):
                return value
            return self._render_field(
                value,
                builtin_vars,
                regular_args,
                exported_args,
                task.name,
                self_maps,
            )

        resolved = []
        for spec in parsed_specs:
            if spec.name not in pending:
                resolved.append(spec)
                continue
            resolved.append(
                replace(
                    spec,
                    default=render(spec.default),
                    min_val=render(spec.min_val),
                    max_val=render(spec.max_val),
                    choices=(
                        [render(choice) for choice in spec.choices]
                        if spec.choices is not None
                        else None
                    ),
                )
            )
        return resolved

    def _render_interpreter(
        self, interpreter: Interpreter | None, builtin_vars: dict[str, str]
    ) -> Interpreter | None:
        """
        Render the fields of the interpreter that will run a task.

        An interpreter's ``cmd`` and ``preamble`` are runner fields, so they
        may name ``var.*``, ``env.*`` and the host-global ``tt.*`` like any other. Left
        unrendered they reach the shell verbatim, and a preamble such as
        ``export MARKER={{ env.TT_PROBE }}`` does not even fail: the shell
        word-splits it, sets MARKER to ``{{``, and the task reports success
        having written the wrong value.

        Args:
        interpreter: The resolved interpreter, or None
        builtin_vars: Built-in variable values (the tt namespace)

        Returns:
        A copy with its fields rendered, or None
        """
        if interpreter is None:
            return None
        return replace(
            interpreter,
            cmd=self._render_runner_field(interpreter.cmd, builtin_vars),
            preamble=self._render_runner_field(interpreter.preamble, builtin_vars),
        )

    def _render_runner_field(self, text: str, builtin_vars: dict[str, str]) -> str:
        """
        Render a runner or interpreter field against the runner context.

        Only ``var.*``, ``env.*`` and ``tt.*`` are available (see
        ``build_runner_config``); per-task namespaces fail the render because
        runners are shared across tasks.

        Args:
        text: Field text containing {{ ... }} placeholders
        builtin_vars: Built-in variable values (the tt namespace)

        Returns:
        The rendered field text

        Raises:
        ValueError: If a placeholder cannot be resolved or the template is malformed
        """
        from tasktree.rendering import render
        from tasktree.task_config import build_runner_config

        context = build_runner_config(
            variables=self.recipe.evaluated_variables,
            builtins=builtin_vars,
            variable_templates=self.recipe.variable_templates,
        )
        return render(text, context)

    def _get_all_inputs(self, task: Task, args_dict: dict[str, Any] | None = None) -> list[str]:
        """
        Get all inputs for a task (explicit + implicit from dependencies).

        Args:
        task: Task to get inputs for
        args_dict: Argument values for this task execution, used to render
                   {{ arg.* }} templates in dependency output paths

        Returns:
        List of input glob patterns
        """
        # The task's own patterns come from one ordered render of the whole
        # set, since a pattern may name another of them; the indexed view is
        # every path in declaration order, named or not.
        all_inputs = list(self._rendered_self_maps(task, args_dict)["inputs_indexed"])

        # Implicit inputs are rendered by get_implicit_inputs against each
        # dependency's own invocation, not this task's: a dependency's output
        # path may name the arguments it was called with. Rendering them here
        # would use the wrong arguments.
        def render_inherited(
            pattern: str, dependency: Task, dependency_args: dict[str, Any]
        ) -> str:
            rendered = self.render_pattern(pattern, dependency, dependency_args)
            if os.path.isabs(rendered):
                return rendered
            path = self._path_between_working_dirs(
                task, args_dict, dependency, dependency_args
            )
            return posixpath.join(path, rendered)

        implicit_inputs = get_implicit_inputs(
            self.recipe, task, args_dict, render_pattern=render_inherited
        )
        all_inputs.extend(implicit_inputs)
        return _with_braces_expanded(all_inputs)

    def _path_between_working_dirs(
        self,
        task: Task,
        args_dict: dict[str, Any] | None,
        dependency: Task,
        dependency_args: dict[str, Any],
    ) -> str:
        """
        The path from a task's folder to its dependency's, empty if they are
        the same or if only a container knows where they are.
        """
        if self._container_folder_owner(task) != self._container_folder_owner(
            dependency
        ):
            return ""
        # Resolved because ".." from a link leads to the parent of its target
        folder = self._host_working_dir(task, args_dict).resolve()
        dependency_folder = self._host_working_dir(
            dependency, dependency_args
        ).resolve()
        try:
            path = Path(os.path.relpath(dependency_folder, folder)).as_posix()
        except ValueError:
            # On Windows, there is no such path from one drive to another
            return dependency_folder.as_posix()
        return "" if path == "." else path

    def _container_folder_owner(self, task: Task) -> str | None:
        """
        The runner whose own working_dir places a task's folder in a container,
        or None if the folder is the one in the project.
        """
        runner = self._docker_env_for_top_level_task(task)
        return runner.name if runner and runner.working_dir else None

    # TODO: Understand why task isn't used
    def _check_runner_changed(
        self,
        task: Task,
        cached_state: TaskState,
        env_name: str,
        process_runner: ProcessRunner,
    ) -> bool:
        """
        Check if environment definition has changed since last run.

        For shell environments: checks YAML definition hash
        For Docker environments: checks YAML hash, build-context file mtimes,
        and base-image local digests (NOT the built image ID, which is
        non-deterministic under BuildKit).

        Args:
        task: Task to check
        cached_state: Cached state from previous run
        env_name: Effective runner name (from _get_effective_runner_name)
        process_runner: ProcessRunner instance for subprocess execution

        Returns:
        True if environment definition changed, False otherwise
        """
        # If using platform default (no environment), no definition to track
        if not env_name or env_name == PLATFORM_DEFAULT_RUNNER_NAME:
            return False

        # Get environment definition
        env = self.recipe.get_runner(env_name)
        if env is None:
            # Runner was deleted - treat as changed
            return True

        # Compute current environment hash (YAML definition)
        from tasktree.hasher import hash_runner_definition

        current_env_hash = hash_runner_definition(env)
        self.logger.trace(f"Runner '{env_name}' hash: {current_env_hash}")

        # Get cached runner hash
        marker_key = f"_runner_hash_{env_name}"
        cached_env_hash = cached_state.input_state.get(marker_key)

        # If no cached hash (old state file), treat as changed to establish baseline
        if cached_env_hash is None:
            self.logger.trace(f"No cached runner hash found for '{env_name}'")
            return True

        self.logger.trace(f"Cached runner hash for '{env_name}': {cached_env_hash}")

        # Check if the runner's recipe-level definition changed.
        if current_env_hash != cached_env_hash:
            self.logger.trace(f"Runner '{env_name}' hash changed (cached: {cached_env_hash}, current: {current_env_hash})")
            return True

        # Docker image *content* changes (Dockerfile edits, new base image) are
        # detected separately, after the input/output probe builds the image -- see
        # _image_fingerprint_changed. Tasktree no longer tracks Docker build inputs
        # host-side; Docker's own layer cache decides whether the image rebuilds.
        return False

    def _check_inputs_changed(
        self,
        task: Task,
        cached_state: TaskState,
        all_inputs: list[str],
        process_runner: ProcessRunner | None = None,
        args_dict: dict[str, Any] | None = None,
    ) -> list[str]:
        """
        Check if any input files have changed since last run.

        Args:
        task: Task to check
        cached_state: Cached state from previous run
        all_inputs: All input glob patterns
        process_runner: Used to build/run the container for in-container probing
        args_dict: Argument values, which working_dir may refer to

        Returns:
        List of changed file paths
        """
        changed_files = []

        # Keys starting with '_' are special entries (runner hashes, image
        # fingerprints, etc.) and are not file paths — skip them.
        cached_files = [p for p in cached_state.input_state if not p.startswith("_")]

        probe = self._freshness_probe(task, process_runner, args_dict)
        stat = probe.stat_patterns(all_inputs)

        current: dict[str, float] = {}
        for pattern in all_inputs:
            current.update(stat.get(pattern, {}))
        self.logger.trace(f"Checking {len(current)} input file(s) for task '{task.name}'")

        for file_path, current_mtime in current.items():
            cached_mtime = cached_state.input_state.get(file_path)
            if cached_mtime is None:
                self.logger.trace(f"Input file '{file_path}' has no cached mtime, treating as changed (current mtime: {current_mtime})")
                changed_files.append(file_path)
            elif current_mtime > cached_mtime:
                self.logger.trace(f"Input file '{file_path}' has changed (cached mtime: {cached_mtime}, current mtime: {current_mtime})")
                changed_files.append(file_path)
            else:
                self.logger.trace(f"Input file '{file_path}' is unchanged (mtime: {current_mtime})")

        # Also detect files that were previously tracked as inputs but are now
        # deleted (no longer matched and no longer present on disk).
        for cached_path in _deleted_files(probe, cached_files, current):
            self.logger.trace(f"Previously-tracked input file '{cached_path}' has been deleted")
            changed_files.append(cached_path)

        return changed_files

    def _expand_output_paths(
        self, task: Task, args_dict: dict[str, Any] | None = None
    ) -> list[str]:
        """
        Extract all output paths from task outputs (both named and anonymous).

        Patterns are rendered here for the same reason input patterns are
        (see render_pattern): an unrendered output pattern matches nothing,
        which reads as "declared outputs are missing" and re-runs the task
        on every invocation.

        Args:
        task: Task with outputs to extract
        args_dict: Argument values for this invocation

        Returns:
        List of rendered output path patterns (glob patterns as strings)
        """
        return _with_braces_expanded(
            self._rendered_self_maps(task, args_dict)["outputs_indexed"]
        )

    def _check_outputs_missing(
        self,
        task: Task,
        cached_state: "TaskState | None" = None,
        process_runner: ProcessRunner | None = None,
        args_dict: dict[str, Any] | None = None,
    ) -> list[str]:
        """
        Check if any declared outputs are missing.

        Also checks whether any individual file that was part of a glob-matched
        output set on the previous run has since been deleted, even if other
        files in the set still exist.

        Args:
        task: Task to check
        cached_state: Previously saved state (used to detect deleted glob members)
        process_runner: Used to build/run the container for in-container probing
        args_dict: Argument values for this invocation, used to render
                   {{ arg.* }} templates in output patterns

        Returns:
        List of output patterns or file paths that are missing
        """
        if not task.outputs:
            return []

        missing_patterns = []

        # Expand outputs to paths (handles both named and anonymous)
        output_paths = self._expand_output_paths(task, args_dict)
        cached_files = (
            list(cached_state.output_state)
            if cached_state and cached_state.output_state
            else []
        )
        self.logger.trace(f"Checking {len(output_paths)} output pattern(s) for task '{task.name}'")

        probe = self._freshness_probe(task, process_runner, args_dict)
        stat = probe.stat_patterns(output_paths)
        current = {path for matches in stat.values() for path in matches}

        for pattern in output_paths:
            matches = stat.get(pattern, {})
            if not matches:
                self.logger.trace(f"Output pattern '{pattern}' has no matches (missing)")
                missing_patterns.append(pattern)
            else:
                self.logger.trace(f"Output pattern '{pattern}' has {len(matches)} match(es): {list(matches)}")

        # Also detect individual files that were previously output but are now
        # deleted. This catches the case where a glob like "build/bin/*" previously
        # matched [exe1, exe2] but now only matches [exe2] — exe1 is missing even
        # though the pattern still has matches.
        for file_path in _deleted_files(probe, cached_files, current):
            self.logger.trace(f"Previously-tracked output file '{file_path}' is now missing")
            missing_patterns.append(file_path)

        return missing_patterns

    def _folder_to_run_docker_from(self, env: Runner, working_dir: Path) -> Path:
        """
        The task's folder, or the project root if the folder is one that the
        runner's working_dir places in the container and the host does not have.
        """
        if env.working_dir and not working_dir.is_dir():
            return self.recipe.project_root
        return working_dir

    def _container_working_dir(
        self, task_working_dir: str, env: Runner, host_working_dir: Path
    ) -> str | None:
        """
        Resolve the working directory inside the container.

        A runner-level working_dir is an explicit override (combined with any task
        working_dir). Otherwise we default to the host working directory translated
        to its container path: the identity mapping in the common same-path mount
        case, or the user's chosen container path when they have remapped the
        project root (e.g. ".:/workspace" -> "/workspace").
        """
        task_wd = "" if task_working_dir == "." else task_working_dir
        if env.working_dir:
            return docker_module.resolve_container_working_dir(env.working_dir, task_wd)
        return str(self._resolve_container_path(host_working_dir, env.volumes or []))

    def _freshness_probe(
        self,
        task: Task,
        process_runner: ProcessRunner | None,
        args_dict: dict[str, Any] | None = None,
    ) -> FreshnessProbe:
        """
        Build the freshness probe used to resolve a task's input/output patterns.

        For a task that will launch its own container (a Docker runner, and we are
        not already executing inside a container), returns a RunnerProbe so the
        patterns are resolved in the container's filesystem view. Otherwise -- a
        shell runner, or a nested call already running inside the container where
        the local filesystem *is* the container -- returns a HostProbe rooted at
        the task's working directory.
        """
        host_working_dir = self._host_working_dir(task, args_dict)
        env = self._docker_env_for_top_level_task(task)
        if env is not None:
            container_dir = self._container_working_dir(
                self._rendered_working_dir(task, args_dict), env, host_working_dir
            )

            def run(argv: list[str]) -> str:
                try:
                    return self.docker_manager.capture_in_container(
                        env, argv, process_runner
                    )
                except docker_module.ContainerCommandNotFound as e:
                    raise CannotLookUpFiles(argv[0]) from e

            return RunnerProbe(container_dir or str(host_working_dir), run)

        return HostProbe(host_working_dir)

    def _docker_env_for_top_level_task(self, task: Task) -> Runner | None:
        """
        Return the Docker runner for a task that will launch its own container,
        or None.

        This is the case where freshness must be assessed (and the image
        fingerprinted) inside a fresh container: the task uses a Docker runner and
        we are not already running inside a container (a nested call in a matching
        container runs as a shell against the local filesystem instead).

        The returned runner has built-in variables substituted in its fields (e.g.
        ``{{ tt.project_root }}`` in volumes/working_dir), exactly as the execution
        path does, so the probe resolves the same mounts and paths the task uses.
        """
        already_in_container = bool(
            os.environ.get("TT_CONTAINERIZED_RUNNER", "").strip()
        )
        if already_in_container:
            return None
        env = self.resolve_environment(task).runner
        if env and isinstance(env, ContainerisedRunner):
            # Without tt.working_dir, which a runner cannot refer to
            builtin_vars = self._collect_early_builtin_variables(
                task, datetime.now(timezone.utc)
            )
            return self._substitute_builtin_in_runner(env, builtin_vars)
        return None

    def _image_fingerprint_changed(
        self,
        task: Task,
        cached_state: TaskState,
        process_runner: ProcessRunner,
    ) -> bool:
        """
        Return True if a top-level containerised task's built image content differs
        from the fingerprint stored at the last run (i.e. the environment changed).

        This is the final staleness gate: by the time it runs, inputs/outputs are
        otherwise fresh and the input/output probe has already (cache-aware) built
        the image, so re-inspecting it here is cheap.
        """
        env = self._docker_env_for_top_level_task(task)
        if env is None:
            return False

        env_name = self._get_effective_runner_name(task)
        cached_fp = cached_state.input_state.get(f"_runner_image_fp_{env_name}")
        if cached_fp is None:
            # No stored fingerprint (e.g. pre-existing state) — re-run to baseline.
            self.logger.trace(f"No cached image fingerprint for '{env_name}'")
            return True

        image = self.docker_manager.image_to_run(env, process_runner)
        try:
            current_fp = self.docker_manager.image_id(image, env.platform)
        except docker_module.DockerError:
            # A named image can have been removed since the last run, and
            # running the task is what brings it back
            return True
        if current_fp != cached_fp:
            self.logger.trace(f"Image changed for '{env_name}'")
            return True
        return False

    def _update_state(
        self,
        task: Task,
        args_dict: dict[str, Any],
        process_runner: ProcessRunner | None = None,
    ) -> None:
        """
        Update state after task execution.
        """
        cache_key = self._cache_key(task, args_dict)
        input_state = self._input_files_to_modified_times(task, args_dict, process_runner)

        env_name = self._get_effective_runner_name(task)
        if env_name:
            env = self.recipe.get_runner(env_name)
            if env:
                input_state[f"_runner_hash_{env_name}"] = hash_runner_definition(env)

        # For a top-level containerised task, record the built image's content
        # fingerprint so that a later environment change (Dockerfile edit, new
        # base image, etc.) forces a re-run even when inputs/outputs are unchanged.
        fingerprint = self._current_image_fingerprint(task, process_runner)
        if fingerprint is not None:
            input_state[f"_runner_image_fp_{env_name}"] = fingerprint

        output_state = self._output_files_to_modified_times(
            task, args_dict, process_runner
        )
        new_state = TaskState(
            last_run=time.time(),
            input_state=input_state,
            output_state=output_state,
            task_name=task.name,
        )
        self.state.set(cache_key, new_state)
        self.state.save()

    def _current_image_fingerprint(
        self, task: Task, process_runner: ProcessRunner | None
    ) -> str | None:
        """
        Build (cache-aware) and fingerprint the image for a top-level containerised
        task, or return None if the task does not launch its own container.
        """
        env = self._docker_env_for_top_level_task(task)
        if env is None:
            return None
        image = self.docker_manager.image_to_run(env, process_runner)
        return self.docker_manager.image_id(image, env.platform)

    def _cache_key(self, task: Task, args_dict: dict[str, Any]) -> str:
        """
        """
        task_hash = self.task_hash(task)
        args_hash = hash_args(args_dict) if args_dict else None
        return make_cache_key(task_hash, args_hash)

    def task_hash(self, task: Task, resolved: "ResolvedEnvironment | None" = None) -> str:
        """
        Hash a task's definition, including the values behind its var.*/env.*
        references.

        Every caller must go through here. The freshness check, the cache key
        and state pruning have to agree on the hash inputs to the letter: if
        they don't, a task is looked up under one key, recorded under a
        second, and pruned against a third, so it re-runs forever.

        Args:
        task: The task to hash
        resolved: Its resolved runner/interpreter, if the caller already has
        it (it is resolved here otherwise)
        """
        resolved = resolved if resolved is not None else self.resolve_environment(task)
        return hash_task(
            task.cmd,
            task.outputs,
            task.working_dir,
            task.args,
            resolved.runner_name,
            task.deps,
            self._interpreter_identity(resolved.interpreter),
            referenced_values=self.recipe.referenced_values(
                task.name, resolved.runner_name, resolved.interpreter
            )
            | {
                f"dep.{dep_name}.outputs.{output_name}": path
                for dep_name, outputs in task.dependency_outputs.items()
                for output_name, path in outputs.items()
            },
        )

    def _input_files_to_modified_times(
        self,
        task: Task,
        args_dict: dict[str, Any] | None = None,
        process_runner: ProcessRunner | None = None,
    ) -> dict[str, float]:
        """
        Record current mtimes of all files matched by the task's input patterns.
        """
        stat = self._freshness_probe(task, process_runner, args_dict).stat_patterns(
            self._get_all_inputs(task, args_dict)
        )
        input_state: dict[str, float] = {}
        for matches in stat.values():
            input_state.update(matches)
        return input_state

    def _output_files_to_modified_times(
        self,
        task: Task,
        args_dict: dict[str, Any] | None = None,
        process_runner: ProcessRunner | None = None,
    ) -> dict[str, float]:
        """
        Expand output patterns to actual files and record their mtimes.

        Used to detect when individual files within a glob-matched output set
        are later deleted, even if other files in the set still exist.
        """
        stat = self._freshness_probe(task, process_runner, args_dict).stat_patterns(
            self._expand_output_paths(task, args_dict)
        )
        output_state: dict[str, float] = {}
        for matches in stat.values():
            output_state.update(matches)
        return output_state

