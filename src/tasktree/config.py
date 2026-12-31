"""
Configuration file parsing for default runner definitions.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import platformdirs
import yaml

from tasktree.logging import Logger
from tasktree.parser import (
    Runner,
    parse_interpreter_spec,
    runner_from_config,
)
from tasktree.recipe_schema import config_runner_validator, schema_error_message

__all__ = [
    "get_user_config_path",
    "get_machine_config_path",
    "find_project_config",
    "find_default_runner",
    "parse_config_file",
    "ConfigError",
]


def get_machine_config_path() -> Path:
    """
    Get the path to the machine-level (system-wide) configuration file.

    Uses platformdirs to determine the appropriate site config directory
    for the current platform, then appends 'tasktree/config.yml'.

    Returns:
        Path to the machine config file (may not exist)

    Example:
        >>> machine_config = get_machine_config_path()
        >>> if machine_config.exists():
        ...     runner = parse_config_file(machine_config)

    """
    config_dir = Path(platformdirs.site_config_dir("tasktree"))
    return config_dir / "config.yml"


def get_user_config_path() -> Path:
    """
    Get the path to the user-level configuration file.

    Uses platformdirs to determine the appropriate user config directory
    for the current platform, then appends 'tasktree/config.yml'.

    Returns:
        Path to the user config file (may not exist)

    Example:
        >>> user_config = get_user_config_path()
        >>> if user_config.exists():
        ...     runner = parse_config_file(user_config)

    """
    config_dir: Path = Path(platformdirs.user_config_dir("tasktree"))
    return config_dir / "config.yml"


def find_project_config(start_dir: Path) -> Optional[Path]:
    """
    Walk up the directory tree from start_dir to find .tasktree-config.yml.

    Args:
        start_dir: Directory to start searching from

    Returns:
        Path to .tasktree-config.yml if found, None otherwise

    Example:
        >>> config_path = find_project_config(Path.cwd())
        >>> if config_path:
        ...     runner = parse_config_file(config_path)

    """
    try:
        current = start_dir.resolve()
    except (OSError, RuntimeError) as e:
        # resolve() can raise OSError on invalid paths or RuntimeError on symlink loops
        # Return None to indicate config not found
        return None

    # Walk up the directory tree with a safety limit
    # Maximum depth of 100 prevents infinite loops in edge cases
    max_depth = 100
    for _ in range(max_depth):
        try:
            config_path = current / ".tasktree-config.yml"
            if config_path.exists():
                return config_path
        except (OSError, PermissionError):
            # If we can't check existence (permission denied or other OS error),
            # skip this directory and continue up the tree
            pass

        # Check if we've reached a filesystem boundary
        try:
            parent = current.parent
        except (OSError, RuntimeError):
            # If we can't get the parent, stop here
            break

        if parent == current:
            # We've reached the root
            break

        current = parent

    return None


def find_default_runner(logger: Logger, start_dir: Path) -> Optional[Runner]:
    """
    Find the default runner that a config file gives, or None if none does.

    A project's config comes first, then the user's, then the machine's. One
    that cannot be used gets a warning, and the next one counts instead.

    Args:
        logger: Told which file is used, and what is wrong with any that is not
        start_dir: Directory to start searching for a project config from
    """
    project_config = find_project_config(start_dir)
    # All are read, so that a mistake in one is reported even if another wins
    machine = _try_load(
        logger, get_machine_config_path(), "machine", treat_permission_as_trace=True
    )
    user = _try_load(logger, get_user_config_path(), "user")
    project = _try_load(logger, project_config, "project") if project_config else None
    return project or user or machine


def _try_load(
    logger: Logger, path: Path, level: str, treat_permission_as_trace: bool = False
) -> Optional[Runner]:
    """
    Load a config file's runner, logging why if there is none.
    """
    try:
        if not path.exists():
            logger.trace(f"No {level} config found at '{path}'")
            return None
        runner = parse_config_file(path)
    except (ConfigError, OSError) as e:
        # Being kept out of the machine's config is normal on Unix
        if treat_permission_as_trace and isinstance(e, PermissionError):
            logger.trace(f"Cannot read {level} config (permission denied): {e}")
        else:
            logger.warn(f"Failed to load {level} config: {e}")
        return None
    if runner:
        logger.debug(f"Found a default runner in the {level} config at '{path}'")
    return runner


class ConfigError(Exception):
    """
    Raised when a configuration file is invalid.

    All ConfigError messages include the full path to the config file that caused
    the error, making it easy to identify and fix configuration issues.

    Error Message Format:
        "Error in config file '{path}': {specific_error_message}"

    Examples:
        - "Error in config file '/home/user/.config/tasktree/config.yml': 'runners' must be a dictionary"
        - "Error in config file '.tasktree-config.yml': Field 'dockerfile' must be a string"
        - "Error parsing YAML in config file '/etc/tasktree/config.yml': mapping values are not allowed here"

    This consistent format allows users to:
    - Quickly identify which config file has the issue
    - Understand what went wrong
    - Fix the problem efficiently

    """

    pass


def parse_config_file(path: Path) -> Optional[Runner]:
    """
    Parse a tasktree configuration file and return the default runner if defined.

    Config files must have a single runner named 'default' if the 'runners' key exists.
    Empty files or files without a 'runners' key are valid and return None.

    Args:
        path: Path to the configuration file

    Returns:
        Runner object for the default runner, or None if no default is defined
        or the file doesn't exist

    Raises:
        ConfigError: If the config file is invalid (malformed YAML, invalid structure,
                     multiple runners, etc.)

    Example:
        >>> runner = parse_config_file(Path(".tasktree-config.yml"))
        >>> if runner and runner.interpreter:
        ...     print(f"Using {runner.interpreter.cmd}")

    Config File Examples:

        Project-level config (.tasktree-config.yml):
            ```yaml
            runners:
              default:
                type: containerised
                engine: docker
                dockerfile: docker/Dockerfile
                context: .
                volumes:
                  - ./data:/workspace/data
            ```

        User-level config (~/.config/tasktree/config.yml):
            ```yaml
            runners:
              default:
                type: containerised
                engine: docker
                # Relative paths work if your projects use consistent structure
                dockerfile: docker/Dockerfile
                context: .
            ```

        Host runner config:
            ```yaml
            runners:
              default:
                interpreter:
                  cmd: bash
                  preamble: |
                    set -euo pipefail
                    export PATH=$PATH:$HOME/bin
            ```

    Note:
        Relative paths in runner definitions (e.g., dockerfile, context) are stored
        as-is in the Runner object. Path resolution happens at task execution time
        in docker.py, where relative paths are resolved relative to the project root.
        This allows configs to be portable across machines.

        Path Resolution:
        - Relative paths (e.g., "docker/Dockerfile") are stored as-is
        - Absolute paths are stored as-is
        - Resolution happens at task execution time in docker.py
        - If a relative path cannot be resolved (e.g., dockerfile doesn't exist),
          Docker will fail with an error indicating the file was not found

        For user-level and machine-level configs with relative paths, ensure that
        the relative paths are valid from the project root of projects where the
        config will be used.

    """
    # Return None if file doesn't exist (not an error)
    if not path.exists():
        return None

    try:
        with open(path, "r", encoding="utf-8") as f:
            content = f.read()
    except (IOError, OSError) as e:
        # Permission errors or other I/O issues
        raise ConfigError(f"Error reading config file '{path}': {e}") from e

    # Empty file is valid (returns None)
    if not content.strip():
        return None

    try:
        data = yaml.safe_load(content)
    except yaml.YAMLError as e:
        raise ConfigError(f"Error parsing YAML in config file '{path}': {e}") from e

    # None or empty YAML is valid (returns None)
    if data is None:
        return None

    # If no 'runners' key, return None (valid but no default)
    if "runners" not in data:
        return None

    runners_data = data["runners"]

    # Validate that runners is a dict
    if not isinstance(runners_data, dict):
        raise ConfigError(
            f"Error in config file '{path}': 'runners' must be a dictionary"
        )

    # Check if 'default' runner exists
    if "default" not in runners_data:
        # If runners key exists but no default, error
        raise ConfigError(
            f"Error in config file '{path}': 'runners' section must contain "
            f"exactly one runner named 'default'"
        )

    # Check for multiple runners (only 'default' is allowed)
    runner_names = [name for name in runners_data.keys() if name != "default"]
    if runner_names:
        raise ConfigError(
            f"Error in config file '{path}': Config files may only contain a "
            f"runner named 'default', but found: {', '.join(runner_names)}"
        )

    runner_config = runners_data["default"]

    # Validate that runner config is a dict
    if not isinstance(runner_config, dict):
        raise ConfigError(
            f"Error in config file '{path}': Runner 'default' must be a dictionary"
        )

    _check_runner_definition(runner_config, path)

    # Parse the optional interpreter (inline definition only in config files)
    interpreter_value = runner_config.get("interpreter")
    interpreter = None
    if interpreter_value is not None:
        try:
            interpreter = parse_interpreter_spec(interpreter_value, "Runner 'default'", {})
        except ValueError as e:
            raise ConfigError(f"Error in config file '{path}': {e}") from e

    # Note: Path validation (checking if dockerfile/context exist) is deferred to
    # execution time, as per the spec: "Validation occurs at task execution time"
    # This allows configs to reference files that may not exist on all machines

    # Build the runner; runner_from_config extracts and validates every field and
    # selects the concrete subclass.
    try:
        return runner_from_config("default", runner_config, interpreter=interpreter)
    except ValueError as e:
        raise ConfigError(f"Error in config file '{path}': {e}") from e


def _check_runner_definition(runner_config: dict, path: Path) -> None:
    """
    Check a config file's runner against the recipe schema.

    Raises:
        ConfigError: If the definition does not match it
    """
    from jsonschema.exceptions import best_match

    document = {"runners": {"default": runner_config}}
    error = best_match(config_runner_validator().iter_errors(document))
    if error is not None:
        raise ConfigError(f"Error in config file: {schema_error_message(error, path)}")
