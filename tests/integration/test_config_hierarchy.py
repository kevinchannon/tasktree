"""Integration tests for configuration file hierarchy.

Tests the full 7-level configuration hierarchy:
1. CLI --runner flag
2. Task's runner field
3. Recipe's default_runner
4. Project config (.tasktree-config.yml)
5. User config
6. Machine config
7. Platform default
"""

import os
import re
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from typer.testing import CliRunner

from tasktree.cli import app
from fixture_utils import copy_fixture_files


def _make_runner_config(preamble: str) -> str:
    """Return a minimal runner config YAML for the current platform."""
    if sys.platform == "win32":
        return f"runners:\n  default:\n    interpreter:\n      cmd: cmd.exe /c\n      ext: .bat\n      preamble: echo {preamble}\n"
    return f'runners:\n  default:\n    interpreter:\n      cmd: bash\n      preamble: echo "{preamble}"\n'


def strip_ansi_codes(text: str) -> str:
    """Remove ANSI escape sequences from text."""
    ansi_escape = re.compile(r"\x1b\[[0-9;]*m")
    return ansi_escape.sub("", text)


class TestConfigHierarchy(unittest.TestCase):
    """Test configuration file hierarchy and precedence."""

    def setUp(self):
        """Set up test fixtures."""
        self.runner = CliRunner()
        self.env = {"NO_COLOR": "1"}

    def test_project_config_overrides_platform_default(self):
        """Test that project config (.tasktree-config.yml) overrides platform default."""
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Create project config
            config_file = project_root / ".tasktree-config.yml"
            config_file.write_text(_make_runner_config("PROJECT CONFIG"))

            copy_fixture_files("config_hierarchy_project_overrides_platform", project_root)

            # Run task and verify project config was used
            original_cwd = os.getcwd()
            try:
                os.chdir(project_root)
                result = self.runner.invoke(app, ["test"], env=self.env)
                output = strip_ansi_codes(result.stdout)
            finally:
                os.chdir(original_cwd)

            # Should see the project config preamble
            self.assertIn("PROJECT CONFIG", output)
            self.assertEqual(result.exit_code, 0)

    def test_recipe_default_runner_overrides_project_config(self):
        """Test that recipe default runner overrides project config."""
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Create project config with one preamble
            config_file = project_root / ".tasktree-config.yml"
            config_file.write_text(_make_runner_config("PROJECT CONFIG"))

            copy_fixture_files("config_hierarchy_recipe_default_overrides_project", project_root)

            original_cwd = os.getcwd()
            try:
                os.chdir(project_root)
                result = self.runner.invoke(app, ["test"], env=self.env)
                output = strip_ansi_codes(result.stdout)

                # Should see recipe default, not project config
                self.assertIn("RECIPE DEFAULT", output)
                self.assertNotIn("PROJECT CONFIG", output)
                self.assertEqual(result.exit_code, 0)
            finally:
                os.chdir(original_cwd)

    def test_task_runner_overrides_all_configs(self):
        """Test that task's runner field overrides all config levels."""
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Create project config
            config_file = project_root / ".tasktree-config.yml"
            config_file.write_text(_make_runner_config("PROJECT CONFIG"))

            copy_fixture_files("config_hierarchy_task_run_in_overrides_all", project_root)

            original_cwd = os.getcwd()
            try:
                os.chdir(project_root)
                result = self.runner.invoke(app, ["test"], env=self.env)
                output = strip_ansi_codes(result.stdout)

                # Should see task-specific runner only
            finally:
                os.chdir(original_cwd)
            self.assertIn("TASK SPECIFIC", output)
            self.assertNotIn("RECIPE DEFAULT", output)
            self.assertNotIn("PROJECT CONFIG", output)
            self.assertEqual(result.exit_code, 0)

    def test_cli_runner_flag_overrides_everything(self):
        """Test that CLI --runner flag overrides all other runner sources (highest precedence)."""
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Create project config
            config_file = project_root / ".tasktree-config.yml"
            config_file.write_text(_make_runner_config("PROJECT CONFIG"))

            copy_fixture_files("config_hierarchy_cli_runner_overrides_everything", project_root)

            original_cwd = os.getcwd()
            try:
                os.chdir(project_root)
                # Use CLI --runner flag to override everything
                result = self.runner.invoke(app, ["--runner", "cli-override", "test"], env=self.env)
                output = strip_ansi_codes(result.stdout)

                # Should see CLI override only
                self.assertIn("CLI OVERRIDE", output)
                self.assertNotIn("TASK SPECIFIC", output)
                self.assertNotIn("RECIPE DEFAULT", output)
                self.assertNotIn("PROJECT CONFIG", output)
                self.assertEqual(result.exit_code, 0)
            finally:
                os.chdir(original_cwd)

    def test_empty_project_config_falls_back_to_platform_default(self):
        """Test that empty project config falls back to platform default."""
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Create empty project config
            config_file = project_root / ".tasktree-config.yml"
            config_file.write_text("")

            copy_fixture_files("config_hierarchy_simple_task", project_root)

            # Should not crash, should use platform default
            original_cwd = os.getcwd()
            try:
                os.chdir(project_root)
                result = self.runner.invoke(app, ["test"], env=self.env)
                output = strip_ansi_codes(result.stdout)

                self.assertIn("Hello", output)
                self.assertEqual(result.exit_code, 0)
            finally:
                os.chdir(original_cwd)

    @patch("tasktree.config.get_user_config_path")
    def test_user_config_overrides_platform_default(self, mock_user_config):
        """Test that user config overrides platform default."""
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            user_config_dir = Path(tmpdir) / "user_config"
            user_config_dir.mkdir()

            # Create user config
            user_config_file = user_config_dir / "config.yml"
            user_config_file.write_text(_make_runner_config("USER CONFIG"))
            mock_user_config.return_value = user_config_file

            copy_fixture_files("config_hierarchy_simple_task", project_root)

            original_cwd = os.getcwd()
            try:
                os.chdir(project_root)
                result = self.runner.invoke(app, ["test"], env=self.env)
                output = strip_ansi_codes(result.stdout)

                # Should see user config preamble
                self.assertIn("USER CONFIG", output)
                self.assertEqual(result.exit_code, 0)
            finally:
                os.chdir(original_cwd)

    @patch("tasktree.config.get_user_config_path")
    def test_project_config_overrides_user_config(self, mock_user_config):
        """Test that project config overrides user config."""
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            user_config_dir = Path(tmpdir) / "user_config"
            user_config_dir.mkdir()

            # Create user config
            user_config_file = user_config_dir / "config.yml"
            user_config_file.write_text(_make_runner_config("USER CONFIG"))
            mock_user_config.return_value = user_config_file

            # Create project config
            project_config = project_root / ".tasktree-config.yml"
            project_config.write_text(_make_runner_config("PROJECT CONFIG"))

            copy_fixture_files("config_hierarchy_simple_task", project_root)

            original_cwd = os.getcwd()
            try:
                os.chdir(project_root)
                result = self.runner.invoke(app, ["test"], env=self.env)
                output = strip_ansi_codes(result.stdout)

                # Should see project config, not user config
                self.assertIn("PROJECT CONFIG", output)
                self.assertNotIn("USER CONFIG", output)
                self.assertEqual(result.exit_code, 0)
            finally:
                os.chdir(original_cwd)

    @patch("tasktree.config.get_machine_config_path")
    @patch("tasktree.config.get_user_config_path")
    def test_full_hierarchy_machine_user_project(
        self, mock_user_config, mock_machine_config
    ):
        """Test full hierarchy: machine < user < project."""
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            config_dir = Path(tmpdir) / "configs"
            config_dir.mkdir()

            # Create machine config
            machine_config_file = config_dir / "machine.yml"
            machine_config_file.write_text(_make_runner_config("MACHINE CONFIG"))
            mock_machine_config.return_value = machine_config_file

            # Create user config
            user_config_file = config_dir / "user.yml"
            user_config_file.write_text(_make_runner_config("USER CONFIG"))
            mock_user_config.return_value = user_config_file

            # Create project config
            project_config = project_root / ".tasktree-config.yml"
            project_config.write_text(_make_runner_config("PROJECT CONFIG"))

            copy_fixture_files("config_hierarchy_simple_task", project_root)

            original_cwd = os.getcwd()
            try:
                os.chdir(project_root)
                result = self.runner.invoke(app, ["test"], env=self.env)
                output = strip_ansi_codes(result.stdout)

                # Should see project config only (highest precedence)
                self.assertIn("PROJECT CONFIG", output)
                self.assertNotIn("USER CONFIG", output)
                self.assertNotIn("MACHINE CONFIG", output)
                self.assertEqual(result.exit_code, 0)
            finally:
                os.chdir(original_cwd)

    def test_project_config_discovery_walks_up_tree(self):
        """Test that project config is found by walking up directory tree."""
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Create project config at root
            config_file = project_root / ".tasktree-config.yml"
            config_file.write_text(_make_runner_config("PROJECT CONFIG"))

            copy_fixture_files("config_hierarchy_discovery_walks_up_tree", project_root)
            nested_dir = project_root / "subdir" / "nested"

            # Run from nested directory
            original_cwd = os.getcwd()
            try:
                os.chdir(nested_dir)
                result = self.runner.invoke(app, ["test"], env=self.env)
                output = strip_ansi_codes(result.stdout)

                # Should find project config by walking up
                self.assertIn("PROJECT CONFIG", output)
                self.assertEqual(result.exit_code, 0)
            finally:
                os.chdir(original_cwd)

    def test_invalid_config_falls_back_gracefully(self):
        """Test that invalid config falls back to platform default."""
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Create invalid project config (multiple runners)
            config_file = project_root / ".tasktree-config.yml"
            config_file.write_text("""
runners:
  default:
    interpreter:
      cmd: bash

  another:
    interpreter:
      cmd: bash
""")

            copy_fixture_files("config_hierarchy_invalid_config", project_root)

            # Should not crash, should fall back to platform default
            original_cwd = os.getcwd()
            try:
                os.chdir(project_root)
                result = self.runner.invoke(app, ["test"], env=self.env)
                output = strip_ansi_codes(result.stdout)

                # Task should still execute with platform default
                self.assertIn("Hello", output)
                self.assertEqual(result.exit_code, 0)
            finally:
                os.chdir(original_cwd)

    def test_config_with_no_runners_key_is_valid(self):
        """Test that config file with no 'runners' key is valid and ignored."""
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Create config with no runners key
            config_file = project_root / ".tasktree-config.yml"
            config_file.write_text("""
# This is a valid but empty config
some_other_key: value
""")

            copy_fixture_files("config_hierarchy_no_runners_key", project_root)

            # Should not crash, should use platform default
            original_cwd = os.getcwd()
            try:
                os.chdir(project_root)
                result = self.runner.invoke(app, ["test"], env=self.env)
                output = strip_ansi_codes(result.stdout)

                self.assertIn("Hello", output)
                self.assertEqual(result.exit_code, 0)
            finally:
                os.chdir(original_cwd)


_SHELL, _SHELL_EXT = (
    ("cmd.exe /c", ".bat") if sys.platform == "win32" else ("bash", ".sh")
)


def _shell_config(body: str = "", preamble: str = "") -> str:
    """A config file's default runner, on this platform's shell."""
    preamble = f"      preamble: '{preamble}'\n" if preamble else ""
    return (
        "runners:\n  default:\n"
        f"    interpreter:\n      cmd: {_SHELL}\n      ext: {_SHELL_EXT}\n{preamble}{body}"
    )


class ConfigFileTestCase(unittest.TestCase):
    """
    Runs a recipe with a project config, in a directory of its own.
    """

    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)
        # The developer's own config files must not take part
        for level in ("user", "machine"):
            patcher = patch(
                f"tasktree.config.get_{level}_config_path",
                return_value=self.root / f"no-{level}-config.yml",
            )
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_task(self, config: str, recipe: str, *args: str) -> tuple[int, str]:
        (self.root / ".tasktree-config.yml").write_text(config, encoding="utf-8")
        (self.root / "tasktree.yaml").write_text(recipe, encoding="utf-8")
        result = CliRunner().invoke(app, list(args), env={"NO_COLOR": "1"})
        return result.exit_code, strip_ansi_codes(result.output)


class TestConfigRunnerUsesRecipeVariables(ConfigFileTestCase):
    """
    A config file's runner can use the recipe's variables, whether or not the
    task being run mentions them.
    """

    VARIABLES = "variables:\n  tag: from-the-recipe\n"

    def test_whether_or_not_the_task_mentions_the_variable(self):
        recipe = (
            self.VARIABLES
            + "tasks:\n"
            + "  a:\n    cmd: echo hi\n"
            + "  b:\n    cmd: echo hi {{ var.tag }}\n"
        )
        config = _shell_config(preamble="echo preamble {{ var.tag }}")
        for task in ("a", "b"):
            with self.subTest(task=task):
                code, output = self.run_task(config, recipe, task)
                self.assertEqual(code, 0, output)
                self.assertIn("preamble from-the-recipe", output)

    def test_in_the_runners_working_dir(self):
        (self.root / "from-the-recipe").mkdir()
        show = "cd" if sys.platform == "win32" else "pwd"
        code, output = self.run_task(
            _shell_config('    working_dir: "{{ var.tag }}"\n'),
            self.VARIABLES + f"tasks:\n  a:\n    cmd: {show}\n",
            "a",
        )
        self.assertEqual(code, 0, output)
        self.assertIn("from-the-recipe", output)

    def test_when_only_a_dependency_uses_the_runner(self):
        code, output = self.run_task(
            _shell_config(preamble="echo preamble {{ var.tag }}"),
            self.VARIABLES
            + "runners:\n"
            + f"  own: {{ interpreter: {{ cmd: {_SHELL}, ext: {_SHELL_EXT} }} }}\n"
            + "tasks:\n"
            + "  a:\n    runner: own\n    deps: [b]\n    cmd: echo hi\n"
            + "  b:\n    cmd: echo hi\n",
            "a",
        )
        self.assertEqual(code, 0, output)
        self.assertIn("preamble from-the-recipe", output)

    def test_when_the_task_is_imported(self):
        (self.root / "sub.yaml").write_text(
            "tasks:\n  a:\n    cmd: echo hi\n", encoding="utf-8"
        )
        code, output = self.run_task(
            _shell_config(preamble="echo preamble {{ var.tag }}"),
            self.VARIABLES + "imports: [{ file: sub.yaml, as: sub }]\n",
            "sub.a",
        )
        self.assertEqual(code, 0, output)
        self.assertIn("preamble from-the-recipe", output)

    def test_when_a_task_takes_only_the_runners_interpreter(self):
        code, output = self.run_task(
            _shell_config(preamble="echo preamble {{ var.tag }}"),
            self.VARIABLES
            + "runners:\n  own: { working_dir: . }\n"
            + "tasks:\n  a:\n    runner: own\n    cmd: echo hi\n",
            "a",
        )
        self.assertEqual(code, 0, output)
        self.assertIn("preamble from-the-recipe", output)

    def test_a_variable_is_not_evaluated_for_a_runner_no_task_uses(self):
        recipe = (
            "variables:\n  tag: { eval: echo evaluated> evaluated.txt }\n"
            "runners:\n"
            f"  own: {{ interpreter: {{ cmd: {_SHELL}, ext: {_SHELL_EXT} }} }}\n"
            "tasks:\n"
            "  uses-own:\n    runner: own\n    cmd: echo hi\n"
            "  uses-config:\n    cmd: echo hi\n"
        )
        config = _shell_config(preamble="echo preamble {{ var.tag }}")
        marker = self.root / "evaluated.txt"

        code, output = self.run_task(config, recipe, "uses-own")
        self.assertEqual(code, 0, output)
        self.assertFalse(marker.exists())

        # Shows that the check above can fail
        code, output = self.run_task(config, recipe, "uses-config")
        self.assertEqual(code, 0, output)
        self.assertTrue(marker.exists())

    def test_a_variable_the_recipe_does_not_define_is_an_error(self):
        code, output = self.run_task(
            _shell_config(preamble="echo preamble {{ var.missing }}"),
            self.VARIABLES + "tasks:\n  a:\n    cmd: echo hi\n",
            "a",
        )
        self.assertNotEqual(code, 0, output)
        self.assertIn("missing", output)

    def test_a_mistake_in_the_config_is_reported_once(self):
        code, output = self.run_task(
            _shell_config("    no_such_field: x\n"),
            "tasks:\n  a:\n    cmd: echo hi\n",
            "a",
        )
        self.assertEqual(code, 0, output)
        self.assertEqual(output.count("Failed to load project config"), 1, output)

    def test_an_unknown_task_does_not_read_the_config(self):
        code, output = self.run_task(
            _shell_config("    no_such_field: x\n"),
            "tasks:\n  a:\n    cmd: echo hi\n",
            "nope",
        )
        self.assertNotEqual(code, 0, output)
        self.assertNotIn("Failed to load project config", output)


class TestConfigRunnerFreshness(ConfigFileTestCase):
    """
    A task that uses a config file's runner is skipped while nothing it depends
    on has changed, like any other.
    """

    TASK = (
        "tasks:\n  a:\n    inputs: [in.txt]\n    outputs: [out.txt]\n"
        "    cmd: echo ran> {{ tt.project_root }}/out.txt\n"
    )

    def setUp(self):
        super().setUp()
        (self.root / "in.txt").write_text("in", encoding="utf-8")

    def ran(self, config: str, recipe: str) -> bool:
        code, output = self.run_task(config, recipe, "a")
        self.assertEqual(code, 0, output)
        return "Running: a" in output

    def test_a_second_run_is_skipped(self):
        for name, config in (
            ("interpreter", _shell_config()),
            ("working_dir", _shell_config("    working_dir: .\n")),
        ):
            with self.subTest(name):
                self.assertTrue(self.ran(config, self.TASK))
                self.assertFalse(self.ran(config, self.TASK))

    def test_a_changed_definition_runs_it_again(self):
        self.ran(_shell_config(), self.TASK)
        changed = _shell_config("    working_dir: .\n")
        self.assertTrue(self.ran(changed, self.TASK))
        self.assertFalse(self.ran(changed, self.TASK))

    def test_a_changed_variable_runs_it_again(self):
        config = _shell_config('    working_dir: "{{ var.dir }}"\n')
        # The same folder, so that only the variable changes and not the files
        for folder in (".", "./."):
            recipe = f"variables: {{ dir: {folder} }}\n{self.TASK}"
            with self.subTest(folder):
                self.assertTrue(self.ran(config, recipe))
                self.assertFalse(self.ran(config, recipe))


if __name__ == "__main__":
    unittest.main()
