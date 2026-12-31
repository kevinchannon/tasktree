"""Integration tests for 'tt --pull-runners --check', with Docker replaced."""

import io
import unittest
from pathlib import Path
from unittest.mock import patch

from rich.console import Console
from typer.testing import CliRunner

from integration.test_pull import PullTestCase
from tasktree.cli import app
from tasktree.cli_commands.check_runners import check_runners
from tasktree.console_logger import ConsoleLogger
from tasktree.docker import CheckedImage, DockerError, ImageContent

OLD = ImageContent("sha256:" + "a" * 64, "1.0")
NEW = ImageContent("sha256:" + "b" * 64, "1.1")
PIN = "alpine@sha256:" + "c" * 64
IMAGE = "type: containerised, engine: docker, image"

# In an order other than that of the report
RECIPE = f"""
runners:
  dev: {{ type: nix, flake: . }}
  builder: {{ type: containerised, engine: docker, dockerfile: Dockerfile }}
  pinned: {{ {IMAGE}: "{PIN}" }}
  current: {{ {IMAGE}: "current:1" }}
  absent: {{ {IMAGE}: "absent:1", platform: linux/arm64 }}
  old: {{ {IMAGE}: "old:1" }}
  same: {{ {IMAGE}: "old:1" }}
  shell: {{ interpreter: bash }}
tasks:
  lint: {{ cmd: x, runner: {{ {IMAGE}: "older:1" }} }}
"""
PRESENT = {"current:1": NEW, "old:1": OLD, "older:1": OLD}


def _check_image(image: str, platform: str = "") -> CheckedImage:
    if image.startswith("bad"):
        raise DockerError(f"Failed to check {image}: [not found]\nsecond line")
    return CheckedImage(f"docker.io/library/{image}", PRESENT.get(image), NEW)


class TestCheck(PullTestCase):
    def _check(self, recipe: str, *args: str):
        return self._run_check(recipe, "--check", *args)

    def _run_check(self, recipe: str, *args: str):
        Path("tasktree.yaml").write_text(recipe, encoding="utf-8")
        module = "tasktree.cli_commands.check_runners"
        with (
            patch(f"{module}.check_image", side_effect=_check_image) as check,
            patch(f"{module}.local_image_version", return_value="3.20"),
            patch("tasktree.cli_commands.pull_runners.pull_image") as pull,
        ):
            result = CliRunner().invoke(app, ["--pull-runners", *args])
        pull.assert_not_called()
        return result, [call.args[0] for call in check.call_args_list]

    def test_the_report_is_grouped_and_aligned(self):
        result, checked = self._check(RECIPE)

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertCountEqual(checked, ["current:1", "absent:1", "old:1", "older:1"])
        self.assertEqual(
            result.stdout,
            f"""Updates available:
  docker.io/library/old:1                   aaaaaaaa (1.0) -> bbbbbbbb (1.1)
  docker.io/library/older:1                 aaaaaaaa (1.0) -> bbbbbbbb (1.1)

Not present:
  docker.io/library/absent:1 (linux/arm64)  bbbbbbbb (1.1) is latest

Up to date:
  docker.io/library/current:1               bbbbbbbb (1.1)

Pinned:
  {PIN}  cccccccc (3.20)

Locally defined:
  Runner 'builder'

Nix flakes:
  Runner 'dev'

Could not be checked:
  None
""",
        )

    def test_every_heading_is_printed_for_a_recipe_with_no_images(self):
        result, _ = self._check("tasks: { a: { cmd: x } }")

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(result.stdout.count(":\n  None\n"), 7)

    def test_none_is_light_blue(self):
        Path("tasktree.yaml").write_text("tasks: { a: { cmd: x } }", encoding="utf-8")
        out = io.StringIO()
        console = Console(file=out, force_terminal=True, color_system="standard")
        check_runners(ConsoleLogger(console))

        self.assertIn("\x1b[94mNone\x1b[0m", out.getvalue())

    def test_failures_are_reported_last_and_are_an_error(self):
        recipe = f"""
runners:
  bad: {{ {IMAGE}: "bad:1" }}
  wrong: {{ {IMAGE}: "{{{{ var.missing }}}}" }}
  old: {{ {IMAGE}: "old:1" }}
"""
        result, _ = self._check(recipe)

        self.assertEqual(result.exit_code, 1)
        self.assertIn("  docker.io/library/old:1  aaaaaaaa", result.output)
        failures = result.output.partition("Could not be checked:\n")[2]
        self.assertIn("  Failed to check bad:1: [not found]\n  second line\n", failures)
        self.assertIn("  Runner 'wrong': ", failures)

    def test_one_runner_can_be_checked(self):
        result, checked = self._check(RECIPE, "old")

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(checked, ["old:1"])
        self.assertIn("Up to date:\n  None\n", result.stdout)

    def test_check_can_follow_the_runner(self):
        result, checked = self._run_check(RECIPE, "old", "--check")

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(checked, ["old:1"])

    def test_more_than_one_runner_is_an_error(self):
        result, checked = self._run_check(RECIPE, "old", "--check", "bad")

        self.assertEqual(result.exit_code, 1)
        self.assertIn("--pull-runners takes at most one runner", result.output)
        self.assertEqual(checked, [])

    def test_a_runner_without_an_image_is_not_an_error(self):
        result, _ = self._check(RECIPE, "shell")

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(
            result.stdout,
            "Runner 'shell' does not use a container image. Nothing to check\n",
        )

    def test_an_unknown_runner_is_an_error(self):
        result, checked = self._check(RECIPE, "nope")

        self.assertEqual(result.exit_code, 1)
        self.assertIn("Unknown runner: 'nope'", result.output)
        self.assertEqual(checked, [])

    def test_check_needs_pull_runners(self):
        Path("tasktree.yaml").write_text("tasks: { a: { cmd: echo > ran } }")
        result = CliRunner().invoke(app, ["--check", "a"])

        self.assertEqual(result.exit_code, 1)
        self.assertIn("--pull-runners", result.output)
        self.assertFalse(Path("ran").exists())


if __name__ == "__main__":
    unittest.main()
