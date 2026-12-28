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
from tasktree.nix import NixManager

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

    def _paths_built_from(
        self, args: tuple = ("main",), recipe: dict | None = None, **paths
    ) -> tuple[Path, Path]:
        """The Dockerfile and context that a run would build an image from."""
        built = []

        def record(manager, runner, process_runner):
            root = manager._project_root
            built.append((root / runner.dockerfile, root / runner.context))
            raise ValueError("stop before using Docker")

        with patch.object(DockerManager, "ensure_image_built", record):
            result = self._invoke(*args, runner={**DOCKER, **paths}, **(recipe or {}))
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

    def test_the_paths_are_filled_in_however_a_runner_is_chosen(self):
        dockerfile = "{{ var.dir }}/Dockerfile"
        runner = {**DOCKER, "dockerfile": dockerfile}
        imported = {
            "variables": {"dir": "docker"},
            "runners": {"box": runner},
            "tasks": {"main": {"cmd": "echo", "runner": "box", "pin_runner": True}},
        }
        (self.root / "lib.yaml").write_text(yaml.safe_dump(imported))
        for chosen_by, args, recipe in (
            ("inline", ["main"], {"tasks": {"main": {"cmd": "echo", "runner": runner}}}),
            (
                "command line",
                ["--runner", "box", "main"],
                {"tasks": {"main": {"cmd": "echo"}}},
            ),
            (
                "import",
                ["lib.main"],
                {
                    "variables": {"dir": "not-this-one"},
                    "imports": [{"file": "lib.yaml", "as": "lib"}],
                    "tasks": {"other": {"cmd": "echo"}},
                },
            ),
        ):
            with self.subTest(chosen_by=chosen_by):
                docker = self.root / "docker"
                self.assertEqual(
                    self._paths_built_from(args, recipe, dockerfile=dockerfile),
                    (docker / "Dockerfile", docker),
                )

    def test_a_path_that_does_not_exist_is_reported_before_anything_runs(self):
        for paths, message in (
            ({"dockerfile": "{{ var.dir }}/Nope"}, "Dockerfile not found at"),
            (
                {"dockerfile": "docker/Dockerfile", "context": "{{ var.dir }}/nope"},
                "context directory not found at",
            ),
            (
                {
                    "dockerfile": "docker/Dockerfile",
                    "context": "{{ var.dir }}/Dockerfile",
                },
                "context must be a directory",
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
        for runner in (
            {**DOCKER, "dockerfile": "nope/Dockerfile"},
            {"type": "nix", "flake": "./nope"},
        ):
            for args in (["--list"], ["--show", "main"], ["--tree", "main"]):
                with self.subTest(runner=runner, args=args):
                    result = self._invoke(*args, runner=runner)
                    self.assertEqual(result.exit_code, 0, result.output)
                    self.assertIn("main", result.output)

class TestTemplatesInNixPaths(RunnerPathsTestCase):
    def setUp(self):
        super().setUp()
        (self.root / "nix").mkdir()

    def _run(self, flake: str, devshell: str = "default"):
        """Run the task, and return what was asked of Nix, and the output."""
        asked_for = []

        def record(manager, runner, process_runner):
            asked_for.append((runner.flake, runner.devshell))
            return {}

        runner = {"type": "nix", "flake": flake, "devshell": devshell}
        with patch.object(NixManager, "realise_env", record):
            result = self._invoke(
                "main",
                runner=runner,
                variables={"dir": "nix", "shell": "ci", "remote": "github:a/b"},
            )
        return asked_for, result

    def test_the_flake_and_devshell_are_filled_in(self):
        for flake, expected in (
            ("./{{ var.dir }}", "./nix"),
            ("path:./{{ var.dir | lower }}", "path:./nix"),
            ("{{ env.NOPE | default('./nix') }}", "./nix"),
        ):
            with self.subTest(flake=flake):
                asked_for, result = self._run(flake, "{{ var.shell }}")
                self.assertEqual(asked_for, [(expected, "ci")], result.output)

    def test_a_mistake_is_reported_before_anything_runs(self):
        for flake, devshell, message in (
            ("./{{ var.dir }}/nope", "ci", "flake directory not found at"),
            ("{{ var.remote }}", "ci", "remote flakerefs are not yet supported"),
            ("./nix", "{{ env.NOPE }}", "'NOPE' is not set"),
        ):
            with self.subTest(flake=flake, devshell=devshell):
                asked_for, result = self._run(flake, devshell)
                self.assertNotEqual(result.exit_code, 0)
                self.assertEqual(asked_for, [])
                self.assertIn("Runner 'box'", result.output)
                self.assertIn(message, " ".join(result.output.split()))
                self.assertNotIn("first-ran", result.output)


if __name__ == "__main__":
    unittest.main()
