"""Integration tests for templates in the paths that a runner is built from."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import yaml
from typer.testing import CliRunner

from tasktree.cli import app
from tasktree.docker import DockerManager

DOCKER = {"type": "containerised", "engine": "docker"}


class RunnerPathsTestCase(unittest.TestCase):
    def setUp(self):
        tmpdir = TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        self.root = Path(tmpdir.name).resolve()
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)

    def _invoke(self, *args: str, runner: dict, **recipe):
        recipe = {
            "variables": {"dir": "docker"},
            "runners": {"box": runner},
            "tasks": {
                "first": {"cmd": "echo first-ran"},
                "main": {"deps": ["first"], "runner": "box", "cmd": "echo"},
            },
            **recipe,
        }
        (self.root / "tasktree.yaml").write_text(yaml.safe_dump(recipe))
        return CliRunner().invoke(app, list(args), env={"NO_COLOR": "1"})


class TestTemplatesInDockerPaths(RunnerPathsTestCase):
    def setUp(self):
        super().setUp()
        (self.root / "docker" / "files").mkdir(parents=True)
        (self.root / "docker" / "Dockerfile").write_text("FROM alpine\n")

    def _paths_built_from(self, **paths) -> tuple[Path, Path]:
        """The Dockerfile and context that a run would build an image from."""
        built = []

        def record(manager, runner, process_runner):
            root = manager._project_root
            built.append((root / runner.dockerfile, root / runner.context))
            raise ValueError("stop before using Docker")

        with patch.object(DockerManager, "ensure_image_built", record):
            result = self._invoke("main", runner={**DOCKER, **paths})
        self.assertTrue(built, result.output)
        return built[0]

    def test_the_paths_are_filled_in(self):
        docker = self.root / "docker"
        for paths, context in (
            ({"dockerfile": "{{ var.dir }}/Dockerfile"}, docker),
            ({"dockerfile": "{{ tt.recipe_dir }}/docker/Dockerfile"}, docker),
            ({"dockerfile": "{{ env.NOPE | default('docker/Dockerfile') }}"}, docker),
            (
                {
                    "dockerfile": "docker/Dockerfile",
                    "context": "{{ var.dir | lower }}/files",
                },
                docker / "files",
            ),
        ):
            with self.subTest(paths=paths):
                self.assertEqual(
                    self._paths_built_from(**paths), (docker / "Dockerfile", context)
                )

    def test_a_path_that_does_not_exist_is_reported_before_anything_runs(self):
        for paths, message in (
            ({"dockerfile": "{{ var.dir }}/Nope"}, "Dockerfile not found at"),
            (
                {"dockerfile": "docker/Dockerfile", "context": "{{ var.dir }}/nope"},
                "context directory not found at",
            ),
            ({"dockerfile": "{{ env.NOPE }}/Dockerfile"}, "'NOPE' is not set"),
        ):
            with self.subTest(paths=paths):
                result = self._invoke("main", runner={**DOCKER, **paths})
                self.assertNotEqual(result.exit_code, 0)
                self.assertIn("Runner 'box'", result.output)
                self.assertIn(message, result.output)
                self.assertNotIn("{{", result.output)
                self.assertNotIn("first-ran", result.output)

    def test_the_default_runners_paths_are_checked(self):
        runner = {**DOCKER, "dockerfile": "{{ var.dir }}/Nope"}
        result = self._invoke(
            "main",
            runner=runner,
            runners={"default": "box", "box": runner},
            tasks={"main": {"cmd": "echo"}},
        )
        self.assertIn("Dockerfile not found at", result.output)

    def test_commands_that_only_print_do_not_need_the_files(self):
        for args in (["--list"], ["--show", "main"], ["--tree", "main"]):
            with self.subTest(args=args):
                result = self._invoke(
                    *args, runner={**DOCKER, "dockerfile": "nope/Dockerfile"}
                )
                self.assertEqual(result.exit_code, 0, result.output)
                self.assertIn("main", result.output)


if __name__ == "__main__":
    unittest.main()
