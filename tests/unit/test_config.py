"""Tests for config module."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from tasktree.config import (
    ConfigError,
    find_project_config,
    get_machine_config_path,
    get_user_config_path,
    parse_config_file,
)
from tasktree.parser import DockerRunner, HostRunner, Runner


class TestGetUserConfigPath(unittest.TestCase):
    """
    Tests for get_user_config_path function.
    """

    @patch("platformdirs.user_config_dir")
    def test_returns_path_from_platformdirs(self, mock_user_config_dir):
        """
        Test that get_user_config_path uses platformdirs.user_config_dir.
        """
        mock_user_config_dir.return_value = "/home/user/.config/tasktree"
        result = get_user_config_path()
        mock_user_config_dir.assert_called_once_with("tasktree")
        self.assertEqual(result, Path("/home/user/.config/tasktree/config.yml"))

    @patch("platformdirs.user_config_dir")
    def test_returns_correct_path_on_linux(self, mock_user_config_dir):
        """
        Test that get_user_config_path returns correct path on Linux.
        """
        mock_user_config_dir.return_value = "/home/testuser/.config/tasktree"
        result = get_user_config_path()
        self.assertEqual(result, Path("/home/testuser/.config/tasktree/config.yml"))

    @patch("platformdirs.user_config_dir")
    def test_returns_correct_path_on_macos(self, mock_user_config_dir):
        """
        Test that get_user_config_path returns correct path on macOS.
        """
        mock_user_config_dir.return_value = (
            "/Users/testuser/Library/Application Support/tasktree"
        )
        result = get_user_config_path()
        self.assertEqual(
            result,
            Path("/Users/testuser/Library/Application Support/tasktree/config.yml"),
        )

    @patch("platformdirs.user_config_dir")
    def test_returns_correct_path_on_windows(self, mock_user_config_dir):
        """
        Test that get_user_config_path returns correct path on Windows.
        """
        # Use forward slashes for mock return value to avoid path separator issues
        mock_user_config_dir.return_value = "C:/Users/testuser/AppData/Local/tasktree"
        result = get_user_config_path()
        expected = Path("C:/Users/testuser/AppData/Local/tasktree/config.yml")
        self.assertEqual(result, expected)


class TestGetMachineConfigPath(unittest.TestCase):
    """
    Tests for get_machine_config_path function.
    """

    @patch("platformdirs.site_config_dir")
    def test_returns_path_from_platformdirs(self, mock_site_config_dir):
        """
        Test that get_machine_config_path uses platformdirs.site_config_dir.
        """
        mock_site_config_dir.return_value = "/etc/tasktree"
        result = get_machine_config_path()
        mock_site_config_dir.assert_called_once_with("tasktree")
        self.assertEqual(result, Path("/etc/tasktree/config.yml"))

    @patch("platformdirs.site_config_dir")
    def test_returns_correct_path_on_linux(self, mock_site_config_dir):
        """
        Test that get_machine_config_path returns correct path on Linux.
        """
        mock_site_config_dir.return_value = "/etc/xdg/tasktree"
        result = get_machine_config_path()
        self.assertEqual(result, Path("/etc/xdg/tasktree/config.yml"))

    @patch("platformdirs.site_config_dir")
    def test_returns_correct_path_on_macos(self, mock_site_config_dir):
        """
        Test that get_machine_config_path returns correct path on macOS.
        """
        mock_site_config_dir.return_value = "/Library/Application Support/tasktree"
        result = get_machine_config_path()
        self.assertEqual(
            result, Path("/Library/Application Support/tasktree/config.yml")
        )

    @patch("platformdirs.site_config_dir")
    def test_returns_correct_path_on_windows(self, mock_site_config_dir):
        """
        Test that get_machine_config_path returns correct path on Windows.
        """
        # Use forward slashes for mock return value to avoid path separator issues
        mock_site_config_dir.return_value = "C:/ProgramData/tasktree"
        result = get_machine_config_path()
        expected = Path("C:/ProgramData/tasktree/config.yml")
        self.assertEqual(result, expected)


class TestParseConfigFile(unittest.TestCase):
    """
    Tests for parse_config_file function.
    """

    def test_missing_file_returns_none(self):
        """
        Test that parse_config_file returns None for missing files.
        """
        with TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "nonexistent.yml"
            result = parse_config_file(config_path)
            self.assertIsNone(result)

    def test_empty_file_returns_none(self):
        """
        Test that parse_config_file returns None for empty files.
        """
        with TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.yml"
            config_path.write_text("")
            result = parse_config_file(config_path)
            self.assertIsNone(result)

    def test_whitespace_only_file_returns_none(self):
        """
        Test that parse_config_file returns None for whitespace-only files.
        """
        with TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.yml"
            config_path.write_text("   \n  \t  \n")
            result = parse_config_file(config_path)
            self.assertIsNone(result)

    def test_file_without_runners_key_returns_none(self):
        """
        Test that parse_config_file returns None for files without 'runners' key.
        """
        with TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.yml"
            config_path.write_text("variables:\n  foo: bar\n")
            result = parse_config_file(config_path)
            self.assertIsNone(result)

    def test_valid_shell_runner(self):
        """
        Test that parse_config_file correctly parses a valid shell runner (bare string).
        """
        with TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.yml"
            config_path.write_text(
                """runners:
  default:
    interpreter:
      cmd: bash
      preamble: set -euo pipefail
"""
            )
            result = parse_config_file(config_path)
            self.assertIsNotNone(result)
            self.assertIsInstance(result, HostRunner)
            self.assertEqual(result.name, "default")
            self.assertIsNotNone(result.interpreter)
            self.assertEqual(result.interpreter.cmd, "bash")
            self.assertEqual(result.interpreter.preamble, "set -euo pipefail")

    def test_bare_string_interpreter_is_shorthand(self):
        """
        Test that a bare string interpreter is shorthand for {cmd: <string>}.
        """
        with TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.yml"
            config_path.write_text(
                """runners:
  default:
    interpreter: bash
"""
            )
            result = parse_config_file(config_path)
            self.assertIsNotNone(result)
            self.assertIsNotNone(result.interpreter)
            self.assertEqual(result.interpreter.cmd, "bash")

    def test_valid_dockerfile_runner(self):
        """
        Test that parse_config_file correctly parses a valid dockerfile runner.
        """
        with TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.yml"
            config_path.write_text(
                """runners:
  default:
    type: containerised
    engine: docker
    dockerfile: docker/Dockerfile
    context: docker
"""
            )
            result = parse_config_file(config_path)
            self.assertIsNotNone(result)
            self.assertIsInstance(result, Runner)
            self.assertEqual(result.name, "default")
            self.assertEqual(result.dockerfile, "docker/Dockerfile")
            self.assertEqual(result.context, "docker")
            self.assertIsNone(result.interpreter)

    def test_runner_with_all_fields(self):
        """
        Test that parse_config_file correctly parses a runner with all fields.
        """
        with TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.yml"
            config_path.write_text(
                """runners:
  default:
    interpreter:
      cmd: /bin/zsh
      preamble: export FOO=bar
    args:
      build: ["--no-cache"]
      run: ["--network=host"]
    working_dir: /workspace
    type: containerised
    engine: docker
    dockerfile: Dockerfile
    context: .
    volumes:
      - /host:/container:ro
    ports:
      - "8080:80"
    env_vars:
      VAR1: value1
    run_as_root: true
"""
            )
            result = parse_config_file(config_path)
            self.assertIsInstance(result, DockerRunner)
            self.assertIsNotNone(result.interpreter)
            self.assertEqual(result.interpreter.cmd, "/bin/zsh")
            self.assertEqual(result.interpreter.preamble, "export FOO=bar")
            self.assertEqual(result.args.build, ["--no-cache"])
            self.assertEqual(result.args.run, ["--network=host"])
            self.assertEqual(result.working_dir, "/workspace")
            self.assertEqual(result.dockerfile, "Dockerfile")
            self.assertEqual(result.context, ".")
            self.assertEqual(result.volumes, ["/host:/container:ro"])
            self.assertEqual(result.ports, ["8080:80"])
            self.assertEqual(result.env_vars, {"VAR1": "value1"})
            self.assertTrue(result.run_as_root)

    def test_malformed_yaml_raises_error(self):
        """
        Test that parse_config_file raises ConfigError for malformed YAML.
        """
        with TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.yml"
            config_path.write_text("runners:\n  default:\n    shell:\n      cmd: bash\n  invalid yaml [")
            with self.assertRaises(ConfigError) as ctx:
                parse_config_file(config_path)
            self.assertIn("Error parsing YAML", str(ctx.exception))
            self.assertIn(str(config_path), str(ctx.exception))

    def test_runners_not_dict_raises_error(self):
        """
        Test that parse_config_file raises ConfigError when 'runners' is not a dict.
        """
        with TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.yml"
            config_path.write_text("runners: [list, of, things]")
            with self.assertRaises(ConfigError) as ctx:
                parse_config_file(config_path)
            self.assertIn("'runners' must be a dictionary", str(ctx.exception))
            self.assertIn(str(config_path), str(ctx.exception))

    def test_missing_default_runner_raises_error(self):
        """
        Test that parse_config_file raises ConfigError when 'default' runner is missing.
        """
        with TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.yml"
            config_path.write_text(
                """runners:
  some-other-runner:
    interpreter:
      cmd: bash
"""
            )
            with self.assertRaises(ConfigError) as ctx:
                parse_config_file(config_path)
            self.assertIn("must contain exactly one runner named 'default'", str(ctx.exception))
            self.assertIn(str(config_path), str(ctx.exception))

    def test_multiple_runners_raises_error(self):
        """
        Test that parse_config_file raises ConfigError when multiple runners are defined.
        """
        with TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.yml"
            config_path.write_text(
                """runners:
  default:
    interpreter:
      cmd: bash
  extra-runner:
    interpreter:
      cmd: zsh
"""
            )
            with self.assertRaises(ConfigError) as ctx:
                parse_config_file(config_path)
            self.assertIn("may only contain a runner named 'default'", str(ctx.exception))
            self.assertIn("extra-runner", str(ctx.exception))
            self.assertIn(str(config_path), str(ctx.exception))

    def test_runner_config_not_dict_raises_error(self):
        """
        Test that parse_config_file raises ConfigError when runner config is not a dict.
        """
        with TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.yml"
            config_path.write_text("runners:\n  default: bash")
            with self.assertRaises(ConfigError) as ctx:
                parse_config_file(config_path)
            self.assertIn("Runner 'default' must be a dictionary", str(ctx.exception))
            self.assertIn(str(config_path), str(ctx.exception))

    def test_runner_without_interpreter_or_dockerfile_is_allowed(self):
        """
        A config runner with neither interpreter nor dockerfile is valid; it
        falls back to the session default interpreter at execution time.
        """
        with TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.yml"
            config_path.write_text(
                """runners:
  default:
    working_dir: /workspace
"""
            )
            result = parse_config_file(config_path)
            self.assertIsNotNone(result)
            self.assertIsNone(result.interpreter)
            self.assertEqual(result.working_dir, "/workspace")

    def test_shell_runner_with_minimal_config(self):
        """
        Test that parse_config_file handles a shell runner with only required fields.
        """
        with TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.yml"
            config_path.write_text(
                """runners:
  default:
    interpreter:
      cmd: bash
"""
            )
            result = parse_config_file(config_path)
            self.assertIsInstance(result, HostRunner)
            self.assertIsNotNone(result.interpreter)
            self.assertEqual(result.interpreter.cmd, "bash")
            self.assertEqual(result.interpreter.preamble, "")

    def test_dockerfile_runner_with_minimal_config(self):
        """
        Test that parse_config_file handles a dockerfile runner with only required fields.
        """
        with TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.yml"
            config_path.write_text(
                """runners:
  default:
    type: containerised
    engine: docker
    dockerfile: Dockerfile
    context: .
"""
            )
            result = parse_config_file(config_path)
            self.assertIsNotNone(result)
            self.assertEqual(result.dockerfile, "Dockerfile")
            self.assertEqual(result.context, ".")
            self.assertEqual(result.volumes, [])
            self.assertEqual(result.ports, [])

    def test_relative_paths_stored_as_is(self):
        """
        Test that relative paths in config files are stored as-is without validation.
        Path validation is deferred to execution time as per spec.
        """
        with TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.yml"
            config_path.write_text(
                """runners:
  default:
    type: containerised
    engine: docker
    dockerfile: ../nonexistent/Dockerfile
    context: ./build
    working_dir: relative/path
"""
            )
            result = parse_config_file(config_path)
            self.assertIsNotNone(result)
            # Verify relative paths are stored without validation
            self.assertEqual(result.dockerfile, "../nonexistent/Dockerfile")
            self.assertEqual(result.context, "./build")
            self.assertEqual(result.working_dir, "relative/path")

    def test_relative_paths_accepted_with_project_root(self):
        """
        Test that relative paths are accepted even when project_root is provided.
        Path validation happens at execution time, not parse time.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            config_path = project_root / "config.yml"
            config_path.write_text(
                """runners:
  default:
    type: containerised
    engine: docker
    dockerfile: docker/Dockerfile
    context: build
"""
            )
            # Parse config - should succeed even though paths don't exist
            # (validation happens at execution time)
            result = parse_config_file(config_path)
            self.assertIsNotNone(result)
            self.assertEqual(result.dockerfile, "docker/Dockerfile")
            self.assertEqual(result.context, "build")

    def test_relative_paths_stored_as_is(self):
        """
        Test that relative paths in config files are stored as-is.
        Path resolution happens at execution time, not parse time.
        """
        with TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.yml"
            config_path.write_text(
                """runners:
  default:
    type: containerised
    engine: docker
    dockerfile: docker/Dockerfile
    context: .
"""
            )
            result = parse_config_file(config_path)
            self.assertIsNotNone(result)
            # Paths should be stored as-is (resolution happens at execution time)
            self.assertEqual(result.dockerfile, "docker/Dockerfile")
            self.assertEqual(result.context, ".")


class TestConfigFieldValidation(unittest.TestCase):
    """
    Tests for field type validation in config files.
    """

    def test_any_interpreter_cmd_is_accepted(self):
        """
        Any interpreter cmd is accepted verbatim — there is no known-name lookup.
        """
        with TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.yml"
            config_path.write_text(
                """runners:
  default:
    interpreter:
      cmd: myshell
"""
            )
            result = parse_config_file(config_path)
            self.assertEqual(result.interpreter.cmd, "myshell")

    def test_unknown_runner_field_is_rejected(self):
        """A config runner is held to the same definition as a recipe runner."""
        with TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.yml"
            config_path.write_text(
                "runners:\n  default:\n    interpreter: bash\n    wibble: 1\n"
            )
            with self.assertRaisesRegex(ConfigError, "runners.default.*wibble"):
                parse_config_file(config_path)

    def test_args_must_be_dict(self):
        """
        Test that parse_config_file raises ConfigError when 'args' is not a dict.
        """
        with TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.yml"
            config_path.write_text(
                """runners:
  default:
    type: containerised
    engine: docker
    interpreter:
      cmd: bash
    dockerfile: Dockerfile
    args: ["--rm"]
"""
            )
            with self.assertRaises(ConfigError) as ctx:
                parse_config_file(config_path)
            self.assertIn('runners.default.args', str(ctx.exception))

    def test_working_dir_must_be_string(self):
        """
        Test that parse_config_file raises ConfigError when 'working_dir' is not a string.
        """
        with TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.yml"
            config_path.write_text(
                """runners:
  default:
    interpreter:
      cmd: bash
    working_dir: 123
"""
            )
            with self.assertRaises(ConfigError) as ctx:
                parse_config_file(config_path)
            self.assertIn('runners.default.working_dir', str(ctx.exception))

    def test_dockerfile_must_be_string(self):
        """
        Test that parse_config_file raises ConfigError when 'dockerfile' is not a string.
        """
        with TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.yml"
            config_path.write_text(
                """runners:
  default:
    type: containerised
    engine: docker
    dockerfile: 123
    context: .
"""
            )
            with self.assertRaises(ConfigError) as ctx:
                parse_config_file(config_path)
            self.assertIn('runners.default.dockerfile', str(ctx.exception))

    def test_the_default_context_is_the_project_root(self):
        """
        Unlike in a recipe, where it is the Dockerfile's folder: see issue #306.
        """
        with TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / ".tasktree-config.yml"
            config_path.write_text(
                "runners:\n"
                "  default:\n"
                "    type: containerised\n"
                "    engine: docker\n"
                "    dockerfile: docker/Dockerfile\n"
            )
            self.assertEqual(parse_config_file(config_path).context, ".")

    def test_context_must_be_string(self):
        """
        Test that parse_config_file raises ConfigError when 'context' is not a string.
        """
        with TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.yml"
            config_path.write_text(
                """runners:
  default:
    type: containerised
    engine: docker
    dockerfile: Dockerfile
    context: [path, to, context]
"""
            )
            with self.assertRaises(ConfigError) as ctx:
                parse_config_file(config_path)
            self.assertIn('runners.default.context', str(ctx.exception))

    def test_volumes_must_be_list(self):
        """
        Test that parse_config_file raises ConfigError when 'volumes' is not a list.
        """
        with TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.yml"
            config_path.write_text(
                """runners:
  default:
    type: containerised
    engine: docker
    dockerfile: Dockerfile
    context: .
    volumes: "/host:/container"
"""
            )
            with self.assertRaises(ConfigError) as ctx:
                parse_config_file(config_path)
            self.assertIn('runners.default.volumes', str(ctx.exception))

    def test_ports_must_be_list(self):
        """
        Test that parse_config_file raises ConfigError when 'ports' is not a list.
        """
        with TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.yml"
            config_path.write_text(
                """runners:
  default:
    type: containerised
    engine: docker
    dockerfile: Dockerfile
    context: .
    ports: "8080:80"
"""
            )
            with self.assertRaises(ConfigError) as ctx:
                parse_config_file(config_path)
            self.assertIn('runners.default.ports', str(ctx.exception))

    def test_env_vars_must_be_dict(self):
        """
        Test that parse_config_file raises ConfigError when 'env_vars' is not a dict.
        """
        with TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.yml"
            config_path.write_text(
                """runners:
  default:
    type: containerised
    engine: docker
    dockerfile: Dockerfile
    context: .
    env_vars: ["VAR1=value1", "VAR2=value2"]
"""
            )
            with self.assertRaises(ConfigError) as ctx:
                parse_config_file(config_path)
            self.assertIn('runners.default.env_vars', str(ctx.exception))

    def test_run_as_root_must_be_bool(self):
        """
        Test that parse_config_file raises ConfigError when 'run_as_root' is not a boolean.
        """
        with TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.yml"
            config_path.write_text(
                """runners:
  default:
    type: containerised
    engine: docker
    dockerfile: Dockerfile
    context: .
    run_as_root: "yes"
"""
            )
            with self.assertRaises(ConfigError) as ctx:
                parse_config_file(config_path)
            self.assertIn('runners.default.run_as_root', str(ctx.exception))

class TestConfigRunnerTypeAndEngine(unittest.TestCase):
    """
    Tests for the 'type'/'engine' classification fields in config files.
    """

    def test_dockerfile_without_type_and_engine_rejected(self):
        with TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.yml"
            config_path.write_text(
                """runners:
  default:
    dockerfile: Dockerfile
    context: .
"""
            )
            with self.assertRaises(ConfigError) as ctx:
                parse_config_file(config_path)
            self.assertIn("type", str(ctx.exception))
            self.assertIn("engine", str(ctx.exception))

    def test_type_and_engine_without_dockerfile_rejected(self):
        with TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.yml"
            config_path.write_text(
                """runners:
  default:
    type: containerised
    engine: docker
"""
            )
            with self.assertRaises(ConfigError) as ctx:
                parse_config_file(config_path)
            self.assertIn("dockerfile", str(ctx.exception))

    def test_invalid_runner_type_rejected(self):
        with TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.yml"
            config_path.write_text(
                """runners:
  default:
    type: virtualised
    engine: docker
    dockerfile: Dockerfile
"""
            )
            with self.assertRaises(ConfigError) as ctx:
                parse_config_file(config_path)
            self.assertIn('runners.default.type', str(ctx.exception))

    def test_invalid_runner_engine_rejected(self):
        with TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.yml"
            config_path.write_text(
                """runners:
  default:
    type: containerised
    engine: podman
    dockerfile: Dockerfile
"""
            )
            with self.assertRaises(ConfigError) as ctx:
                parse_config_file(config_path)
            self.assertIn('runners.default.engine', str(ctx.exception))

class TestErrorMessageContext(unittest.TestCase):
    """
    Tests to verify all error messages include config file path for debugging.
    """

    def test_all_config_errors_include_file_path(self):
        """
        Test that all ConfigError exceptions include the config file path in the error message.

        This is a meta-test that verifies our error message requirements are met:
        - All errors must include the config file path
        - Error messages must be clear and actionable
        - Users should be able to quickly identify which file has the problem

        """
        test_cases = [
            # (yaml_content, expected_error_substring)
            ("runners: [not, a, dict]", "'runners' must be a dictionary"),
            (
                "runners:\n  other:\n    interpreter:\n      cmd: bash",
                "must contain exactly one runner named 'default'",
            ),
            (
                "runners:\n  default:\n    interpreter:\n      cmd: bash\n  extra:\n    interpreter:\n      cmd: zsh",
                "may only contain a runner named 'default'",
            ),
            ("runners:\n  default: not-a-dict", "Runner 'default' must be a dictionary"),
            ("runners:\n  default:\n    interpreter: 123", "runners.default.interpreter"),
            ("runners:\n  default:\n    type: containerised\n    engine: docker\n    dockerfile: Dockerfile\n    args: not-a-list", "runners.default.args"),
            (
                "runners:\n  default:\n    interpreter:\n      cmd: bash\n      preamble: [list]",
                "runners.default.interpreter",
            ),
            (
                "runners:\n  default:\n    type: containerised\n    engine: docker\n    dockerfile: Dockerfile\n    context: .\n    volumes: not-a-list",
                "runners.default.volumes",
            ),
            (
                "runners:\n  default:\n    type: containerised\n    engine: docker\n    dockerfile: Dockerfile\n    context: .\n    env_vars: [list]",
                "runners.default.env_vars",
            ),
            (
                "runners:\n  default:\n    type: containerised\n    engine: docker\n    dockerfile: Dockerfile\n    context: .\n    ports: not-a-list",
                "runners.default.ports",
            ),
        ]

        with TemporaryDirectory() as tmpdir:
            for i, (yaml_content, error_substring) in enumerate(test_cases):
                with self.subTest(case=i, error=error_substring):
                    config_path = Path(tmpdir) / f"config_{i}.yml"
                    config_path.write_text(yaml_content)

                    with self.assertRaises(ConfigError) as ctx:
                        parse_config_file(config_path)

                    error_msg = str(ctx.exception)
                    # Verify the error message includes the config file path
                    self.assertIn(
                        str(config_path),
                        error_msg,
                        f"Error message does not include config file path: {error_msg}",
                    )
                    # Verify the error message includes the specific error
                    self.assertIn(
                        error_substring,
                        error_msg,
                        f"Error message does not include expected text: {error_msg}",
                    )


class TestFindProjectConfig(unittest.TestCase):
    """
    Tests for find_project_config function.
    """

    def test_find_config_in_current_directory(self):
        """
        Test that find_project_config finds config in the current directory.
        """
        with TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir).resolve()
            config_path = tmppath / ".tasktree-config.yml"
            config_path.write_text("# test config")

            result = find_project_config(tmppath)
            self.assertIsNotNone(result)
            self.assertEqual(result, config_path)

    def test_find_config_in_parent_directory(self):
        """
        Test that find_project_config finds config in parent directory.
        """
        with TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir).resolve()
            config_path = tmppath / ".tasktree-config.yml"
            config_path.write_text("# test config")

            # Start from a subdirectory
            subdir = tmppath / "subdir"
            subdir.mkdir()

            result = find_project_config(subdir)
            self.assertIsNotNone(result)
            self.assertEqual(result, config_path)

    def test_find_config_in_grandparent_directory(self):
        """
        Test that find_project_config finds config in grandparent directory.
        """
        with TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir).resolve()
            config_path = tmppath / ".tasktree-config.yml"
            config_path.write_text("# test config")

            # Start from a nested subdirectory
            nested = tmppath / "level1" / "level2"
            nested.mkdir(parents=True)

            result = find_project_config(nested)
            self.assertIsNotNone(result)
            self.assertEqual(result, config_path)

    def test_find_config_returns_none_when_not_found(self):
        """
        Test that find_project_config returns None when no config is found.
        """
        with TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir).resolve()
            # Don't create any config file

            result = find_project_config(tmppath)
            self.assertIsNone(result)

    def test_find_config_stops_at_first_match(self):
        """
        Test that find_project_config returns the first config found (closest to start_dir).
        """
        with TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir).resolve()

            # Create config at root level
            root_config = tmppath / ".tasktree-config.yml"
            root_config.write_text("# root config")

            # Create config in subdirectory
            subdir = tmppath / "subdir"
            subdir.mkdir()
            subdir_config = subdir / ".tasktree-config.yml"
            subdir_config.write_text("# subdir config")

            # Start from subdirectory - should find the closer one
            result = find_project_config(subdir)
            self.assertIsNotNone(result)
            self.assertEqual(result, subdir_config)

    def test_find_config_with_nested_directories(self):
        """
        Test that find_project_config works with deeply nested directory structures.
        """
        with TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir).resolve()

            # Create a deep directory structure
            deep_path = tmppath / "a" / "b" / "c" / "d" / "e"
            deep_path.mkdir(parents=True)

            # Create config at intermediate level
            config_path = tmppath / "a" / "b" / ".tasktree-config.yml"
            config_path.write_text("# config at level b")

            # Start from deep directory
            result = find_project_config(deep_path)
            self.assertIsNotNone(result)
            self.assertEqual(result, config_path)

    def test_find_config_with_nonexistent_start_dir(self):
        """
        Test that find_project_config returns None for non-existent start directory.
        """
        with TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir).resolve()
            nonexistent = tmppath / "does-not-exist"

            result = find_project_config(nonexistent)
            self.assertIsNone(result)

    def test_find_config_with_file_as_start_dir(self):
        """
        Test that find_project_config handles a file path as start_dir.
        """
        with TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir).resolve()

            # Create a config file in the directory
            config_path = tmppath / ".tasktree-config.yml"
            config_path.write_text("# test config")

            # Create a regular file
            file_path = tmppath / "somefile.txt"
            file_path.write_text("some content")

            # Start from the file - should search from its parent and find the config
            result = find_project_config(file_path)
            self.assertIsNotNone(result)
            self.assertEqual(result, config_path)

    def test_find_config_with_symlinked_directory(self):
        """
        Test that find_project_config correctly handles symlinked directories.
        """
        import sys

        # Skip test on Windows where symlinks require special privileges
        if sys.platform == "win32":
            self.skipTest("Symlink test skipped on Windows")

        with TemporaryDirectory() as tmpdir:
            tmppath = Path(tmpdir).resolve()

            # Create a real directory with config
            real_dir = tmppath / "real"
            real_dir.mkdir()
            config_path = real_dir / ".tasktree-config.yml"
            config_path.write_text("# test config")

            # Create a subdirectory in the real directory
            subdir = real_dir / "subdir"
            subdir.mkdir()

            # Create a symlink to the subdirectory
            symlink = tmppath / "link-to-subdir"
            try:
                symlink.symlink_to(subdir)
            except OSError:
                # If symlink creation fails (permissions, etc.), skip the test
                self.skipTest("Unable to create symlink")

            # Start from the symlink - should resolve it and find config in parent
            result = find_project_config(symlink)
            self.assertIsNotNone(result)
            self.assertEqual(result, config_path)


if __name__ == "__main__":
    unittest.main()
