"""Integration tests for 'tt --pull', with Docker replaced."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from typer.testing import CliRunner

from tasktree.cli import app
from tasktree.docker import DockerError, PulledImage

RECIPE = """
runners:
  py:
    type: containerised
    engine: docker
    image: python:3.12-slim
  arm:
    type: containerised
    engine: docker
    image: alpine:latest
    platform: linux/arm64
  shell:
    interpreter: bash
tasks:
  build:
    outputs: [out.txt]
    cmd: echo hello > out.txt
"""


class TestPull(unittest.TestCase):
    def setUp(self):
        original_cwd = os.getcwd()
        tmpdir = TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        # Cleanups run in reverse, and Windows cannot delete the current directory
        self.addCleanup(os.chdir, original_cwd)
        os.chdir(tmpdir.name)

    def _pull(self, recipe: str, *args: str, **docker):
        Path("tasktree.yaml").write_text(recipe, encoding="utf-8")
        with patch("tasktree.cli_commands.pull_images.pull_image", **docker) as pull:
            result = CliRunner().invoke(app, ["--pull", *args])
        return result, [call.args for call in pull.call_args_list]

    def test_pulls_the_image_of_each_runner_that_names_one(self):
        result, pulled = self._pull(
            RECIPE,
            side_effect=lambda image, _platform: PulledImage(
                f"docker.io/library/{image}", "sha256:" + "a" * 64, "sha256:" + "b" * 64
            ),
        )

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(
            pulled, [("python:3.12-slim", ""), ("alpine:latest", "linux/arm64")]
        )
        self.assertEqual(
            result.stdout.splitlines(),
            [
                "docker.io/library/python:3.12-slim  aaaaaaaa -> bbbbbbbb",
                "docker.io/library/alpine:latest  aaaaaaaa -> bbbbbbbb",
            ],
        )
        self.assertFalse(Path("out.txt").exists(), "A task ran")

    def test_a_long_name_stays_on_one_line(self):
        name = "harbor.example.com/" + "team/" * 30 + "toolchain:1.4"
        result, _ = self._pull(
            RECIPE, return_value=PulledImage(name, "", "sha256:" + "b" * 64)
        )

        self.assertEqual(
            result.stdout.splitlines(), [f"{name}  (none) -> bbbbbbbb"] * 2
        )

    def test_a_failed_pull_is_an_error(self):
        result, _ = self._pull(RECIPE, side_effect=DockerError("manifest [unknown]"))

        self.assertEqual(result.exit_code, 1)
        self.assertIn("manifest [unknown]", result.output)

    def test_an_invalid_image_is_an_error_and_is_not_pulled(self):
        for image in ("[a, b]", "--all-tags"):
            with self.subTest(image=image):
                result, pulled = self._pull(RECIPE.replace("python:3.12-slim", image))

                self.assertEqual(result.exit_code, 1)
                self.assertEqual(pulled, [])

    def test_no_recipe_is_an_error(self):
        result = CliRunner().invoke(app, ["--pull"])

        self.assertEqual(result.exit_code, 1)
        self.assertIn("No recipe file found", result.output)


if __name__ == "__main__":
    unittest.main()
