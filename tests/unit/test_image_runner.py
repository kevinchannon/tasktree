"""
Unit tests for runners that name an image instead of a Dockerfile.
"""

import unittest

from tasktree.hasher import hash_runner_definition
from tasktree.parser import DockerImageRunner, DockerRunner, runner_from_config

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


if __name__ == "__main__":
    unittest.main()
