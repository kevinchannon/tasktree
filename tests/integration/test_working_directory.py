"""Integration tests for working_dir handling with real subprocess execution."""

import os
import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from typer.testing import CliRunner

from tasktree.cli import app
from fixture_utils import copy_fixture_files


def strip_ansi_codes(text: str) -> str:
    """
    Remove ANSI escape sequences from text.
    """
    ansi_escape = re.compile(r"\x1b\[[0-9;]*m")
    return ansi_escape.sub("", text)


class TestWorkingDirectory(unittest.TestCase):
    """
    Test that tasks execute in correct working directory.
    """

    def setUp(self):
        """
        Set up test fixtures.
        """
        self.runner = CliRunner()
        self.env = {"NO_COLOR": "1"}

    def _run(self, *args: str) -> str:
        result = self.runner.invoke(app, list(args), env=self.env)
        output = strip_ansi_codes(result.stdout)
        self.assertEqual(result.exit_code, 0, output)
        return output

    def test_a_host_runners_folder_is_used_to_run_and_to_check_files(self):
        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir).resolve()
            folder = root / "sub" / "src"
            folder.mkdir(parents=True)
            (folder / "in.txt").write_text("one")
            (root / "tasktree.yaml").write_text(
                "runners: { r: { working_dir: sub } }\n"
                "tasks:\n"
                "  build:\n"
                "    runner: r\n"
                "    working_dir: src\n"
                "    inputs: [in.txt]\n"
                "    outputs: [where.txt]\n"
                "    cmd: echo {{ tt.working_dir }}> where.txt\n"
                "  use:\n"
                "    deps: [build]\n"
                "    outputs: [used.txt]\n"
                "    cmd: echo used> used.txt\n"
            )
            original_cwd = os.getcwd()
            try:
                os.chdir(root)
                self._run("use")
                printed = (folder / "where.txt").read_text().strip()
                self.assertEqual(Path(printed).resolve(), folder)
                self.assertNotIn("Running: build", self._run("use"))

                (folder / "in.txt").write_text("two")
                os.utime(folder / "in.txt", (2_000_000_000, 2_000_000_000))
                output = self._run("use")
                self.assertIn("Running: build", output)
                # It uses the output of a task that is in another folder
                self.assertIn("Running: use", output)
            finally:
                os.chdir(original_cwd)

    def test_a_config_files_runner_has_a_folder_in_the_project(self):
        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir).resolve()
            (root / "sub").mkdir()
            (root / ".tasktree-config.yml").write_text(
                "runners: { default: { working_dir: sub } }\n"
            )
            (root / "tasktree.yaml").write_text(
                "tasks: { main: { cmd: echo hello> out.txt } }\n"
            )
            original_cwd = os.getcwd()
            try:
                os.chdir(root)
                self._run("main")
            finally:
                os.chdir(original_cwd)
            self.assertTrue((root / "sub" / "out.txt").exists())

    def test_a_mistake_in_a_config_file_is_reported_once(self):
        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir).resolve()
            (root / ".tasktree-config.yml").write_text(
                "runners: { default: { nonsense: 1 } }\n"
            )
            (root / "tasktree.yaml").write_text(
                "tasks:\n"
                "  first: { cmd: echo one }\n"
                "  main: { deps: [first], cmd: echo two }\n"
            )
            original_cwd = os.getcwd()
            try:
                os.chdir(root)
                output = self._run("main")
            finally:
                os.chdir(original_cwd)
            self.assertEqual(output.count("Failed to load project config"), 1)

    def test_task_executes_in_working_dir(self):
        """
        Test task runs in specified working_dir subdirectory.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            copy_fixture_files("working_dir_task_executes_in_subdir", project_root)
            subdir = project_root / "subdir"
            subdir.mkdir()

            original_cwd = os.getcwd()
            try:
                os.chdir(project_root)

                # Run task
                result = self.runner.invoke(app, ["build"], env=self.env)
                self.assertEqual(result.exit_code, 0)

                # Verify output was created in subdir (not project root)
                output_file = subdir / "output.txt"
                self.assertTrue(output_file.exists())
                self.assertFalse((project_root / "output.txt").exists())

                # Verify the pwd output shows subdir path
                pwd_output = output_file.read_text().strip()
                self.assertTrue(pwd_output.endswith("subdir"))

            finally:
                os.chdir(original_cwd)

    def test_output_paths_resolved_with_working_dir(self):
        """
        Test outputs are created relative to working_dir.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            copy_fixture_files("working_dir_outputs_relative_to_working_dir", project_root)
            project_dir = project_root / "project"
            project_dir.mkdir()

            original_cwd = os.getcwd()
            try:
                os.chdir(project_root)

                # Run task
                result = self.runner.invoke(app, ["build"], env=self.env)
                self.assertEqual(result.exit_code, 0)

                # Verify output created in project/target/bin (not ./target/bin)
                self.assertTrue((project_dir / "target" / "bin").exists())
                self.assertFalse((project_root / "target").exists())

                # Verify content
                bin_content = (project_dir / "target" / "bin").read_text()
                self.assertEqual(bin_content.strip(), "binary")

            finally:
                os.chdir(original_cwd)

    def test_default_working_dir_is_invocation_dir_not_tasks_file_dir(self):
        """
        Test that without explicit working_dir, tasks run from where tt is invoked, not where the tasks file is.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            copy_fixture_files("working_dir_invocation_dir", project_root)

            original_cwd = os.getcwd()
            try:
                # Invoke tt from project root, pointing to tasks file in subdir
                os.chdir(project_root)

                result = self.runner.invoke(
                    app,
                    ["--tasks", "config/build.tasks", "check-location"],
                    env=self.env,
                )
                self.assertEqual(result.exit_code, 0)

                # Verify output was created in project root (where we invoked tt)
                # NOT in config/ (where the tasks file is)
                output_in_root = project_root / "location.txt"
                output_in_subdir = project_root / "config" / "location.txt"

                self.assertTrue(
                    output_in_root.exists(),
                    "Output should be in invocation directory (project root)",
                )
                self.assertFalse(
                    output_in_subdir.exists(),
                    "Output should NOT be in tasks file directory",
                )

                # Verify pwd shows project root path
                pwd_output = output_in_root.read_text().strip()
                self.assertEqual(Path(pwd_output).resolve(), project_root.resolve())

            finally:
                os.chdir(original_cwd)


if __name__ == "__main__":
    unittest.main()
