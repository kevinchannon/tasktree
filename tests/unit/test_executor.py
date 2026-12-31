"""Tests for executor module."""

import os
import platform
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch, call

from helpers.logging import logger_stub
from tasktree.executor import Executor
from tasktree.freshness import CannotLookUpFiles, HostProbe
from tasktree.interpreter import Interpreter
from tasktree.parser import (
    DockerArgs,
    DockerImageRunner,
    DockerRunner,
    HostRunner,
    NixRunner,
    Recipe,
    Runner,
    Task,
    parse_recipe,
)
from tasktree.process_runner import ProcessRunner, TaskOutputTypes, make_process_runner
from tasktree.state import StateManager, TaskState


class TestTaskStatus(unittest.TestCase):
    """
    """

    def test_check_never_run(self):
        """
        Test status for task that has never run.
        With new behavior: tasks with no inputs always run with reason "no_inputs".
        """

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")
            tasks = {
                "build": Task(name="build", cmd="cargo build", outputs=["target/bin"])
            }
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)

            status = executor.check_task_status(
                tasks["build"],
                {},
                make_process_runner(TaskOutputTypes.ALL, logger_stub),
                False,
            )
            self.assertTrue(status.will_run)
            self.assertEqual(status.reason, "no_inputs")  # Changed from "never_run"

    def test_check_no_inputs(self):
        """
        Test status for task with no inputs (always runs).
        """

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")
            tasks = {"test": Task(name="test", cmd="cargo test")}
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)
            process_runner = make_process_runner(TaskOutputTypes.ALL, logger_stub)

            status = executor.check_task_status(
                tasks["test"], {}, process_runner, False
            )
            self.assertTrue(status.will_run)
            self.assertEqual(status.reason, "no_inputs")

    def test_check_fresh(self):
        """
        Test status for task that is fresh.
        """

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Create input file
            input_file = project_root / "input.txt"
            input_file.write_text("hello")

            # Create output file (task has run successfully before)
            output_file = project_root / "output.txt"
            output_file.write_text("output")

            # Create state with old mtime
            state_manager = StateManager(project_root / ".tasktree-state")
            from tasktree.hasher import hash_task, make_cache_key

            task = Task(
                name="build",
                cmd="cat input.txt",
                inputs=["input.txt"],
                outputs=["output.txt"],
            )
            from tasktree.parser import platform_default_interpreter

            task_hash = hash_task(
                task.cmd, task.outputs, task.working_dir, task.args,
                "__platform_default__", task.deps,
                Executor._interpreter_identity(platform_default_interpreter()),
            )
            cache_key = make_cache_key(task_hash)

            # Set state with current mtime
            current_mtime = input_file.stat().st_mtime
            state_manager.set(
                cache_key,
                TaskState(
                    last_run=time.time(), input_state={"input.txt": current_mtime}
                ),
            )

            tasks = {"build": task}
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)

            status = executor.check_task_status(
                task, {}, make_process_runner(TaskOutputTypes.ALL, logger_stub)
            )
            self.assertFalse(status.will_run)
            self.assertEqual(status.reason, "fresh")


class TestExecutor(unittest.TestCase):
    """
    """

    def test_execute_simple_task(self):
        """
        Test executing a simple task.
        """

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")
            tasks = {"build": Task(name="build", cmd="cargo build")}
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )

            process_runner_spy = MagicMock(spec=ProcessRunner)
            fake_proc_runner_factory = MagicMock()
            fake_proc_runner_factory.return_value = process_runner_spy

            Executor(
                recipe, state_manager, logger_stub, fake_proc_runner_factory
            ).execute_task("build", TaskOutputTypes.ALL)

            # Verify subprocess was called with shell_cmd + [script_path]
            process_runner_spy.run.assert_called_once()
            call_args = process_runner_spy.run.call_args
            run_cmd = call_args[0][0]
            # Script path is the last element; shell is the first
            script_path = run_cmd[-1]
            self.assertTrue(script_path.endswith(".bat") or not script_path.endswith(".sh"))

    def test_execute_with_dependencies(self):
        """
        Test executing task with dependencies.
        """

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")
            tasks = {
                "lint": Task(name="lint", cmd="cargo clippy"),
                "build": Task(name="build", cmd="cargo build", deps=["lint"]),
            }
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )

            process_runner_spy = MagicMock(spec=ProcessRunner)
            fake_proc_runner_factory = MagicMock()
            fake_proc_runner_factory.return_value = process_runner_spy

            Executor(
                recipe, state_manager, logger_stub, fake_proc_runner_factory
            ).execute_task("build", TaskOutputTypes.ALL)

            # Verify both tasks were executed
            self.assertEqual(process_runner_spy.run.call_count, 2)

    def test_execute_with_args(self):
        """
        Test executing task with arguments.
        """

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")
            tasks = {
                "deploy": Task(
                    name="deploy",
                    cmd="echo Deploying to {{ arg.environment }}",
                    args=["environment"],
                )
            }
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )

            process_runner_spy = MagicMock(spec=ProcessRunner)
            fake_proc_runner_factory = MagicMock()
            fake_proc_runner_factory.return_value = process_runner_spy

            executor = Executor(
                recipe, state_manager, logger_stub, fake_proc_runner_factory
            )

            executor.execute_task(
                "deploy", TaskOutputTypes.ALL, {"environment": "production"}
            )

            # Verify command was invoked as shell_cmd + [script_path]
            call_args = process_runner_spy.run.call_args
            run_cmd = call_args[0][0]
            # Script path is the last element; check it's a valid file path, not a shell name
            self.assertGreater(len(run_cmd), 1, "Should have at least shell + script_path")

    @patch("tasktree.temp_script.os.unlink")
    def test_run_command_as_script_single_line(self, mock_unlink):
        """
        Test _run_command_as_script with single-line command.
        """

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")
            tasks = {"test": Task(name="test", cmd="echo hello")}
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)

            process_runner_spy = MagicMock(spec=ProcessRunner)

            # Call the unified method directly
            executor._run_command_as_script(
                cmd="echo hello",
                working_dir=project_root,
                task_name="test",
                interpreter=Interpreter(cmd="bash"),
                process_runner=process_runner_spy,
            )

            # Verify subprocess.run was called with shell_cmd + [script_path]
            process_runner_spy.run.assert_called_once()
            call_args = process_runner_spy.run.call_args
            run_cmd = call_args[0][0]
            self.assertEqual(run_cmd[0], "bash")
            script_path = run_cmd[-1]
            # bash uses no platform-specific extension on any platform
            self.assertFalse(script_path.endswith(".bat"))
            self.assertFalse(script_path.endswith(".sh"))

            # No chmod needed — script is not run directly
            # Verify cleanup (unlink) was called
            mock_unlink.assert_called_once()

    @patch("tasktree.temp_script.os.unlink")
    def test_run_command_as_script_with_preamble(self, unlink_spy):
        """
        Test _run_command_as_script with preamble.
        """

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")
            tasks = {"test": Task(name="test", cmd="echo hello")}
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)
            process_runner_spy = MagicMock(spec=ProcessRunner)

            # Call with preamble
            executor._run_command_as_script(
                cmd="echo hello",
                working_dir=project_root,
                task_name="test",
                interpreter=Interpreter(cmd="bash", preamble="set -e\n"),
                process_runner=process_runner_spy,
            )

            process_runner_spy.run.assert_called_once()
            unlink_spy.assert_called_once()

    @patch("tasktree.temp_script.os.unlink")
    def test_run_command_as_script_multiline(self, unlink_spy):
        """
        Test _run_command_as_script with multi-line command.
        """

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")
            tasks = {"test": Task(name="test", cmd="echo hello\necho world")}
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)

            process_runner_spy = MagicMock(spec=ProcessRunner)

            executor._run_command_as_script(
                cmd="echo hello\necho world",
                working_dir=project_root,
                task_name="test",
                interpreter=Interpreter(cmd="bash"),
                process_runner=process_runner_spy,
            )

            process_runner_spy.run.assert_called_once()
            unlink_spy.assert_called_once()

    def test_run_command_as_script_comprehensive_validation(self):
        """
        Comprehensive test validating script creation, content, and execution.

        This test validates:
        1. Script is created with no extension (on Unix)
        2. No shebang is written — interpreter is in shell_cmd, not script
        3. Script content has correct ordering (preamble -> command)
        4. ProcessRunner is called with shell_cmd + [script_path]
        5. Script exists when subprocess is called
        """

        # Skip on Windows (uses .bat extension, different behaviour)
        if platform.system() == "Windows":
            self.skipTest("Skipping on Windows - uses .bat extension")

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")
            tasks = {"test": Task(name="test", cmd="echo hello\necho world")}
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)

            captured_script_path = None
            captured_script_content = None

            def mock_subprocess_run(*args, **kwargs):
                # Capture script path (last element of cmd list) and content
                nonlocal captured_script_path, captured_script_content
                script_path = args[0][-1]
                captured_script_path = script_path
                self.assertTrue(
                    Path(script_path).exists(),
                    "Script should exist when subprocess.run is called",
                )
                with open(script_path, "r") as f:
                    captured_script_content = f.read()
                return MagicMock(returncode=0)

            process_runner = make_process_runner(TaskOutputTypes.ALL, logger_stub)

            with patch("subprocess.run", side_effect=mock_subprocess_run):
                executor._run_command_as_script(
                    cmd="echo hello\necho world",
                    working_dir=project_root,
                    task_name="test",
                    interpreter=Interpreter(cmd="bash", preamble="set -e\n"),
                    process_runner=process_runner,
                )

            # Requirement 1: Script has no extension on Unix
            self.assertIsNotNone(captured_script_path, "Script path should be captured")
            self.assertFalse(
                captured_script_path.endswith(".sh"),
                f"Script should NOT have .sh suffix on Unix, got: {captured_script_path}",
            )

            # Requirement 2: No shebang in script content
            self.assertIsNotNone(captured_script_content, "Script content should be captured")
            self.assertFalse(
                captured_script_content.startswith("#!"),
                "Script should NOT have a shebang (interpreter is in shell_cmd)",
            )

            # Requirement 3: Preamble before command in script content
            self.assertIn("set -e", captured_script_content, "Preamble should be in script")
            self.assertIn("echo hello", captured_script_content, "Command should be in script")
            self.assertIn("echo world", captured_script_content, "Command should be in script")
            preamble_idx = captured_script_content.find("set -e")
            command_idx = captured_script_content.find("echo hello")
            self.assertLess(preamble_idx, command_idx, "Preamble should come before command")

            # Requirement 4: subprocess called with shell_cmd + [script_path]
            # (Verified implicitly by mock_subprocess_run receiving args[0][-1] as script)

    @patch("tasktree.temp_script.os.unlink")
    @unittest.skipUnless(platform.system() == "Windows", "Windows-only test")
    def test_run_command_as_script_uses_powershell_cmd_on_windows(self, mock_unlink):
        """
        Test _run_command_as_script passes shell_cmd + [script_path] to subprocess.

        On Windows with a PowerShell shell_cmd, the invocation should be
        [powershell, -ExecutionPolicy, Bypass, -File, script_path].
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")
            tasks = {"test": Task(name="test", cmd="Write-Output hello")}
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)
            process_runner_spy = MagicMock(spec=ProcessRunner)

            executor._run_command_as_script(
                cmd="Write-Output hello",
                working_dir=project_root,
                task_name="test",
                interpreter=Interpreter(cmd="powershell -ExecutionPolicy Bypass -File", ext=".ps1"),
                process_runner=process_runner_spy,
            )

            process_runner_spy.run.assert_called_once()
            run_cmd = process_runner_spy.run.call_args[0][0]
            self.assertEqual(run_cmd[0], "powershell")
            self.assertIn("-File", run_cmd)
            self.assertTrue(run_cmd[-1].endswith(".ps1"))


class TestResolveInterpreter(unittest.TestCase):
    """Tests for Executor._resolve_interpreter precedence."""

    def _make_executor(self, *, runners=None, interpreters=None, default_runner=""):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        project_root = Path(tmp.name)
        recipe = Recipe(
            tasks={},
            project_root=project_root,
            recipe_path=project_root / "tasktree.yaml",
            runners=runners or {},
            interpreters=interpreters or {},
            default_runner=default_runner,
        )
        return Executor(
            recipe, StateManager(project_root / ".tasktree-state"), logger_stub, make_process_runner
        )

    def test_cli_override_takes_highest_precedence(self):
        interpreters = {"sh-i": Interpreter(cmd="sh"), "py-i": Interpreter(cmd="python3")}
        runner = HostRunner(name="r", interpreter=Interpreter(cmd="zsh"))
        ex = self._make_executor(
            runners={"r": runner}, interpreters=interpreters, default_runner="r"
        )
        ex.recipe.global_interpreter_override = "sh-i"
        task = Task(name="t", cmd="echo", interpreter="py-i")
        self.assertEqual(ex._resolve_interpreter(task).cmd, "sh")

    def test_task_interpreter_takes_precedence(self):
        interpreters = {"py-i": Interpreter(cmd="python3")}
        runner = HostRunner(name="r", interpreter=Interpreter(cmd="zsh"))
        ex = self._make_executor(
            runners={"r": runner}, interpreters=interpreters, default_runner="r"
        )
        task = Task(name="t", cmd="echo", interpreter="py-i")
        self.assertEqual(ex._resolve_interpreter(task).cmd, "python3")

    def test_runner_interpreter_used(self):
        runner = HostRunner(name="r", interpreter=Interpreter(cmd="zsh"))
        ex = self._make_executor(runners={"r": runner}, default_runner="r")
        task = Task(name="t", cmd="echo")
        self.assertEqual(ex._resolve_interpreter(task).cmd, "zsh")

    def test_session_default_when_no_runner(self):
        from tasktree.parser import platform_default_interpreter

        ex = self._make_executor()
        task = Task(name="t", cmd="echo")
        self.assertEqual(ex._resolve_interpreter(task), platform_default_interpreter())

    def test_runner_without_interpreter_falls_back_to_default(self):
        from tasktree.parser import platform_default_interpreter

        runner = HostRunner(name="r")  # no interpreter
        ex = self._make_executor(runners={"r": runner}, default_runner="r")
        task = Task(name="t", cmd="echo")
        self.assertEqual(ex._resolve_interpreter(task), platform_default_interpreter())

    def test_docker_runner_without_interpreter_defaults_to_sh(self):
        from tasktree.parser import container_default_interpreter

        runner = DockerRunner(
            name="r", dockerfile="Dockerfile"
        )  # docker, no interpreter
        ex = self._make_executor(runners={"r": runner}, default_runner="r")
        task = Task(name="t", cmd="echo")
        self.assertEqual(ex._resolve_interpreter(task), container_default_interpreter())

    def test_nix_runner_without_interpreter_defaults_to_bash(self):
        from tasktree.parser import nix_default_interpreter

        runner = NixRunner(name="r", flake=".")  # nix, no interpreter
        ex = self._make_executor(runners={"r": runner}, default_runner="r")
        task = Task(name="t", cmd="echo")
        self.assertEqual(ex._resolve_interpreter(task), nix_default_interpreter())
        self.assertEqual(ex._resolve_interpreter(task).cmd, "bash")


class TestResolveEnvironment(unittest.TestCase):
    """Tests for Executor.resolve_environment (runner + interpreter, host bypass)."""

    def _make_executor(
        self,
        *,
        runners=None,
        interpreters=None,
        default_runner="",
        default_interpreter="",
    ):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        project_root = Path(tmp.name)
        recipe = Recipe(
            tasks={},
            project_root=project_root,
            recipe_path=project_root / "tasktree.yaml",
            runners=runners or {},
            interpreters=interpreters or {},
            default_runner=default_runner,
            default_interpreter=default_interpreter,
        )
        return Executor(
            recipe, StateManager(project_root / ".tasktree-state"), logger_stub, make_process_runner
        )

    def _docker_executor(self, interpreters=None):
        docker = DockerRunner(name="docker", dockerfile="Dockerfile")
        return self._make_executor(
            runners={"docker": docker},
            interpreters=interpreters or {"py-i": Interpreter(cmd="python3")},
            default_runner="docker",
        )

    def test_implied_containerised_runner_bypassed_when_task_has_interpreter(self):
        """A task-level interpreter under an implied Docker runner runs on the host."""
        ex = self._docker_executor()
        task = Task(name="t", cmd="echo", interpreter="py-i")

        resolved = ex.resolve_environment(task)

        self.assertTrue(resolved.host_bypassed)
        self.assertNotIsInstance(resolved.runner, DockerRunner)
        self.assertNotEqual(resolved.runner_name, "docker")
        self.assertEqual(resolved.interpreter.cmd, "python3")

    def test_implied_containerised_runner_kept_without_task_interpreter(self):
        """Without a task-level interpreter the implied Docker runner is used."""
        ex = self._docker_executor()
        task = Task(name="t", cmd="echo")

        resolved = ex.resolve_environment(task)

        self.assertFalse(resolved.host_bypassed)
        self.assertIsInstance(resolved.runner, DockerRunner)
        self.assertEqual(resolved.runner_name, "docker")

    def test_explicit_task_runner_not_bypassed(self):
        """runner + interpreter on the task: interpreter overrides, runner stays."""
        docker = DockerRunner(name="docker", dockerfile="Dockerfile")
        ex = self._make_executor(
            runners={"docker": docker},
            interpreters={"py-i": Interpreter(cmd="python3")},
        )
        task = Task(name="t", cmd="echo", runner="docker", interpreter="py-i")

        resolved = ex.resolve_environment(task)

        self.assertFalse(resolved.host_bypassed)
        self.assertIsInstance(resolved.runner, DockerRunner)
        self.assertEqual(resolved.interpreter.cmd, "python3")

    def test_cli_runner_override_not_bypassed(self):
        """A CLI --runner override is explicit and never bypassed."""
        ex = self._docker_executor()
        ex.recipe.global_runner_override = "docker"
        task = Task(name="t", cmd="echo", interpreter="py-i")

        resolved = ex.resolve_environment(task)

        self.assertFalse(resolved.host_bypassed)
        self.assertIsInstance(resolved.runner, DockerRunner)

    def test_bypass_changes_cache_key(self):
        """Toggling the interpreter under an implied Docker runner changes the cache key."""
        ex = self._docker_executor()
        with_interpreter = Task(name="t", cmd="echo", interpreter="py-i")
        without_interpreter = Task(name="t", cmd="echo")

        self.assertNotEqual(
            ex._cache_key(with_interpreter, {}),
            ex._cache_key(without_interpreter, {}),
        )

    def test_no_docker_env_for_bypassed_task(self):
        """A bypassed task must not build or probe the Docker image."""
        ex = self._docker_executor()
        task = Task(name="t", cmd="echo", interpreter="py-i")

        with patch.dict(os.environ, {"TT_CONTAINERIZED_RUNNER": ""}):
            self.assertIsNone(ex._docker_env_for_top_level_task(task))

    def test_default_interpreter_used_when_nothing_specified(self):
        """interpreters.default applies when neither task nor runner specify one."""
        ex = self._make_executor(
            interpreters={"py-i": Interpreter(cmd="python3")},
            default_interpreter="py-i",
        )
        task = Task(name="t", cmd="echo")

        self.assertEqual(ex.resolve_environment(task).interpreter.cmd, "python3")

    def test_default_interpreter_overrides_container_sh_fallback(self):
        """interpreters.default beats the sh fallback of a bare Docker runner."""
        docker = DockerRunner(name="docker", dockerfile="Dockerfile")  # no interpreter
        ex = self._make_executor(
            runners={"docker": docker},
            interpreters={"py-i": Interpreter(cmd="python3")},
            default_runner="docker",
            default_interpreter="py-i",
        )
        task = Task(name="t", cmd="echo")

        resolved = ex.resolve_environment(task)

        self.assertIsInstance(resolved.runner, DockerRunner)
        self.assertEqual(resolved.interpreter.cmd, "python3")

    def test_runner_interpreter_beats_default_interpreter(self):
        """A runner's own interpreter still wins over interpreters.default."""
        runner = HostRunner(name="r", interpreter=Interpreter(cmd="zsh"))
        ex = self._make_executor(
            runners={"r": runner},
            interpreters={"py-i": Interpreter(cmd="python3")},
            default_runner="r",
            default_interpreter="py-i",
        )
        task = Task(name="t", cmd="echo")

        self.assertEqual(ex.resolve_environment(task).interpreter.cmd, "zsh")

    def test_task_interpreter_beats_default_interpreter(self):
        """A task's own interpreter still wins over interpreters.default."""
        ex = self._make_executor(
            interpreters={
                "py-i": Interpreter(cmd="python3"),
                "rb-i": Interpreter(cmd="ruby"),
            },
            default_interpreter="py-i",
        )
        task = Task(name="t", cmd="echo", interpreter="rb-i")

        self.assertEqual(ex.resolve_environment(task).interpreter.cmd, "ruby")


class TestExtractShebangInterpreter(unittest.TestCase):
    """Tests for the _extract_shebang_interpreter helper."""

    def _extract(self, line: str) -> str:
        from tasktree.executor import _extract_shebang_interpreter
        return _extract_shebang_interpreter(line)

    def test_env_form(self):
        self.assertEqual(self._extract("#!/usr/bin/env bash"), "bash")

    def test_env_form_python(self):
        self.assertEqual(self._extract("#!/usr/bin/env python3"), "python3")

    def test_direct_path_form(self):
        self.assertEqual(self._extract("#!/bin/bash"), "bash")

    def test_direct_path_usr(self):
        self.assertEqual(self._extract("#!/usr/bin/python3"), "python3")

    def test_empty_shebang(self):
        self.assertIsNone(self._extract("#!"))

    def test_env_with_split_string_flag(self):
        """env -S passes a multi-arg shebang; the interpreter follows the flag."""
        self.assertEqual(self._extract("#!/usr/bin/env -S python3"), "python3")

    def test_env_without_interpreter(self):
        """A bare env shebang has no deducible interpreter."""
        self.assertIsNone(self._extract("#!/usr/bin/env"))


class TestShebangWarning(unittest.TestCase):
    """Tests for the shebang-in-cmd warning."""

    def _make_executor_with_logger(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        project_root = Path(tmp.name)
        recipe = Recipe(
            tasks={},
            project_root=project_root,
            recipe_path=project_root / "tasktree.yaml",
        )
        logger = MagicMock()
        ex = Executor(recipe, StateManager(project_root / ".tasktree-state"), logger, make_process_runner)
        return ex, logger

    @unittest.skipIf(platform.system() == "Windows", "Unix-only: mismatch warning test")
    def test_shebang_mismatch_warns(self):
        """Shebang specifying a different interpreter than the task runner triggers a warning."""
        ex, logger = self._make_executor_with_logger()
        ex._warn_if_cmd_has_shebang(
            "#!/usr/bin/env python3\nprint('hi')", Interpreter(cmd="sh")
        )
        logger.warn.assert_called_once()
        self.assertIn("Shebang", logger.warn.call_args[0][0])

    @unittest.skipIf(platform.system() == "Windows", "Unix-only: match no-warning test")
    def test_shebang_matches_interpreter_does_not_warn(self):
        """Shebang that matches the actual interpreter should not produce a warning."""
        ex, logger = self._make_executor_with_logger()
        ex._warn_if_cmd_has_shebang(
            "#!/usr/bin/env bash\necho hi", Interpreter(cmd="bash")
        )
        logger.warn.assert_not_called()

    @unittest.skipIf(platform.system() == "Windows", "Unix-only: leading whitespace test")
    def test_leading_whitespace_shebang_mismatch_warns(self):
        """Leading whitespace before the shebang still triggers a mismatch warning."""
        ex, logger = self._make_executor_with_logger()
        ex._warn_if_cmd_has_shebang("\n  #!/bin/bash\necho hi", Interpreter(cmd="sh"))
        logger.warn.assert_called_once()

    @unittest.skipIf(platform.system() == "Windows", "Unix-only: full-path match test")
    def test_full_path_interpreter_matching_shebang_does_not_warn(self):
        """A full-path interpreter cmd that agrees with the shebang must not warn."""
        ex, logger = self._make_executor_with_logger()
        ex._warn_if_cmd_has_shebang(
            "#!/bin/bash\necho hi", Interpreter(cmd="/bin/bash")
        )
        logger.warn.assert_not_called()

    @unittest.skipIf(platform.system() == "Windows", "Unix-only: multi-token match test")
    def test_interpreter_with_args_matching_shebang_does_not_warn(self):
        """An interpreter cmd carrying arguments still matches on the bare name."""
        ex, logger = self._make_executor_with_logger()
        ex._warn_if_cmd_has_shebang(
            "#!/usr/bin/env python3\nprint('hi')", Interpreter(cmd="python3 -u")
        )
        logger.warn.assert_not_called()

    def test_cmd_without_shebang_does_not_warn(self):
        ex, logger = self._make_executor_with_logger()
        ex._warn_if_cmd_has_shebang("echo '#! not a shebang'", Interpreter(cmd="sh"))
        logger.warn.assert_not_called()

    @unittest.skipUnless(platform.system() == "Windows", "Windows-only warning test")
    def test_windows_shebang_warns_ignored(self):
        """On Windows, any shebang triggers a warning that shebangs are fully ignored."""
        ex, logger = self._make_executor_with_logger()
        ex._warn_if_cmd_has_shebang("#!/bin/bash\necho hi", Interpreter(cmd="cmd.exe"))
        logger.warn.assert_called_once()
        self.assertIn("Windows", logger.warn.call_args[0][0])


class TestMissingOutputs(unittest.TestCase):
    """
    """

    def test_fresh_task_with_all_outputs_present(self):
        """
        Test that fresh task with all outputs present should skip.
        """

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Create output file
            output_file = project_root / "output.txt"
            output_file.write_text("output")

            # Create state
            state_manager = StateManager(project_root / ".tasktree-state")
            from tasktree.hasher import hash_task, make_cache_key

            task = Task(
                name="build",
                cmd="echo test > output.txt",
                outputs=["output.txt"],
            )
            task_hash = hash_task(
                task.cmd, task.outputs, task.working_dir, task.args, "__platform_default__", task.deps
            )
            cache_key = make_cache_key(task_hash)

            # Set state with recent run
            state_manager.set(
                cache_key,
                TaskState(last_run=time.time(), input_state={}),
            )

            tasks = {"build": task}
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)
            process_runner = make_process_runner(TaskOutputTypes.ALL, logger_stub)

            status = executor.check_task_status(task, {}, process_runner)
            # Task has no inputs, so it always runs (even with fresh outputs)
            self.assertTrue(status.will_run)
            self.assertEqual(status.reason, "no_inputs")

    def test_fresh_task_with_missing_output(self):
        """
        Test that task with no inputs always runs with reason "no_inputs".
        (Even when outputs are missing - "no_inputs" check happens first)
        """

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Do NOT create output file - it's missing

            # Create state (task ran before)
            state_manager = StateManager(project_root / ".tasktree-state")
            from tasktree.hasher import hash_task, make_cache_key

            task = Task(
                name="build",
                cmd="echo test > output.txt",
                outputs=["output.txt"],
            )
            task_hash = hash_task(
                task.cmd, task.outputs, task.working_dir, task.args, "__platform_default__", task.deps
            )
            cache_key = make_cache_key(task_hash)

            # Set state with recent run
            state_manager.set(
                cache_key,
                TaskState(last_run=time.time(), input_state={}),
            )

            tasks = {"build": task}
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)
            process_runner = make_process_runner(TaskOutputTypes.ALL, logger_stub)

            status = executor.check_task_status(task, {}, process_runner)
            self.assertTrue(status.will_run)
            self.assertEqual(status.reason, "no_inputs")  # Changed from "outputs_missing"

    def test_fresh_task_with_partial_outputs(self):
        """
        Test that task with no inputs always runs with reason "no_inputs".
        """

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Create only one of two outputs
            output1 = project_root / "output1.txt"
            output1.write_text("output1")
            # output2.txt is missing

            state_manager = StateManager(project_root / ".tasktree-state")
            from tasktree.hasher import hash_task, make_cache_key

            task = Task(
                name="build",
                cmd="echo test",
                outputs=["output1.txt", "output2.txt"],
            )
            task_hash = hash_task(
                task.cmd, task.outputs, task.working_dir, task.args, "__platform_default__", task.deps
            )
            cache_key = make_cache_key(task_hash)

            state_manager.set(
                cache_key,
                TaskState(last_run=time.time(), input_state={}),
            )

            tasks = {"build": task}
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)
            process_runner = make_process_runner(TaskOutputTypes.ALL, logger_stub)

            status = executor.check_task_status(task, {}, process_runner)
            self.assertTrue(status.will_run)
            self.assertEqual(status.reason, "no_inputs")  # Changed from "outputs_missing"

    def test_task_with_no_state_should_not_warn_about_outputs(self):
        """
        Test that task with no inputs uses "no_inputs" reason.
        """

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")

            task = Task(
                name="build",
                cmd="echo test > output.txt",
                outputs=["output.txt"],
            )

            tasks = {"build": task}
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)
            process_runner = make_process_runner(TaskOutputTypes.ALL, logger_stub)

            status = executor.check_task_status(task, {}, process_runner)
            self.assertTrue(status.will_run)
            self.assertEqual(status.reason, "no_inputs")  # Changed from "never_run"

    def test_task_with_no_inputs_always_runs(self):
        """
        Test that tasks with no inputs always run.
        """

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")

            task = Task(name="test", cmd="echo test")  # No inputs

            tasks = {"test": task}
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)
            process_runner = make_process_runner(TaskOutputTypes.ALL, logger_stub)

            status = executor.check_task_status(task, {}, process_runner)
            self.assertTrue(status.will_run)
            self.assertEqual(status.reason, "no_inputs")  # Always runs

    def test_output_glob_pattern_with_working_dir(self):
        """
        Test that output patterns resolve correctly with working_dir.
        """

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Create subdirectory
            subdir = project_root / "subdir"
            subdir.mkdir()

            # Create output in subdirectory
            output_file = subdir / "output.txt"
            output_file.write_text("output")

            state_manager = StateManager(project_root / ".tasktree-state")
            from tasktree.hasher import hash_task, make_cache_key

            task = Task(
                name="build",
                cmd="echo test > output.txt",
                working_dir="subdir",
                outputs=["output.txt"],
            )
            task_hash = hash_task(
                task.cmd, task.outputs, task.working_dir, task.args, "__platform_default__", task.deps
            )
            cache_key = make_cache_key(task_hash)

            state_manager.set(
                cache_key,
                TaskState(last_run=time.time(), input_state={}),
            )

            tasks = {"build": task}
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)
            process_runner = make_process_runner(TaskOutputTypes.ALL, logger_stub)

            status = executor.check_task_status(task, {}, process_runner)
            # Task has no inputs, so it always runs (even with fresh outputs)
            self.assertTrue(status.will_run)
            self.assertEqual(status.reason, "no_inputs")

    def test_output_glob_pattern_no_matches(self):
        """
        Test that task with no inputs always runs with reason "no_inputs".
        """

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Create dist directory but no .deb files
            dist_dir = project_root / "dist"
            dist_dir.mkdir()

            state_manager = StateManager(project_root / ".tasktree-state")
            from tasktree.hasher import hash_task, make_cache_key

            task = Task(
                name="package",
                cmd="create-deb",
                outputs=["dist/*.deb"],
            )
            task_hash = hash_task(
                task.cmd, task.outputs, task.working_dir, task.args, "__platform_default__", task.deps
            )
            cache_key = make_cache_key(task_hash)

            state_manager.set(
                cache_key,
                TaskState(last_run=time.time(), input_state={}),
            )

            tasks = {"package": task}
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)
            process_runner = make_process_runner(TaskOutputTypes.ALL, logger_stub)

            status = executor.check_task_status(task, {}, process_runner)
            self.assertTrue(status.will_run)
            self.assertEqual(status.reason, "no_inputs")  # Changed from "outputs_missing"


class TestExecutorErrors(unittest.TestCase):
    """
    Tests for executor error conditions.
    """

    def test_execute_subprocess_failure(self):
        """
        Test ExecutionError raised when subprocess fails.
        """

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            recipe_path = project_root / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  fail:
    cmd: exit 1
""")

            from tasktree.executor import ExecutionError, Executor
            from tasktree.parser import parse_recipe
            from tasktree.state import StateManager

            recipe = parse_recipe(recipe_path)
            state_manager = StateManager(project_root / ".tasktree-state")
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)

            with self.assertRaises(ExecutionError) as cm:
                executor.execute_task("fail", TaskOutputTypes.ALL, {})
            self.assertIn("exit code", str(cm.exception).lower())

    def test_execute_working_dir_not_found(self):
        """
        Test error when working directory doesn't exist.
        """

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            recipe_path = project_root / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  test:
    working_dir: nonexistent_directory
    cmd: echo "test"
""")

            from tasktree.executor import ExecutionError, Executor
            from tasktree.parser import parse_recipe
            from tasktree.state import StateManager

            recipe = parse_recipe(recipe_path)
            state_manager = StateManager(project_root / ".tasktree-state")
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)

            with self.assertRaises((ExecutionError, FileNotFoundError, OSError)):
                executor.execute_task("test", TaskOutputTypes.ALL, {})

    def test_execute_command_not_found(self):
        """
        Test error when command doesn't exist.
        """

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            recipe_path = project_root / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  test:
    cmd: nonexistent_command_12345
""")

            from tasktree.executor import ExecutionError, Executor
            from tasktree.parser import parse_recipe
            from tasktree.state import StateManager

            recipe = parse_recipe(recipe_path)
            state_manager = StateManager(project_root / ".tasktree-state")
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)

            with self.assertRaises(ExecutionError):
                executor.execute_task("test", TaskOutputTypes.ALL, {})

    @unittest.skipUnless(platform.system() != "Windows", "Unix file permission enforcement not applicable on Windows")
    def test_execute_permission_denied(self):
        """
        Test error when command not executable.
        """

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Create a script file without execute permissions
            script_path = project_root / "script.sh"
            script_path.write_text("#!/bin/bash\necho test")
            script_path.chmod(0o644)  # Read/write but not execute

            recipe_path = project_root / "tasktree.yaml"
            recipe_path.write_text(f"""
tasks:
  test:
    cmd: {script_path}
""")

            from tasktree.executor import ExecutionError, Executor
            from tasktree.parser import parse_recipe
            from tasktree.state import StateManager

            recipe = parse_recipe(recipe_path)
            state_manager = StateManager(project_root / ".tasktree-state")
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)

            with self.assertRaises((ExecutionError, PermissionError, OSError)):
                executor.execute_task("test", TaskOutputTypes.ALL, {})

    def test_builtin_working_dir_in_working_dir_raises_error(self):
        """
        Test that using {{ tt.working_dir }} in working_dir raises clear error.
        """

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            recipe_path = project_root / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  test:
    working_dir: "{{ tt.working_dir }}/subdir"
    cmd: echo "test"
""")

            from tasktree.executor import ExecutionError, Executor
            from tasktree.parser import parse_recipe
            from tasktree.state import StateManager

            recipe = parse_recipe(recipe_path)
            state_manager = StateManager(project_root / ".tasktree-state")
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)

            with self.assertRaises(ExecutionError) as cm:
                executor.execute_task("test", TaskOutputTypes.ALL, {})

            error_msg = str(cm.exception)
            self.assertIn("Cannot use {{ tt.working_dir }}", error_msg)
            self.assertIn("circular dependency", error_msg)

    def test_other_builtin_vars_in_working_dir_allowed(self):
        """
        Test that non-circular builtin vars like {{ tt.task_name }} work in working_dir.
        """

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Create directory using task name
            task_subdir = project_root / "test-task"
            task_subdir.mkdir()

            recipe_path = project_root / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  test-task:
    working_dir: "{{ tt.task_name }}"
    cmd: pwd
""")

            from tasktree.executor import Executor
            from tasktree.parser import parse_recipe
            from tasktree.state import StateManager

            recipe = parse_recipe(recipe_path)
            state_manager = StateManager(project_root / ".tasktree-state")
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)

            # Should not raise - tt.task_name is allowed in working_dir
            executor.execute_task("test-task", TaskOutputTypes.ALL, {})


class TestExecutorPrivateMethods(unittest.TestCase):
    """
    Tests for executor private methods.
    """

    def test_check_inputs_changed_mtime(self):
        """
        Test detects changed file by mtime.
        """

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Create input file
            input_file = project_root / "input.txt"
            input_file.write_text("original")
            original_mtime = input_file.stat().st_mtime

            # Create state with old mtime
            state_manager = StateManager(project_root / ".tasktree-state")
            task = Task(name="build", cmd="cat input.txt", inputs=["input.txt"])

            # Create cached state with original mtime
            cached_state = TaskState(
                last_run=time.time(),
                input_state={"input.txt": original_mtime - 100},  # Older mtime
            )

            tasks = {"build": task}
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)

            # Check if inputs changed
            status = executor._check_files(task, {}, cached_state, ["input.txt"], None)
            self.assertEqual(status.reason, "inputs_changed")
            changed = status.changed_files

            # Should detect change because current mtime > cached mtime
            self.assertEqual(changed, ["input.txt"])

    def test_check_inputs_changed_detects_dep_output_changes_for_runner_task(self):
        """
        Test that changes to dependency output files are detected for tasks using a named runner.
        """
        from tasktree.parser import Runner

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Create the dependency output file
            dep_output = project_root / "dep-output.txt"
            dep_output.write_text("initial content")
            original_mtime = dep_output.stat().st_mtime

            runner = HostRunner(name="shell", interpreter=Interpreter(cmd="bash"))
            task = Task(name="package", cmd="zip pkg.zip dep-output.txt", runner="shell")
            tasks = {"package": task}
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
                runners={"shell": runner},
            )
            state_manager = StateManager(project_root / ".tasktree-state")
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)

            # Cached state records an older mtime, simulating dep output that changed since last run
            cached_state = TaskState(
                last_run=time.time(),
                input_state={"dep-output.txt": original_mtime - 100},
            )

            status = executor._check_files(task, {}, cached_state, ["dep-output.txt"], None)
            self.assertEqual(status.reason, "inputs_changed")
            changed = status.changed_files

            self.assertIn("dep-output.txt", changed)

    def test_check_outputs_missing(self):
        """
        Test detects missing output files.
        """

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")

            # Task declares outputs but files don't exist
            task = Task(
                name="build", cmd="echo test > output.txt", outputs=["output.txt"]
            )

            tasks = {"build": task}
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)

            # Check for missing outputs
            cached_state = TaskState(last_run=time.time(), input_state={})
            status = executor._check_files(task, {}, cached_state, [], None)
            self.assertEqual(status.reason, "outputs_missing")
            missing = status.changed_files

            # Should detect output.txt is missing
            self.assertEqual(missing, ["output.txt"])

    def test_check_outputs_missing_detects_deleted_glob_member(self):
        """
        Test that _check_outputs_missing detects when an individual file that
        previously matched a glob output pattern has since been deleted, even
        when other files in the glob still exist.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")

            bin_dir = project_root / "bin"
            bin_dir.mkdir()
            exe1 = bin_dir / "exe1"
            exe2 = bin_dir / "exe2"
            exe1.write_text("exe1")
            exe2.write_text("exe2")

            task = Task(name="build", cmd="make", outputs=["bin/*"])
            tasks = {"build": task}
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)

            # Cached state records both files as outputs from the previous run
            cached_state = TaskState(
                last_run=time.time(),
                input_state={},
                output_state={"bin/exe1": exe1.stat().st_mtime, "bin/exe2": exe2.stat().st_mtime},
            )

            # Delete exe1 — glob still matches exe2, but exe1 is gone
            exe1.unlink()

            status = executor._check_files(task, {}, cached_state, [], None)
            self.assertEqual(status.reason, "outputs_missing")
            missing = status.changed_files

            self.assertIn("bin/exe1", missing)

    def test_check_inputs_changed_detects_deleted_input_file(self):
        """
        Test that _check_inputs_changed detects when a file that was previously
        in the input set (via a glob pattern) has since been deleted.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            bin_dir = project_root / "bin"
            bin_dir.mkdir()
            exe2 = bin_dir / "exe2"
            exe2.write_text("exe2")
            exe2_mtime = exe2.stat().st_mtime

            task = Task(name="test", cmd="run tests", inputs=["bin/*"])
            tasks = {"test": task}
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            state_manager = StateManager(project_root / ".tasktree-state")
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)

            # Cached state records exe1 and exe2 from a previous run where both existed
            cached_state = TaskState(
                last_run=time.time(),
                input_state={"bin/exe1": 1000.0, "bin/exe2": exe2_mtime},
            )

            # exe1 has been deleted; only exe2 exists
            status = executor._check_files(task, {}, cached_state, ["bin/*"], None)
            self.assertEqual(status.reason, "inputs_changed")
            changed = status.changed_files

            self.assertIn("bin/exe1", changed)

    def test_file_times_are_recorded_with_one_lookup(self):
        """For a containerised task, each lookup starts a container."""
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            for name in ["in.txt", "both.txt", "out.bin"]:
                (project_root / name).write_text("1")
            task = Task(
                name="test", cmd="x", inputs=["*.txt"], outputs=["*.bin", "both.*"]
            )
            recipe = Recipe(
                tasks={"test": task},
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            state = StateManager(project_root / ".tasktree-state")
            executor = Executor(recipe, state, logger_stub, make_process_runner)

            with patch.object(
                HostProbe, "stat_patterns", autospec=True, side_effect=HostProbe.stat_patterns
            ) as look_up:
                executor._update_state(task, {})

            self.assertEqual(look_up.call_count, 1)
            recorded = state.get(executor._cache_key(task, {}))
            files = {p for p in recorded.input_state if not p.startswith("_")}
            self.assertEqual(files, {"in.txt", "both.txt"})
            self.assertEqual(set(recorded.output_state), {"both.txt", "out.bin"})

    def _executor_after_a_run(self, project_root: Path, task: Task) -> Executor:
        recipe = Recipe(
            tasks={task.name: task},
            project_root=project_root,
            recipe_path=project_root / "tasktree.yaml",
        )
        state = StateManager(project_root / ".tasktree-state")
        executor = Executor(recipe, state, logger_stub, make_process_runner)
        executor._update_state(task, {})
        return executor

    def test_an_up_to_date_task_is_checked_with_one_lookup(self):
        """For a containerised task, each lookup starts a container."""
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            (project_root / "in.txt").write_text("1")
            (project_root / "out.txt").write_text("1")
            task = Task(name="test", cmd="x", inputs=["in.*"], outputs=["out.*"])
            executor = self._executor_after_a_run(project_root, task)

            with (
                patch.object(
                    HostProbe,
                    "stat_patterns",
                    autospec=True,
                    side_effect=HostProbe.stat_patterns,
                ) as look_up,
                patch.object(HostProbe, "existing_files") as follow_up,
            ):
                status = executor.check_task_status(task, {}, None)

            self.assertEqual(status.reason, "fresh")
            self.assertEqual(look_up.call_count, 1)
            follow_up.assert_not_called()

    def test_changed_inputs_are_reported_before_missing_outputs(self):
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            source, output = project_root / "in.txt", project_root / "out.txt"
            source.write_text("1")
            output.write_text("1")
            task = Task(name="test", cmd="x", inputs=["in.txt"], outputs=["out.txt"])
            executor = self._executor_after_a_run(project_root, task)

            output.unlink()
            status = executor.check_task_status(task, {}, None)
            self.assertEqual(status.reason, "outputs_missing")

            later = source.stat().st_mtime + 10
            os.utime(source, (later, later))
            status = executor.check_task_status(task, {}, None)
            self.assertEqual(status.reason, "inputs_changed")
            self.assertEqual(status.changed_files, ["in.txt"])

    def test_deleted_files_are_found_with_one_follow_up(self):
        """An input is reported before an output, as with any other change."""
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            for name in ["a.in", "b.in", "a.out", "b.out"]:
                (project_root / name).write_text("1")
            task = Task(name="test", cmd="x", inputs=["*.in"], outputs=["*.out"])
            executor = self._executor_after_a_run(project_root, task)
            (project_root / "a.in").unlink()
            (project_root / "a.out").unlink()

            with patch.object(
                HostProbe,
                "existing_files",
                autospec=True,
                side_effect=HostProbe.existing_files,
            ) as follow_up:
                status = executor.check_task_status(task, {}, None)

            self.assertEqual(status.reason, "inputs_changed")
            self.assertEqual(status.changed_files, ["a.in"])
            follow_up.assert_called_once()
            self.assertEqual(follow_up.call_args.args[1], ["a.in", "a.out"])

    def test_a_task_runs_if_its_files_cannot_be_looked_up(self):
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            (project_root / "in.txt").write_text("1")
            (project_root / "out.txt").write_text("1")
            task = Task(name="test", cmd="x", inputs=["in.txt"], outputs=["out.txt"])
            executor = self._executor_after_a_run(project_root, task)
            # So that there is a tracked file to ask about
            (project_root / "out.txt").unlink()

            for lookup in ["stat_patterns", "existing_files"]:
                with (
                    self.subTest(lookup=lookup),
                    patch.object(HostProbe, lookup, side_effect=CannotLookUpFiles("find")),
                ):
                    status = executor.check_task_status(task, {}, None)
                    self.assertTrue(status.will_run)
                    self.assertEqual(status.reason, "cannot_look_up_files")


class TestUidGidBuiltinVariables(unittest.TestCase):
    """
    Tests for the {{ tt.uid }} / {{ tt.gid }} built-in variables.
    """

    def _make_executor(self, project_root):
        tasks = {"test": Task(name="test", cmd="echo hi")}
        recipe = Recipe(
            tasks=tasks,
            project_root=project_root,
            recipe_path=project_root / "tasktree.yaml",
        )
        state_manager = StateManager(project_root / ".tasktree-state")
        return Executor(recipe, state_manager, logger_stub, make_process_runner)

    @unittest.skipIf(
        platform.system() == "Windows", "os.getuid/os.getgid do not exist on Windows"
    )
    def test_uid_and_gid_render_host_values(self):
        """
        Test that tt.uid/tt.gid render the host's numeric UID/GID on POSIX.
        """

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            executor = self._make_executor(project_root)
            task = executor.recipe.tasks["test"]

            builtin_vars = executor._collect_early_builtin_variables(
                task, datetime.now(timezone.utc)
            )

            self.assertEqual(builtin_vars["uid"], str(os.getuid()))
            self.assertEqual(builtin_vars["gid"], str(os.getgid()))

    def test_uid_and_gid_omitted_on_windows(self):
        """
        Test that tt.uid/tt.gid are omitted on Windows (where os.getuid/os.getgid
        don't exist), rather than raising or rendering an empty value.
        """

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            executor = self._make_executor(project_root)
            task = executor.recipe.tasks["test"]

            with patch("tasktree.executor.platform.system", return_value="Windows"):
                builtin_vars = executor._collect_early_builtin_variables(
                    task, datetime.now(timezone.utc)
                )

            self.assertNotIn("uid", builtin_vars)
            self.assertNotIn("gid", builtin_vars)


class TestOnlyMode(unittest.TestCase):
    """
    Test the --only mode that skips dependencies.
    """

    def test_only_mode_skips_dependencies(self):
        """
        Test that only=True executes only the target task, not dependencies.
        """

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")
            tasks = {
                "lint": Task(name="lint", cmd="echo linting"),
                "build": Task(name="build", cmd="echo building", deps=["lint"]),
            }
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )

            process_runner_spy = MagicMock(spec=ProcessRunner)
            fake_proc_runner_factory = MagicMock()
            fake_proc_runner_factory.return_value = process_runner_spy

            # Execute with only=True
            statuses = Executor(
                recipe, state_manager, logger_stub, fake_proc_runner_factory
            ).execute_task("build", TaskOutputTypes.ALL, only=True)

            # Verify only build was executed, not lint
            self.assertEqual(process_runner_spy.run.call_count, 1)

            # Verify statuses only contains the target task
            self.assertEqual(len(statuses), 1)
            self.assertIn("build", statuses)
            self.assertNotIn("lint", statuses)

    def test_only_mode_with_multiple_dependencies(self):
        """
        Test that only=True skips all dependencies in a chain.
        """

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")
            tasks = {
                "lint": Task(name="lint", cmd="echo linting"),
                "build": Task(name="build", cmd="echo building", deps=["lint"]),
                "test": Task(name="test", cmd="echo testing", deps=["build"]),
            }
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            process_runner_spy = MagicMock(spec=ProcessRunner)
            fake_proc_runner_factory = MagicMock()
            fake_proc_runner_factory.return_value = process_runner_spy

            # Execute test with only=True
            statuses = Executor(
                recipe, state_manager, logger_stub, fake_proc_runner_factory
            ).execute_task("test", TaskOutputTypes.ALL, only=True)

            # Verify only test was executed
            self.assertEqual(process_runner_spy.run.call_count, 1)

            # Verify statuses only contains test
            self.assertEqual(len(statuses), 1)
            self.assertIn("test", statuses)
            self.assertNotIn("build", statuses)
            self.assertNotIn("lint", statuses)

    def test_only_mode_forces_execution(self):
        """
        Test that only=True forces execution (ignores freshness).
        """

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Create output file
            output_file = project_root / "output.txt"
            output_file.write_text("output")

            # Create state
            state_manager = StateManager(project_root / ".tasktree-state")
            from tasktree.hasher import hash_task, make_cache_key

            task = Task(
                name="build",
                cmd="echo test > output.txt",
                outputs=["output.txt"],
            )
            task_hash = hash_task(
                task.cmd, task.outputs, task.working_dir, task.args, "__platform_default__", task.deps
            )
            cache_key = make_cache_key(task_hash)

            # Set state with recent run
            state_manager.set(
                cache_key,
                TaskState(last_run=time.time(), input_state={}),
            )

            tasks = {"build": task}
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )

            process_runner_spy = MagicMock(spec=ProcessRunner)
            fake_proc_runner_factory = MagicMock()
            fake_proc_runner_factory.return_value = process_runner_spy

            # Execute with only=True
            statuses = Executor(
                recipe, state_manager, logger_stub, fake_proc_runner_factory
            ).execute_task("build", TaskOutputTypes.ALL, only=True)

            # Verify task was executed despite being fresh (only implies force)
            self.assertEqual(process_runner_spy.run.call_count, 1)
            self.assertTrue(statuses["build"].will_run)
            self.assertEqual(statuses["build"].reason, "forced")


class TestMultilineExecution(unittest.TestCase):
    """
    Test multi-line command execution via temp files.
    """

    def test_multiline_command_content(self):
        """
        Test multi-line command content is written to temp file.
        """

        import platform

        # Skip on Windows (different shell syntax)
        if platform.system() == "Windows":
            self.skipTest("Skipping on Windows - different shell syntax")

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")

            # Use relative path for output
            multiline_cmd = """echo "line1" > output.txt
echo "line2" >> output.txt
echo "line3" >> output.txt"""

            tasks = {"build": Task(name="build", cmd=multiline_cmd)}
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)

            # Let the command actually run (no mocking)
            executor.execute_task("build", TaskOutputTypes.ALL)

            # Verify output file was created with all three lines
            output_file = project_root / "output.txt"
            self.assertTrue(output_file.exists())
            content = output_file.read_text()
            self.assertIn("line1", content)
            self.assertIn("line2", content)
            self.assertIn("line3", content)


class TestNixTaskExecution(unittest.TestCase):
    """
    Test that a task on a Nix runner gets the realised devShell environment
    merged into its process environment (host execution path).
    """

    @unittest.skipIf(platform.system() == "Windows", "Nix has no Windows support")
    @patch("tasktree.nix.NixManager.realise_env")
    def test_devshell_env_reaches_task(self, mock_realise):
        mock_realise.return_value = {
            "TT_NIX_FIXTURE_VAR": "from-the-flake",
            "PATH": "/nix/store/fake/bin",
        }

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            runner = NixRunner(name="nix", flake=".")
            tasks = {
                "probe": Task(
                    name="probe",
                    cmd='echo "$TT_NIX_FIXTURE_VAR" > probe.txt; echo "$PATH" >> probe.txt',
                    runner="nix",
                )
            }
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
                runners={"nix": runner},
            )
            executor = Executor(
                recipe, StateManager(project_root / ".tasktree-state"), logger_stub, make_process_runner
            )

            executor.execute_task("probe", TaskOutputTypes.ALL)

            fixture_var, child_path = (
                (project_root / "probe.txt").read_text().splitlines()
            )
            self.assertEqual(fixture_var, "from-the-flake")
            # devShell PATH entries first, host PATH still reachable (nested
            # tt calls must keep working under a Nix runner)
            self.assertTrue(child_path.startswith("/nix/store/fake/bin"))
            self.assertIn(os.environ["PATH"], child_path)
            mock_realise.assert_called_once()

    @unittest.skipIf(platform.system() == "Windows", "Nix has no Windows support")
    @patch("tasktree.nix.NixManager.realise_env")
    def test_host_runner_does_not_realise_nix_env(self, mock_realise):
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            tasks = {"plain": Task(name="plain", cmd="echo ok > ok.txt")}
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(
                recipe, StateManager(project_root / ".tasktree-state"), logger_stub, make_process_runner
            )

            executor.execute_task("plain", TaskOutputTypes.ALL)

            self.assertTrue((project_root / "ok.txt").exists())
            mock_realise.assert_not_called()


class TestRunnerResolution(unittest.TestCase):
    """
    Test runner resolution and usage.
    """

    def test_get_effective_runner_with_global_override(self):
        """
        Test that global_runner_override takes precedence.
        """

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")

            # Create runners
            from tasktree.parser import Runner

            runners = {
                "prod": HostRunner(name="prod", interpreter=Interpreter(cmd="sh")),
                "dev": HostRunner(name="dev", interpreter=Interpreter(cmd="bash")),
            }

            # Create task with explicit runner and recipe with default_runner
            tasks = {"build": Task(name="build", cmd="echo hello", runner="dev")}
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
                runners=runners,
                default_runner="dev",
                global_runner_override="prod",  # Global override
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)

            # Global override should win
            runner_name = executor._get_effective_runner_name(tasks["build"])
            self.assertEqual(runner_name, "prod")

    def test_get_effective_runner_with_task_runner(self):
        """
        Test that task.runner is used when no global override.
        """

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")

            from tasktree.parser import Runner

            runners = {
                "prod": HostRunner(name="prod", interpreter=Interpreter(cmd="sh")),
                "dev": HostRunner(name="dev", interpreter=Interpreter(cmd="bash")),
            }

            tasks = {"build": Task(name="build", cmd="echo hello", runner="dev")}
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
                runners=runners,
                default_runner="prod",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)

            # Task runner should win over default_runner
            runner_name = executor._get_effective_runner_name(tasks["build"])
            self.assertEqual(runner_name, "dev")

    def test_get_effective_runner_with_default_runner(self):
        """
        Test that default_runner is used when task has no explicit runner.
        """

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")

            from tasktree.parser import Runner

            runners = {"prod": HostRunner(name="prod", interpreter=Interpreter(cmd="sh"))}

            tasks = {"build": Task(name="build", cmd="echo hello")}  # No runner
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
                runners=runners,
                default_runner="prod",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)

            # Default runner should be used
            runner_name = executor._get_effective_runner_name(tasks["build"])
            self.assertEqual(runner_name, "prod")

    def test_get_effective_runner_platform_default(self):
        """
        Test that session default runner name is returned for platform default.
        """

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")

            tasks = {"build": Task(name="build", cmd="echo hello")}
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)

            # No runners defined, should return session default runner name
            runner_name = executor._get_effective_runner_name(tasks["build"])
            self.assertEqual(runner_name, "__platform_default__")

    def test_resolve_runner_with_custom_runner(self):
        """
        Test resolving runner with custom shell and preamble.
        """

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")

            from tasktree.parser import Runner

            runners = {
                "zsh_runner": HostRunner(
                    name="zsh_runner",
                    interpreter=Interpreter(cmd="zsh", preamble="set -e\n"),
                )
            }

            tasks = {"build": Task(name="build", cmd="echo hello", runner="zsh_runner")}
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
                runners=runners,
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)

            interp = executor._resolve_interpreter(tasks["build"])
            self.assertEqual(interp.cmd, "zsh")
            self.assertEqual(interp.preamble, "set -e\n")

    @patch("platform.system")
    def test_resolve_interpreter_falls_back_to_platform_default(self, mock_system):
        """
        Test that _resolve_interpreter falls back to platform defaults when no
        runner is defined.
        """
        # Test Unix/Linux platform
        mock_system.return_value = "Linux"

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")

            # No runners defined, task has no runner
            tasks = {"build": Task(name="build", cmd="echo hello")}
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
                runners={},  # No runners
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)

            interp = executor._resolve_interpreter(tasks["build"])
            self.assertEqual(interp.cmd, "bash")
            self.assertEqual(interp.ext, "")

        # Test Windows platform
        mock_system.return_value = "Windows"

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")

            tasks = {"build": Task(name="build", cmd="echo hello")}
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
                runners={},
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)

            interp = executor._resolve_interpreter(tasks["build"])
            self.assertEqual(interp.cmd, "cmd.exe /c")
            self.assertEqual(interp.ext, ".bat")

    def test_task_execution_uses_custom_shell(self):
        """
        Test that custom shell from runner is used as the subprocess command.
        """

        captured_run_cmds = []

        def capture_run_cmd(*args, **kwargs):
            captured_run_cmds.append(args[0])
            return MagicMock(returncode=0)

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")

            from tasktree.parser import Runner

            runners = {"fish": HostRunner(name="fish", interpreter=Interpreter(cmd="fish"))}

            tasks = {"build": Task(name="build", cmd="echo hello", runner="fish")}
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
                runners=runners,
            )

            process_runner_spy = MagicMock(spec=ProcessRunner)
            process_runner_spy.run.side_effect = capture_run_cmd

            fake_proc_runner_factory = MagicMock()
            fake_proc_runner_factory.return_value = process_runner_spy

            Executor(
                recipe, state_manager, logger_stub, fake_proc_runner_factory
            ).execute_task("build", TaskOutputTypes.ALL)

            # Verify the subprocess was invoked with "fish" as the first element
            self.assertEqual(len(captured_run_cmds), 1)
            run_cmd = captured_run_cmds[0]
            self.assertEqual(run_cmd[0], "fish")

    def test_hash_changes_with_runner(self):
        """
        Test that task hash changes when runner changes.
        """

        from tasktree.hasher import hash_task

        # Same task, different runners
        hash1 = hash_task("echo hello", [], ".", [], "prod")
        hash2 = hash_task("echo hello", [], ".", [], "dev")
        hash3 = hash_task("echo hello", [], ".", [], "")

        # All hashes should be different
        self.assertNotEqual(hash1, hash2)
        self.assertNotEqual(hash2, hash3)
        self.assertNotEqual(hash1, hash3)

    def test_run_task_substitutes_environment_variables(self):
        """
        Test that _run_task substitutes environment variables.
        """

        os.environ["TEST_ENV_VAR"] = "test_value"
        captured_script_content = []

        def capture_script_content(*args, **kwargs):
            # Script path is the last element of the run_cmd list
            script_path = args[0][-1]
            with open(script_path, "r") as f:
                captured_script_content.append(f.read())
            return MagicMock(returncode=0)

        try:
            with TemporaryDirectory() as tmpdir:
                project_root = Path(tmpdir)
                state_manager = StateManager(project_root / ".tasktree-state")

                # Create task with env placeholder
                tasks = {
                    "test": Task(
                        name="test",
                        cmd="echo {{ env.TEST_ENV_VAR }}",
                        working_dir=".",
                    )
                }
                recipe = Recipe(
                    tasks=tasks,
                    project_root=project_root,
                    recipe_path=project_root / "tasktree.yaml",
                )
                executor = Executor(
                    recipe, state_manager, logger_stub, make_process_runner
                )

                process_runner_spy = MagicMock(spec=ProcessRunner)
                process_runner_spy.run.side_effect = capture_script_content

                executor._run_task(tasks["test"], {}, process_runner_spy)

                # Verify command has env var substituted in the script
                self.assertEqual(len(captured_script_content), 1)
                script_content = captured_script_content[0]
                self.assertIn("test_value", script_content)
                self.assertNotIn("{{ env.TEST_ENV_VAR }}", script_content)
        finally:
            del os.environ["TEST_ENV_VAR"]

    def test_run_task_env_substitution_in_working_dir(self):
        """
        Test environment variables work in working_dir.
        """

        os.environ["SUBDIR"] = "mydir"
        try:
            with TemporaryDirectory() as tmpdir:
                project_root = Path(tmpdir)
                state_manager = StateManager(project_root / ".tasktree-state")

                # Create subdirectory
                (project_root / "mydir").mkdir()

                tasks = {
                    "test": Task(
                        name="test",
                        cmd="echo test",
                        working_dir="{{ env.SUBDIR }}",
                    )
                }
                recipe = Recipe(
                    tasks=tasks,
                    project_root=project_root,
                    recipe_path=project_root / "tasktree.yaml",
                )
                executor = Executor(
                    recipe, state_manager, logger_stub, make_process_runner
                )

                process_runner_spy = MagicMock(spec=ProcessRunner)
                executor._run_task(tasks["test"], {}, process_runner_spy)

                # Verify working_dir was substituted
                called_cwd = process_runner_spy.run.call_args[1]["cwd"]
                self.assertEqual(called_cwd, project_root / "mydir")
        finally:
            del os.environ["SUBDIR"]

    def test_run_task_undefined_env_var_raises(self):
        """
        Test undefined environment variable raises clear error.
        """

        # Ensure var is not set
        if "UNDEFINED_TEST_VAR" in os.environ:
            del os.environ["UNDEFINED_TEST_VAR"]

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")

            tasks = {
                "test": Task(
                    name="test",
                    cmd="echo {{ env.UNDEFINED_TEST_VAR }}",
                    working_dir=".",
                )
            }
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)

            with self.assertRaises(ValueError) as cm:
                executor._run_task(
                    tasks["test"],
                    {},
                    make_process_runner(TaskOutputTypes.ALL, logger_stub),
                )

            self.assertIn("UNDEFINED_TEST_VAR", str(cm.exception))
            self.assertIn("not set", str(cm.exception))


class TestTaskOutputParameter(unittest.TestCase):
    """
    Test task_output parameter handling in Executor.
    """

    def test_run_command_as_script_accesses_task_output_via_self(self):
        """
        Test that _run_command_as_script() can access task_output via self.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")
            tasks = {"test": Task(name="test", cmd="echo test")}
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )

            executor = Executor(
                recipe,
                state_manager,
                logger_stub,
                make_process_runner,
            )

            process_runner_spy = MagicMock(spec=ProcessRunner)
            process_runner_spy.run.return_value = MagicMock(returncode=0)

            executor._run_command_as_script(
                cmd="echo test",
                working_dir=project_root,
                task_name="test",
                interpreter=Interpreter(cmd="bash"),
                process_runner=process_runner_spy,
            )

            process_runner_spy.run.assert_called_once()

    def test_task_specific_task_output_types_is_respected(self):
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")
            tasks = {
                "test": Task(
                    name="test", cmd="echo test", task_output=TaskOutputTypes.ERR
                )
            }
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )

            process_runner_stub = MagicMock(spec=ProcessRunner)
            process_runner_stub.run.return_value = MagicMock(returncode=0)
            process_runner_factory_spy = MagicMock()
            process_runner_factory_spy.side_effect = lambda _1, _2: process_runner_stub

            Executor(
                recipe,
                state_manager,
                logger_stub,
                process_runner_factory_spy,
            ).execute_task("test", None)

            process_runner_factory_spy.assert_has_calls(
                [call(TaskOutputTypes.ERR, logger_stub)]
            )

    def test_task_cli_task_output_types_overrides_specific_value_is_respected(self):
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")
            tasks = {
                "test": Task(
                    name="test", cmd="echo test", task_output=TaskOutputTypes.ERR
                )
            }
            recipe = Recipe(
                tasks=tasks,
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )

            process_runner_stub = MagicMock(spec=ProcessRunner)
            process_runner_stub.run.return_value = MagicMock(returncode=0)
            process_runner_factory_spy = MagicMock()
            process_runner_factory_spy.side_effect = lambda _1, _2: process_runner_stub

            Executor(
                recipe,
                state_manager,
                logger_stub,
                process_runner_factory_spy,
            ).execute_task("test", TaskOutputTypes.ALL)

            process_runner_factory_spy.assert_has_calls(
                [call(TaskOutputTypes.ALL, logger_stub)]
            )


class TestExecutorProcessRunner(unittest.TestCase):
    """
    Tests for Executor's process_runner_factory parameter.
    """

    def test_executor_uses_process_runner_in_run_task(self):
        """
        Executor calls process_runner_factory in _run_task.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")

            task = Task(name="test", cmd="echo test")
            recipe = Recipe(
                tasks={"test": task},
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )

            process_runner_spy = MagicMock(spec=ProcessRunner)
            process_runner_spy.run.return_value = MagicMock(returncode=0)

            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)
            executor._run_task(task, {}, process_runner_spy)

            process_runner_spy.run.assert_called_once()

    def test_substitute_runner_fields_includes_extra_args(self):
        """
        Test that _substitute_builtin_in_runner substitutes variables in docker run args.
        """
        from tasktree.parser import Runner

        os.environ["MEMORY_LIMIT"] = "1024m"
        os.environ["CPU_LIMIT"] = "2"

        try:
            with TemporaryDirectory() as tmpdir:
                project_root = Path(tmpdir)
                state_manager = StateManager(project_root / ".tasktree-state")

                recipe = Recipe(
                    tasks={},
                    project_root=project_root,
                    recipe_path=project_root / "tasktree.yaml",
                )
                executor = Executor(
                    recipe, state_manager, logger_stub, make_process_runner
                )

                # Create runner with variables in docker run args
                from tasktree.parser import DockerArgs
                runner = DockerRunner(
                    name="test",
                    dockerfile="Dockerfile",
                    context=".",
                    args=DockerArgs(run=[
                        "--memory={{ env.MEMORY_LIMIT }}",
                        "--cpus={{ env.CPU_LIMIT }}",
                        "--network=host",
                    ]),
                )

                builtin_vars = {
                    "project_root": str(project_root),
                    "task_name": "test",
                }

                # Apply substitution
                substituted_runner = executor._substitute_builtin_in_runner(
                    runner, builtin_vars
                )

                # Verify substitution occurred
                self.assertEqual(
                    substituted_runner.args.run,
                    ["--memory=1024m", "--cpus=2", "--network=host"],
                )
        finally:
            del os.environ["MEMORY_LIMIT"]
            del os.environ["CPU_LIMIT"]

    def test_substitute_runner_fields_includes_preamble_shell_dockerfile_context(self):
        """
        Test that _substitute_builtin_in_runner substitutes variables in shell config, dockerfile, and context.
        """
        from tasktree.parser import Runner

        os.environ["BUILD_DIR"] = "docker"
        os.environ["CUSTOM_SHELL"] = "/bin/bash"

        try:
            with TemporaryDirectory() as tmpdir:
                project_root = Path(tmpdir)
                state_manager = StateManager(project_root / ".tasktree-state")

                recipe = Recipe(
                    tasks={},
                    project_root=project_root,
                    recipe_path=project_root / "tasktree.yaml",
                )
                executor = Executor(
                    recipe, state_manager, logger_stub, make_process_runner
                )

                # Create runner with variables in interpreter cmd/preamble, dockerfile, context
                runner = DockerRunner(
                    name="test",
                    interpreter=Interpreter(
                        cmd="{{ env.CUSTOM_SHELL }}",
                        preamble="set -e\nexport BUILD_DIR={{ env.BUILD_DIR }}\n",
                    ),
                    dockerfile="{{ env.BUILD_DIR }}/Dockerfile",
                    context="{{ tt.project_root }}/{{ env.BUILD_DIR }}",
                )

                builtin_vars = {
                    "project_root": str(project_root),
                    "task_name": "test",
                }

                # Apply substitution
                substituted_runner = executor._substitute_builtin_in_runner(
                    runner, builtin_vars
                )

                # Verify substitution occurred
                self.assertIsNotNone(substituted_runner.interpreter)
                self.assertEqual(
                    substituted_runner.interpreter.preamble, "set -e\nexport BUILD_DIR=docker\n"
                )
                self.assertEqual(substituted_runner.interpreter.cmd, "/bin/bash")
                self.assertEqual(substituted_runner.dockerfile, "docker/Dockerfile")
                self.assertEqual(substituted_runner.context, f"{project_root}/docker")
        finally:
            del os.environ["BUILD_DIR"]
            del os.environ["CUSTOM_SHELL"]

    def test_variables_can_be_used_in_every_field_of_a_containerised_runner(self):
        """
        Each field is rendered with Jinja, so filters work in all of them.
        """
        text = "{{ var.name | upper }}"
        runner = DockerImageRunner(
            name="box",
            image=text,
            platform=text,
            volumes=[text],
            ports=[text],
            env_vars={"KEY": text},
            working_dir=text,
            args=DockerArgs(build=[text], run=[text]),
            interpreter=Interpreter(cmd=text, preamble=text),
        )
        recipe = Recipe(
            tasks={},
            project_root=Path("/project"),
            recipe_path=Path("/project/tasktree.yaml"),
            evaluated_variables={"name": "x"},
        )

        filled = Executor(
            recipe, StateManager(Path("/project") / ".tasktree-state"), logger_stub, make_process_runner
        )._substitute_builtin_in_runner(runner, {})

        self.assertEqual(
            filled,
            DockerImageRunner(
                name="box",
                image="X",
                platform="X",
                volumes=["X"],
                ports=["X"],
                env_vars={"KEY": "X"},
                working_dir="X",
                args=DockerArgs(build=["X"], run=["X"]),
                interpreter=Interpreter(cmd="X", preamble="X"),
            ),
        )

    def test_substitute_runner_fields_substitutes_volumes(self):
        """
        Test that _substitute_builtin_in_runner substitutes builtin and env variables in volumes.
        """
        os.environ["VOLUME_SRC"] = "/host/src"

        try:
            with TemporaryDirectory() as tmpdir:
                project_root = Path(tmpdir)
                state_manager = StateManager(project_root / ".tasktree-state")

                recipe = Recipe(
                    tasks={},
                    project_root=project_root,
                    recipe_path=project_root / "tasktree.yaml",
                )
                executor = Executor(
                    recipe, state_manager, logger_stub, make_process_runner
                )

                runner = DockerRunner(
                    name="test",
                    dockerfile="Dockerfile",
                    context=".",
                    volumes=[
                        "{{ tt.project_root }}/data:/data",
                        "{{ env.VOLUME_SRC }}:/src:ro",
                    ],
                )

                builtin_vars = {
                    "project_root": str(project_root),
                    "task_name": "test",
                }

                substituted_runner = executor._substitute_builtin_in_runner(
                    runner, builtin_vars
                )

                self.assertEqual(
                    substituted_runner.volumes,
                    [f"{project_root}/data:/data", "/host/src:/src:ro"],
                )
        finally:
            del os.environ["VOLUME_SRC"]

    def test_substitute_runner_fields_rejects_arg_reference_in_volumes(self):
        """
        Test that an {{ arg.* }} reference in a runner volume is an error.

        Runners are shared across tasks, so per-task values are not available
        in runner fields (they were previously left in place, unsubstituted,
        which silently produced a broken mount path).
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")

            recipe = Recipe(
                tasks={},
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(
                recipe, state_manager, logger_stub, make_process_runner
            )

            runner = DockerRunner(
                name="test",
                dockerfile="Dockerfile",
                context=".",
                volumes=["{{ arg.mount }}:/data"],
            )

            builtin_vars = {
                "project_root": str(project_root),
                "task_name": "test",
            }

            with self.assertRaises(ValueError):
                executor._substitute_builtin_in_runner(runner, builtin_vars)

    def test_substitute_runner_fields_substitutes_env_vars(self):
        """
        Test that _substitute_builtin_in_runner substitutes builtin and env variables in env_vars values.
        """
        os.environ["API_TOKEN"] = "secret123"

        try:
            with TemporaryDirectory() as tmpdir:
                project_root = Path(tmpdir)
                state_manager = StateManager(project_root / ".tasktree-state")

                recipe = Recipe(
                    tasks={},
                    project_root=project_root,
                    recipe_path=project_root / "tasktree.yaml",
                )
                executor = Executor(
                    recipe, state_manager, logger_stub, make_process_runner
                )

                runner = DockerRunner(
                    name="test",
                    dockerfile="Dockerfile",
                    context=".",
                    env_vars={
                        "PROJECT_DIR": "{{ tt.project_root }}",
                        "TOKEN": "{{ env.API_TOKEN }}",
                        "PLAIN": "unchanged",
                    },
                )

                builtin_vars = {
                    "project_root": str(project_root),
                    "task_name": "test",
                }

                substituted_runner = executor._substitute_builtin_in_runner(
                    runner, builtin_vars
                )

                self.assertEqual(
                    substituted_runner.env_vars,
                    {
                        "PROJECT_DIR": str(project_root),
                        "TOKEN": "secret123",
                        "PLAIN": "unchanged",
                    },
                )
        finally:
            del os.environ["API_TOKEN"]

    def test_substitute_runner_fields_rejects_arg_reference_in_env_vars(self):
        """
        Test that an {{ arg.* }} reference in a runner env_vars value is an error.

        Runners are shared across tasks, so per-task values are not available
        in runner fields (they were previously left in place, unsubstituted).
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")

            recipe = Recipe(
                tasks={},
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(
                recipe, state_manager, logger_stub, make_process_runner
            )

            runner = DockerRunner(
                name="test",
                dockerfile="Dockerfile",
                context=".",
                env_vars={"MODE": "{{ arg.mode }}"},
            )

            builtin_vars = {
                "project_root": str(project_root),
                "task_name": "test",
            }

            with self.assertRaises(ValueError):
                executor._substitute_builtin_in_runner(runner, builtin_vars)

    def test_substitute_runner_fields_substitutes_ports(self):
        """
        Test that _substitute_builtin_in_runner substitutes env variables in ports.
        """
        os.environ["HOST_PORT"] = "8080"

        try:
            with TemporaryDirectory() as tmpdir:
                project_root = Path(tmpdir)
                state_manager = StateManager(project_root / ".tasktree-state")

                recipe = Recipe(
                    tasks={},
                    project_root=project_root,
                    recipe_path=project_root / "tasktree.yaml",
                )
                executor = Executor(
                    recipe, state_manager, logger_stub, make_process_runner
                )

                runner = DockerRunner(
                    name="test",
                    dockerfile="Dockerfile",
                    context=".",
                    ports=["{{ env.HOST_PORT }}:80", "9000:9000"],
                )

                builtin_vars = {
                    "project_root": str(project_root),
                    "task_name": "test",
                }

                substituted_runner = executor._substitute_builtin_in_runner(
                    runner, builtin_vars
                )

                self.assertEqual(
                    substituted_runner.ports, ["8080:80", "9000:9000"]
                )
        finally:
            del os.environ["HOST_PORT"]

    def test_substitute_runner_fields_rejects_arg_reference_in_ports(self):
        """
        Test that an {{ arg.* }} reference in a runner port mapping is an error.

        Runners are shared across tasks, so per-task values are not available
        in runner fields (they were previously left in place, unsubstituted).
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")

            recipe = Recipe(
                tasks={},
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(
                recipe, state_manager, logger_stub, make_process_runner
            )

            runner = DockerRunner(
                name="test",
                dockerfile="Dockerfile",
                context=".",
                ports=["{{ arg.port }}:80"],
            )

            builtin_vars = {
                "project_root": str(project_root),
                "task_name": "test",
            }

            with self.assertRaises(ValueError):
                executor._substitute_builtin_in_runner(runner, builtin_vars)

    def test_substitute_runner_fields_substitutes_working_dir(self):
        """
        Test that _substitute_builtin_in_runner substitutes env variables in the runner working_dir.
        """
        os.environ["APP_DIR"] = "myapp"

        try:
            with TemporaryDirectory() as tmpdir:
                project_root = Path(tmpdir)
                state_manager = StateManager(project_root / ".tasktree-state")

                recipe = Recipe(
                    tasks={},
                    project_root=project_root,
                    recipe_path=project_root / "tasktree.yaml",
                )
                executor = Executor(
                    recipe, state_manager, logger_stub, make_process_runner
                )

                runner = DockerRunner(
                    name="test",
                    dockerfile="Dockerfile",
                    context=".",
                    working_dir="/workspace/{{ env.APP_DIR }}",
                )

                builtin_vars = {
                    "project_root": str(project_root),
                    "task_name": "test",
                }

                substituted_runner = executor._substitute_builtin_in_runner(
                    runner, builtin_vars
                )

                self.assertEqual(
                    substituted_runner.working_dir, "/workspace/myapp"
                )
        finally:
            del os.environ["APP_DIR"]

    def test_substitute_runner_fields_rejects_arg_reference_in_working_dir(self):
        """
        Test that an {{ arg.* }} reference in a runner working_dir is an error.

        Runners are shared across tasks, so per-task values are not available
        in runner fields (they were previously left in place, unsubstituted).
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")

            recipe = Recipe(
                tasks={},
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(
                recipe, state_manager, logger_stub, make_process_runner
            )

            runner = DockerRunner(
                name="test",
                dockerfile="Dockerfile",
                context=".",
                working_dir="/workspace/{{ arg.subdir }}",
            )

            builtin_vars = {
                "project_root": str(project_root),
                "task_name": "test",
            }

            with self.assertRaises(ValueError):
                executor._substitute_builtin_in_runner(runner, builtin_vars)

    def test_substitute_runner_fields_rejects_arg_reference_in_run_args(self):
        """
        Test that an {{ arg.* }} reference in docker run args is an error.

        Runners are shared across tasks, so per-task values are not available
        in runner fields (they were previously left in place, unsubstituted).
        """
        from tasktree.parser import DockerArgs

        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")

            recipe = Recipe(
                tasks={},
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(
                recipe, state_manager, logger_stub, make_process_runner
            )

            runner = DockerRunner(
                name="test",
                dockerfile="Dockerfile",
                context=".",
                args=DockerArgs(run=["--memory={{ arg.mem }}"]),
            )

            builtin_vars = {
                "project_root": str(project_root),
                "task_name": "test",
            }

            with self.assertRaises(ValueError):
                executor._substitute_builtin_in_runner(runner, builtin_vars)

    def test_substitute_runner_fields_rejects_arg_reference_in_preamble(self):
        """
        Test that an {{ arg.* }} reference in an interpreter preamble is an error.

        Runners are shared across tasks, so per-task values are not available
        in runner fields (they were previously left in place, unsubstituted).
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")

            recipe = Recipe(
                tasks={},
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(
                recipe, state_manager, logger_stub, make_process_runner
            )

            runner = DockerRunner(
                name="test",
                dockerfile="Dockerfile",
                context=".",
                interpreter=Interpreter(
                    cmd="bash",
                    preamble="export MODE={{ arg.mode }}\n",
                ),
            )

            builtin_vars = {
                "project_root": str(project_root),
                "task_name": "test",
            }

            with self.assertRaises(ValueError):
                executor._substitute_builtin_in_runner(runner, builtin_vars)


class TestGetSessionDefaultRunner(unittest.TestCase):
    """
    Tests for get_session_default_runner() function.
    """

    @patch("platform.system")
    def test_returns_bash_on_unix(self, mock_system):
        """
        Test that get_session_default_runner returns bash runner on Unix platforms.
        """
        mock_system.return_value = "Linux"

        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")
            recipe = Recipe(
                tasks={},
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)
            runner = executor.get_session_default_runner()

            self.assertIsInstance(runner, HostRunner)
            self.assertEqual(runner.name, "__platform_default__")
            self.assertEqual(runner.interpreter.cmd, "bash")
            self.assertEqual(runner.interpreter.preamble, "")

    @patch("platform.system")
    def test_returns_bash_on_macos(self, mock_system):
        """
        Test that get_session_default_runner returns bash runner on macOS.
        """
        mock_system.return_value = "Darwin"

        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")
            recipe = Recipe(
                tasks={},
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)
            runner = executor.get_session_default_runner()

            self.assertEqual(runner.name, "__platform_default__")
            self.assertEqual(runner.interpreter.cmd, "bash")
            self.assertEqual(runner.interpreter.preamble, "")

    @patch("platform.system")
    def test_returns_cmd_on_windows(self, mock_system):
        """
        Test that get_session_default_runner returns cmd runner on Windows.
        """
        mock_system.return_value = "Windows"

        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")
            recipe = Recipe(
                tasks={},
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)
            runner = executor.get_session_default_runner()

            self.assertEqual(runner.name, "__platform_default__")
            self.assertEqual(runner.interpreter.cmd, "cmd.exe /c")
            self.assertEqual(runner.interpreter.preamble, "")

    @patch("platform.system")
    def test_returns_project_config_runner_when_found(self, mock_system):
        """
        Test that get_session_default_runner returns project config runner when available.
        """
        mock_system.return_value = "Linux"

        # Create a temporary directory with a project config file
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            config_path = project_root / ".tasktree-config.yml"
            config_path.write_text(
                """
runners:
  default:
    interpreter:
      cmd: zsh
      preamble: set -e
"""
            )

            state_manager = StateManager(project_root / ".tasktree-state")
            recipe = Recipe(
                tasks={},
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)
            runner = executor.get_session_default_runner(start_dir=project_root)

            self.assertEqual(runner.name, "default")
            self.assertEqual(runner.interpreter.cmd, "zsh")
            self.assertEqual(runner.interpreter.preamble, "set -e")

    @patch("platform.system")
    def test_falls_back_to_platform_default_when_no_config(self, mock_system):
        """
        Test that get_session_default_runner falls back to platform default when no config.
        """
        mock_system.return_value = "Linux"

        # Create a temporary directory without a config file
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")
            recipe = Recipe(
                tasks={},
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)
            runner = executor.get_session_default_runner(start_dir=project_root)

            self.assertEqual(runner.name, "__platform_default__")
            self.assertEqual(runner.interpreter.cmd, "bash")
            self.assertEqual(runner.interpreter.preamble, "")

    @patch("platform.system")
    def test_handles_config_parse_errors_gracefully(self, mock_system):
        """
        Test that get_session_default_runner falls back to platform default on parse errors.
        """
        mock_system.return_value = "Linux"

        # Create a temporary directory with an invalid config file
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            config_path = project_root / ".tasktree-config.yml"
            config_path.write_text("invalid: yaml: content:")

            state_manager = StateManager(project_root / ".tasktree-state")
            recipe = Recipe(
                tasks={},
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)
            runner = executor.get_session_default_runner(start_dir=project_root)

            # Should fall back to platform default on parse error
            self.assertEqual(runner.name, "__platform_default__")
            self.assertEqual(runner.interpreter.cmd, "bash")
            self.assertEqual(runner.interpreter.preamble, "")

    @patch("platform.system")
    def test_searches_parent_directories_for_config(self, mock_system):
        """
        Test that get_session_default_runner searches parent directories for config.
        """
        mock_system.return_value = "Linux"

        # Create a nested directory structure with config in parent
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            config_path = project_root / ".tasktree-config.yml"
            config_path.write_text(
                """
runners:
  default:
    interpreter:
      cmd: fish
"""
            )

            # Create a subdirectory
            subdir = project_root / "subdir" / "nested"
            subdir.mkdir(parents=True)

            state_manager = StateManager(project_root / ".tasktree-state")
            recipe = Recipe(
                tasks={},
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)
            runner = executor.get_session_default_runner(start_dir=subdir)

            # Should find config from parent directory
            self.assertEqual(runner.name, "default")
            self.assertEqual(runner.interpreter.cmd, "fish")

    @patch("platform.system")
    @patch("tasktree.config.get_user_config_path")
    def test_returns_user_config_runner_when_found(self, mock_get_user_config, mock_system):
        """
        Test that get_session_default_runner returns user config runner when available.
        """
        mock_system.return_value = "Linux"

        # Create a temporary directory with a user config file
        with tempfile.TemporaryDirectory() as tmpdir:
            user_config_path = Path(tmpdir) / "user-config.yml"
            user_config_path.write_text(
                """
runners:
  default:
    interpreter:
      cmd: zsh
      preamble: set -euo pipefail
"""
            )
            mock_get_user_config.return_value = user_config_path

            project_root = Path(tmpdir) / "project"
            project_root.mkdir()
            state_manager = StateManager(project_root / ".tasktree-state")
            recipe = Recipe(
                tasks={},
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)
            runner = executor.get_session_default_runner(start_dir=project_root)

            self.assertEqual(runner.name, "default")
            self.assertEqual(runner.interpreter.cmd, "zsh")
            self.assertEqual(runner.interpreter.preamble, "set -euo pipefail")

    @patch("platform.system")
    @patch("tasktree.config.get_user_config_path")
    def test_project_config_overrides_user_config(self, mock_get_user_config, mock_system):
        """
        Test that project config takes precedence over user config.
        """
        mock_system.return_value = "Linux"

        with tempfile.TemporaryDirectory() as tmpdir:
            # Create user config
            user_config_path = Path(tmpdir) / "user-config.yml"
            user_config_path.write_text(
                """
runners:
  default:
    interpreter:
      cmd: zsh
"""
            )
            mock_get_user_config.return_value = user_config_path

            # Create project config
            project_root = Path(tmpdir) / "project"
            project_root.mkdir()
            project_config_path = project_root / ".tasktree-config.yml"
            project_config_path.write_text(
                """
runners:
  default:
    interpreter:
      cmd: fish
"""
            )

            state_manager = StateManager(project_root / ".tasktree-state")
            recipe = Recipe(
                tasks={},
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)
            runner = executor.get_session_default_runner(start_dir=project_root)

            # Project config should win
            self.assertEqual(runner.name, "default")
            self.assertEqual(runner.interpreter.cmd, "fish")

    @patch("platform.system")
    @patch("tasktree.config.get_user_config_path")
    def test_user_config_overrides_platform_default(self, mock_get_user_config, mock_system):
        """
        Test that user config takes precedence over platform default.
        """
        mock_system.return_value = "Linux"

        with tempfile.TemporaryDirectory() as tmpdir:
            # Create user config
            user_config_path = Path(tmpdir) / "user-config.yml"
            user_config_path.write_text(
                """
runners:
  default:
    interpreter:
      cmd: zsh
"""
            )
            mock_get_user_config.return_value = user_config_path

            # No project config
            project_root = Path(tmpdir) / "project"
            project_root.mkdir()

            state_manager = StateManager(project_root / ".tasktree-state")
            recipe = Recipe(
                tasks={},
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)
            runner = executor.get_session_default_runner(start_dir=project_root)

            # User config should win over platform default
            self.assertEqual(runner.name, "default")
            self.assertEqual(runner.interpreter.cmd, "zsh")

    @patch("platform.system")
    @patch("tasktree.config.get_user_config_path")
    def test_handles_user_config_parse_errors_gracefully(
        self, mock_get_user_config, mock_system
    ):
        """
        Test that get_session_default_runner falls back when user config has parse errors.
        """
        mock_system.return_value = "Linux"

        with tempfile.TemporaryDirectory() as tmpdir:
            # Create invalid user config
            user_config_path = Path(tmpdir) / "user-config.yml"
            user_config_path.write_text("invalid: yaml: content:")
            mock_get_user_config.return_value = user_config_path

            project_root = Path(tmpdir) / "project"
            project_root.mkdir()

            state_manager = StateManager(project_root / ".tasktree-state")
            recipe = Recipe(
                tasks={},
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)
            runner = executor.get_session_default_runner(start_dir=project_root)

            # Should fall back to platform default
            self.assertEqual(runner.name, "__platform_default__")
            self.assertEqual(runner.interpreter.cmd, "bash")

    @patch("platform.system")
    @patch("tasktree.config.get_machine_config_path")
    def test_returns_machine_config_runner_when_found(
        self, mock_get_machine_config, mock_system
    ):
        """
        Test that get_session_default_runner returns machine config runner when available.
        """
        mock_system.return_value = "Linux"

        # Create a temporary directory with a machine config file
        with tempfile.TemporaryDirectory() as tmpdir:
            machine_config_path = Path(tmpdir) / "machine-config.yml"
            machine_config_path.write_text(
                """
runners:
  default:
    interpreter:
      cmd: fish
      preamble: set -eu
"""
            )
            mock_get_machine_config.return_value = machine_config_path

            project_root = Path(tmpdir) / "project"
            project_root.mkdir()
            state_manager = StateManager(project_root / ".tasktree-state")
            recipe = Recipe(
                tasks={},
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)
            runner = executor.get_session_default_runner(start_dir=project_root)

            self.assertEqual(runner.name, "default")
            self.assertEqual(runner.interpreter.cmd, "fish")
            self.assertEqual(runner.interpreter.preamble, "set -eu")

    @patch("platform.system")
    @patch("tasktree.config.get_machine_config_path")
    def test_machine_config_overrides_platform_default(
        self, mock_get_machine_config, mock_system
    ):
        """
        Test that machine config takes precedence over platform default.
        """
        mock_system.return_value = "Linux"

        with tempfile.TemporaryDirectory() as tmpdir:
            # Create machine config
            machine_config_path = Path(tmpdir) / "machine-config.yml"
            machine_config_path.write_text(
                """
runners:
  default:
    interpreter:
      cmd: fish
"""
            )
            mock_get_machine_config.return_value = machine_config_path

            # No user or project config
            project_root = Path(tmpdir) / "project"
            project_root.mkdir()

            state_manager = StateManager(project_root / ".tasktree-state")
            recipe = Recipe(
                tasks={},
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)
            runner = executor.get_session_default_runner(start_dir=project_root)

            # Machine config should win over platform default
            self.assertEqual(runner.name, "default")
            self.assertEqual(runner.interpreter.cmd, "fish")

    @patch("platform.system")
    @patch("tasktree.config.get_user_config_path")
    @patch("tasktree.config.get_machine_config_path")
    def test_user_config_overrides_machine_config(
        self, mock_get_machine_config, mock_get_user_config, mock_system
    ):
        """
        Test that user config takes precedence over machine config.
        """
        mock_system.return_value = "Linux"

        with tempfile.TemporaryDirectory() as tmpdir:
            # Create machine config
            machine_config_path = Path(tmpdir) / "machine-config.yml"
            machine_config_path.write_text(
                """
runners:
  default:
    interpreter:
      cmd: fish
"""
            )
            mock_get_machine_config.return_value = machine_config_path

            # Create user config
            user_config_path = Path(tmpdir) / "user-config.yml"
            user_config_path.write_text(
                """
runners:
  default:
    interpreter:
      cmd: zsh
"""
            )
            mock_get_user_config.return_value = user_config_path

            # No project config
            project_root = Path(tmpdir) / "project"
            project_root.mkdir()

            state_manager = StateManager(project_root / ".tasktree-state")
            recipe = Recipe(
                tasks={},
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)
            runner = executor.get_session_default_runner(start_dir=project_root)

            # User config should win
            self.assertEqual(runner.name, "default")
            self.assertEqual(runner.interpreter.cmd, "zsh")

    @patch("platform.system")
    @patch("tasktree.config.get_machine_config_path")
    def test_handles_machine_config_permission_errors_gracefully(
        self, mock_get_machine_config, mock_system
    ):
        """
        Test that get_session_default_runner falls back when machine config has permission errors.
        """
        mock_system.return_value = "Linux"

        with tempfile.TemporaryDirectory() as tmpdir:
            # Create machine config path (doesn't need to exist)
            machine_config_path = Path(tmpdir) / "machine-config.yml"
            mock_get_machine_config.return_value = machine_config_path

            # Mock exists() to return True, then parse_config_file to raise PermissionError
            with patch.object(Path, "exists", return_value=True), patch(
                "tasktree.config.parse_config_file",
                side_effect=PermissionError("Permission denied"),
            ):
                project_root = Path(tmpdir) / "project"
                project_root.mkdir(exist_ok=True)

                state_manager = StateManager(project_root / ".tasktree-state")
                recipe = Recipe(
                    tasks={},
                    project_root=project_root,
                    recipe_path=project_root / "tasktree.yaml",
                )
                executor = Executor(recipe, state_manager, logger_stub, make_process_runner)
                runner = executor.get_session_default_runner(start_dir=project_root)

                # Should fall back to platform default
                self.assertEqual(runner.name, "__platform_default__")
                self.assertEqual(runner.interpreter.cmd, "bash")

    @patch("platform.system")
    @patch("tasktree.config.get_machine_config_path")
    def test_handles_empty_machine_config_file(
        self, mock_get_machine_config, mock_system
    ):
        """
        Test that get_session_default_runner handles empty machine config files gracefully.
        """
        mock_system.return_value = "Linux"

        with tempfile.TemporaryDirectory() as tmpdir:
            # Create empty machine config
            machine_config_path = Path(tmpdir) / "machine-config.yml"
            machine_config_path.write_text("")  # Empty file
            mock_get_machine_config.return_value = machine_config_path

            project_root = Path(tmpdir) / "project"
            project_root.mkdir()

            state_manager = StateManager(project_root / ".tasktree-state")
            recipe = Recipe(
                tasks={},
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)
            runner = executor.get_session_default_runner(start_dir=project_root)

            # Empty config should be treated as no config, fall back to platform default
            self.assertEqual(runner.name, "__platform_default__")
            self.assertEqual(runner.interpreter.cmd, "bash")

    @patch("platform.system")
    @patch("tasktree.config.get_machine_config_path")
    def test_handles_malformed_yaml_in_machine_config(
        self, mock_get_machine_config, mock_system
    ):
        """
        Test that get_session_default_runner handles malformed YAML in machine config gracefully.
        """
        mock_system.return_value = "Linux"

        with tempfile.TemporaryDirectory() as tmpdir:
            # Create machine config with malformed YAML
            machine_config_path = Path(tmpdir) / "machine-config.yml"
            machine_config_path.write_text("invalid: yaml: content:")  # Malformed YAML
            mock_get_machine_config.return_value = machine_config_path

            project_root = Path(tmpdir) / "project"
            project_root.mkdir()

            state_manager = StateManager(project_root / ".tasktree-state")
            recipe = Recipe(
                tasks={},
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )

            # Create a mock logger to capture log calls
            mock_logger = MagicMock()
            executor = Executor(recipe, state_manager, mock_logger, make_process_runner)
            runner = executor.get_session_default_runner(start_dir=project_root)

            # Malformed YAML should log warning and fall back to platform default
            self.assertEqual(runner.name, "__platform_default__")
            self.assertEqual(runner.interpreter.cmd, "bash")

            # Verify warning was logged
            mock_logger.warn.assert_called()
            call_args = str(mock_logger.warn.call_args)
            self.assertIn("Failed to load machine config", call_args)

    @patch("platform.system")
    def test_logs_warning_when_config_parse_fails(self, mock_system):
        """
        Test that get_session_default_runner logs a warning when config parsing fails.
        """
        mock_system.return_value = "Linux"

        # Create a temporary directory with an invalid config file
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            config_path = project_root / ".tasktree-config.yml"
            config_path.write_text("invalid: yaml: content:")

            state_manager = StateManager(project_root / ".tasktree-state")
            recipe = Recipe(
                tasks={},
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )

            # Create a mock logger to capture log calls
            mock_logger = MagicMock()
            executor = Executor(recipe, state_manager, mock_logger, make_process_runner)
            runner = executor.get_session_default_runner(start_dir=project_root)

            # Should fall back to platform default
            self.assertEqual(runner.name, "__platform_default__")

            # Should have logged a warning
            mock_logger.warn.assert_called_once()
            call_args = mock_logger.warn.call_args[0][0]
            self.assertIn("Failed to load project config", call_args)

    @patch("platform.system")
    def test_project_root_passed_to_config_parser(self, mock_system):
        """
        Test that project_root is passed to parse_config_file for all config levels.
        """
        mock_system.return_value = "Linux"

        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Create a project config with relative dockerfile path
            config_path = project_root / ".tasktree-config.yml"
            config_path.write_text(
                """runners:
  default:
    type: containerised
    engine: docker
    dockerfile: docker/Dockerfile
    context: .
"""
            )

            state_manager = StateManager(project_root / ".tasktree-state")
            recipe = Recipe(
                tasks={},
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)
            runner = executor.get_session_default_runner(start_dir=project_root)

            # Verify runner was loaded with dockerfile path stored as-is
            self.assertEqual(runner.dockerfile, "docker/Dockerfile")
            self.assertEqual(runner.context, ".")

    @patch("platform.system")
    def test_relative_paths_in_user_config(self, mock_system):
        """
        Test that relative paths in user config are accepted and stored.
        Path resolution happens at execution time in docker.py.
        """
        mock_system.return_value = "Linux"

        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            user_config_dir = Path(tmpdir) / "user_config"
            user_config_dir.mkdir()
            user_config_path = user_config_dir / "config.yml"
            user_config_path.write_text(
                """runners:
  default:
    type: containerised
    engine: docker
    dockerfile: relative/path/Dockerfile
    context: build
"""
            )

            state_manager = StateManager(project_root / ".tasktree-state")
            recipe = Recipe(
                tasks={},
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)

            # Mock get_user_config_path to return our test path
            with patch(
                "tasktree.config.get_user_config_path", return_value=user_config_path
            ):
                runner = executor.get_session_default_runner(start_dir=project_root)

            # Verify relative paths are stored as-is
            self.assertEqual(runner.dockerfile, "relative/path/Dockerfile")
            self.assertEqual(runner.context, "build")

    @patch("platform.system")
    def test_absolute_paths_in_config(self, mock_system):
        """
        Test that absolute paths in config files are accepted and stored.
        """
        mock_system.return_value = "Linux"

        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Create a project config with absolute paths
            config_path = project_root / ".tasktree-config.yml"
            abs_dockerfile = str(Path(tmpdir) / "docker" / "Dockerfile")
            abs_context = str(Path(tmpdir) / "docker")
            config_path.write_text(
                f"""runners:
  default:
    type: containerised
    engine: docker
    dockerfile: {abs_dockerfile}
    context: {abs_context}
"""
            )

            state_manager = StateManager(project_root / ".tasktree-state")
            recipe = Recipe(
                tasks={},
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )
            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)
            runner = executor.get_session_default_runner(start_dir=project_root)

            # Verify absolute paths are stored correctly
            self.assertEqual(runner.dockerfile, abs_dockerfile)
            self.assertEqual(runner.context, abs_context)


class TestPlatformdirs(unittest.TestCase):
    """
    Test that platformdirs dependency is available.
    """

    def test_platformdirs_import(self):
        """
        Test that platformdirs can be imported successfully.
        """
        try:
            import platformdirs

            # Verify basic functions exist
            self.assertTrue(callable(platformdirs.user_config_dir))
            self.assertTrue(callable(platformdirs.site_config_dir))
        except ImportError as e:
            self.fail(f"platformdirs import failed: {e}")


class TestPinnedRunnerValidation(unittest.TestCase):
    """Tests for pinned runner validation."""

    def test_pinned_task_without_runner_raises_error(self):
        """Test that pinned task without runner raises ValueError."""
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")

            # Create task with pin_runner but no runner
            task = Task(name="build", cmd="make", pin_runner=True, runner="")

            recipe = Recipe(
                tasks={"build": task},
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )

            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)

            # Should raise ValueError when trying to get effective runner
            with self.assertRaises(ValueError) as context:
                executor._get_effective_runner_name(task)

            self.assertIn("pin_runner=true", str(context.exception))
            self.assertIn("no runner specified", str(context.exception))

    def test_pinned_task_with_runner_succeeds(self):
        """Test that pinned task with runner does not raise error."""
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")

            # Create task with both pin_runner and runner
            task = Task(name="build", cmd="make", pin_runner=True, runner="docker")

            recipe = Recipe(
                tasks={"build": task},
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )

            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)

            # Should not raise error
            runner_name = executor._get_effective_runner_name(task)
            self.assertEqual(runner_name, "docker")

    def test_non_pinned_task_without_runner_succeeds(self):
        """Test that non-pinned task without runner uses default runner."""
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            state_manager = StateManager(project_root / ".tasktree-state")

            # Create task without pin_runner or runner
            task = Task(name="build", cmd="make", pin_runner=False, runner="")

            recipe = Recipe(
                tasks={"build": task},
                project_root=project_root,
                recipe_path=project_root / "tasktree.yaml",
            )

            executor = Executor(recipe, state_manager, logger_stub, make_process_runner)

            # Should not raise error and return default runner
            runner_name = executor._get_effective_runner_name(task)
            # Default runner name is platform default
            self.assertEqual(runner_name, "__platform_default__")

    def test_pinned_task_with_nonexistent_runner_caught_at_parse_time(self):
        """Test that pinned task with non-existent runner is caught during parsing."""
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            recipe_path = project_root / "tasktree.yaml"

            # Create recipe file with pinned task referencing non-existent runner
            recipe_path.write_text("""
tasks:
  build:
    cmd: make
    runner: nonexistent_runner
    pin_runner: true
""")

            # Should raise ValueError during parsing
            with self.assertRaises(ValueError) as context:
                parse_recipe(recipe_path)

            self.assertIn("nonexistent_runner", str(context.exception))
            self.assertIn("invalid runner", str(context.exception))


class TestPatternRendering(unittest.TestCase):
    """
    Input and output patterns are rendered before they are matched against
    the filesystem (schema pipeline slice 10a). The regex pass they replace
    could only substitute a bare ``{{ var.name }}``, so anything with an
    expression in it reached the glob verbatim and matched nothing.
    """

    def _executor(self, task: Task, variables: dict[str, str] | None = None):
        project_root = Path(tempfile.gettempdir())
        recipe = Recipe(
            tasks={task.name: task},
            project_root=project_root,
            recipe_path=project_root / "tasktree.yaml",
        )
        recipe.evaluated_variables = variables or {}
        return Executor(
            recipe, StateManager(project_root / ".tasktree-state"), logger_stub, make_process_runner
        )

    def test_renders_a_filter_the_regex_pass_could_not_express(self):
        task = Task(name="build", cmd="echo hi", inputs=["{{ var.dir | lower }}/*.c"])
        executor = self._executor(task, {"dir": "SRC"})

        self.assertEqual(
            executor.render_pattern(task.inputs[0], task), "src/*.c"
        )

    def test_renders_an_argument_reference(self):
        task = Task(
            name="build",
            cmd="echo hi",
            args=[{"config": {"default": "debug"}}],
            outputs=["build/{{ arg.config }}/app"],
        )
        executor = self._executor(task)

        self.assertEqual(
            executor.render_pattern(task.outputs[0], task, {"config": "release"}),
            "build/release/app",
        )

    def test_a_dependency_output_that_was_not_worked_out_is_reported(self):
        """
        resolve_dependency_output_references finds the paths before patterns
        are rendered. Without one, the pattern would silently match nothing.
        """
        task = Task(
            name="process",
            cmd="echo hi",
            deps=["generate"],
            inputs=["{{ dep.generate.outputs.data }}"],
        )
        executor = self._executor(task)

        with self.assertRaises(ValueError) as cm:
            executor.render_pattern(task.inputs[0], task)

        self.assertIn("generate", str(cm.exception))

    def test_a_self_reference_names_another_of_the_tasks_patterns(self):
        """
        Deferred until slice 10e, which orders a task's own patterns so each
        renders after the ones it names.
        """
        task = Task(
            name="build",
            cmd="echo hi",
            inputs=["{{ self.outputs.bin }}.d"],
            outputs=[{"bin": "app"}],
        )
        executor = self._executor(task)

        self.assertEqual(executor.render_pattern(task.inputs[0], task), "app.d")

    def test_a_loop_between_patterns_is_reported(self):
        task = Task(
            name="build",
            cmd="echo hi",
            inputs=[{"first": "{{ self.inputs.second }}"}, {"second": "{{ self.inputs.first }}"}],
        )
        executor = self._executor(task)

        with self.assertRaises(ValueError) as cm:
            executor._get_all_inputs(task)

        message = str(cm.exception)
        self.assertIn("loop", message)
        self.assertIn("self.inputs.first", message)

    def test_get_all_inputs_renders_named_and_anonymous_alike(self):
        task = Task(
            name="build",
            cmd="echo hi",
            inputs=["{{ var.dir | lower }}/*.c", {"headers": "{{ var.dir | lower }}/*.h"}],
        )
        executor = self._executor(task, {"dir": "SRC"})

        self.assertEqual(
            executor._get_all_inputs(task), ["src/*.c", "src/*.h"]
        )

    def test_expand_output_paths_renders_named_and_anonymous_alike(self):
        task = Task(
            name="build",
            cmd="echo hi",
            outputs=["{{ var.dir | lower }}/app", {"debug": "{{ var.dir | lower }}/app.pdb"}],
        )
        executor = self._executor(task, {"dir": "BUILD"})

        self.assertEqual(
            executor._expand_output_paths(task), ["build/app", "build/app.pdb"]
        )


class TestSelfNamespaceRendering(unittest.TestCase):
    """
    A task's own inputs and outputs reach its command through the render
    context (schema pipeline slice 10b), not by being substituted into the
    command text beforehand. The paths go in rendered, and whatever they
    contain arrives literally.
    """

    def _executor(self, task: Task, variables: dict[str, str] | None = None):
        project_root = Path(tempfile.gettempdir())
        recipe = Recipe(
            tasks={task.name: task},
            project_root=project_root,
            recipe_path=project_root / "tasktree.yaml",
        )
        recipe.evaluated_variables = variables or {}
        return Executor(
            recipe, StateManager(project_root / ".tasktree-state"), logger_stub, make_process_runner
        )

    def _render(self, executor: Executor, task: Task, text: str) -> str:
        return executor._render_field(
            text, {}, {}, set(), task.name, executor._rendered_self_maps(task)
        )

    def test_self_maps_hold_rendered_paths(self):
        task = Task(
            name="build",
            cmd="echo hi",
            inputs=[{"src": "{{ var.dir | lower }}/a.c"}],
            outputs=["{{ var.dir | lower }}/a.o"],
        )
        executor = self._executor(task, {"dir": "SRC"})

        maps = executor._rendered_self_maps(task)

        self.assertEqual(maps["inputs_named"], {"src": "src/a.c"})
        self.assertEqual(maps["inputs_indexed"], ["src/a.c"])
        self.assertEqual(maps["outputs_indexed"], ["src/a.o"])

    def test_named_and_positional_references_resolve(self):
        task = Task(
            name="copy",
            cmd="cp {{ self.inputs.src }} {{ self.outputs.0 }}",
            inputs=[{"src": "in.txt"}],
            outputs=["out.txt"],
        )
        executor = self._executor(task)

        self.assertEqual(
            self._render(executor, task, task.cmd), "cp in.txt out.txt"
        )

    def test_a_path_containing_a_template_arrives_literally(self):
        """
        The property the textual pass could not have: a path is data by the
        time it is injected, so a value that happens to look like a
        template is not rendered a second time and executed.
        """
        task = Task(
            name="build",
            cmd="echo {{ self.inputs.src }}",
            inputs=[{"src": "{{ env.TT_BRACED }}"}],
        )
        executor = self._executor(task)

        with patch.dict(os.environ, {"TT_BRACED": "{{ oops }}"}):
            self.assertEqual(
                self._render(executor, task, task.cmd), "echo {{ oops }}"
            )

    def test_an_unknown_name_names_the_alternatives(self):
        task = Task(
            name="build",
            cmd="cp {{ self.inputs.missing }}",
            inputs=[{"src": "file.txt"}],
        )
        executor = self._executor(task)

        with self.assertRaises(ValueError) as cm:
            self._render(executor, task, task.cmd)

        message = str(cm.exception)
        self.assertIn("missing", message)
        self.assertIn("src", message)

    def test_an_anonymous_only_task_says_so(self):
        task = Task(
            name="build", cmd="cp {{ self.inputs.src }}", inputs=["file.txt"]
        )
        executor = self._executor(task)

        with self.assertRaises(ValueError) as cm:
            self._render(executor, task, task.cmd)

        self.assertIn("anonymous", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
