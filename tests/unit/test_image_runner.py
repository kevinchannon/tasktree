"""
Unit tests for runners that name an image instead of a Dockerfile.
"""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from helpers.logging import logger_stub

from tasktree.executor import Executor
from tasktree.hasher import hash_runner_definition
from tasktree.parser import (
    DockerImageRunner,
    DockerRunner,
    Recipe,
    parse_recipe,
    runner_from_config,
)
from tasktree.process_runner import make_process_runner
from tasktree.state import StateManager

DOCKER = {"type": "containerised", "engine": "docker"}


def _image_runner(**fields) -> DockerImageRunner:
    return runner_from_config("py", {**DOCKER, "image": "python:3.12-slim", **fields})


class TestImageRunnerConstruction(unittest.TestCase):
    def test_an_image_builds_an_image_runner(self):
        runner = _image_runner()
        self.assertIsInstance(runner, DockerImageRunner)
        self.assertEqual(runner.image, "python:3.12-slim")

    def test_a_dockerfile_still_builds_a_dockerfile_runner(self):
        runner = runner_from_config("b", {**DOCKER, "dockerfile": "Dockerfile"})
        self.assertIsInstance(runner, DockerRunner)

    def test_shared_container_fields_are_kept(self):
        runner = _image_runner(
            working_dir="/src",
            volumes=[".:/src"],
            ports=["80:80"],
            env_vars={"A": "b"},
            run_as_root=True,
            args={"run": ["--init"]},
        )
        self.assertEqual(runner.working_dir, "/src")
        self.assertEqual(runner.volumes, [".:/src"])
        self.assertEqual(runner.ports, ["80:80"])
        self.assertEqual(runner.env_vars, {"A": "b"})
        self.assertTrue(runner.run_as_root)
        self.assertEqual(runner.args.run, ["--init"])


class TestImageRunnerHash(unittest.TestCase):
    def test_changing_the_image_changes_the_hash(self):
        self.assertNotEqual(
            hash_runner_definition(_image_runner()),
            hash_runner_definition(_image_runner(image="python:3.13-slim")),
        )

    def test_shared_fields_still_count(self):
        self.assertNotEqual(
            hash_runner_definition(_image_runner()),
            hash_runner_definition(_image_runner(ports=["80:80"])),
        )


class TestImageRunnerTemplates(unittest.TestCase):
    def test_variables_are_filled_in(self):
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text(
                "variables:\n"
                "  tag: 3.12-slim\n"
                "runners:\n"
                "  py:\n"
                "    type: containerised\n"
                "    engine: docker\n"
                '    image: "python:{{ var.tag }}"\n'
                "tasks:\n"
                "  t:\n"
                "    runner: py\n"
                "    cmd: echo\n"
            )
            recipe = parse_recipe(recipe_path)
            recipe.evaluate_variables("t")

            self.assertEqual(recipe.runners["py"].image, "python:3.12-slim")

    @patch.dict(os.environ, {"REGISTRY": "harbor.example.com"})
    def test_environment_and_builtins_are_filled_in_at_use(self):
        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            recipe = Recipe(
                tasks={}, project_root=root, recipe_path=root / "tasktree.yaml"
            )
            executor = Executor(
                recipe, StateManager(root), logger_stub, make_process_runner
            )
            runner = _image_runner(image="{{ env.REGISTRY }}/{{ tt.task_name }}")

            rendered = executor._substitute_builtin_in_runner(
                runner, {"task_name": "build"}
            )

            self.assertIsInstance(rendered, DockerImageRunner)
            self.assertEqual(rendered.image, "harbor.example.com/build")


if __name__ == "__main__":
    unittest.main()
