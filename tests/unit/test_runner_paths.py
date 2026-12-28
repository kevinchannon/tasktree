"""Unit tests for filling in and checking the paths that a runner is built from."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tasktree.parser import (
    DockerRunner,
    NixRunner,
    _check_docker_paths,
    _check_flake_path,
)
from tasktree.rendering import render
from tasktree.task_config import build_runner_config


def fill_in(text: str) -> str:
    context = build_runner_config(
        variables={"dir": "docker", "shell": "ci", "remote": "github:a/b"},
        builtins={"recipe_dir": "/project"},
        env={},
    )
    return render(text, context)


class TestFillingInDockerPaths(unittest.TestCase):
    def _filled_in(self, dockerfile: str, context: str = "") -> tuple[str, Path]:
        runner = DockerRunner(name="box", dockerfile=dockerfile, context=context)
        filled = runner.with_paths_filled_in(fill_in)
        return filled.dockerfile, Path(filled.context)

    def test_both_paths_are_filled_in(self):
        self.assertEqual(
            self._filled_in("{{ var.dir }}/Dockerfile", "{{ var.dir | upper }}/files"),
            ("docker/Dockerfile", Path("DOCKER/files")),
        )

    def test_the_default_context_is_the_folder_of_the_filled_in_dockerfile(self):
        for dockerfile, filled, context in (
            ("Dockerfile", "Dockerfile", "."),
            ("docker/Dockerfile", "docker/Dockerfile", "docker"),
            ("{{ var.dir }}/Dockerfile", "docker/Dockerfile", "docker"),
            (
                "{{ tt.recipe_dir }}/docker/Dockerfile",
                "/project/docker/Dockerfile",
                "/project/docker",
            ),
            # The slash is inside the template, so its parent is not a template
            ("{{ env.NOPE | default('a/Dockerfile') }}", "a/Dockerfile", "a"),
        ):
            with self.subTest(dockerfile=dockerfile):
                self.assertEqual(self._filled_in(dockerfile), (filled, Path(context)))

    def test_a_context_that_is_filled_in_with_nothing_gets_the_default(self):
        context = "{% if var.dir == 'other' %}other{% endif %}"
        self.assertEqual(
            self._filled_in("docker/Dockerfile", context),
            ("docker/Dockerfile", Path("docker")),
        )

    def test_the_runner_itself_keeps_its_templates(self):
        runner = DockerRunner(name="box", dockerfile="{{ var.dir }}/Dockerfile")
        runner.with_paths_filled_in(fill_in)
        self.assertEqual(runner.dockerfile, "{{ var.dir }}/Dockerfile")


class TestFillingInNixPaths(unittest.TestCase):
    def test_the_flake_and_devshell_are_filled_in(self):
        for flake, expected in (
            (".", "."),
            ("./{{ var.dir }}", "./docker"),
            ("path:./{{ var.dir | upper }}", "path:./DOCKER"),
            ("{{ env.NOPE | default('./nix') }}", "./nix"),
        ):
            with self.subTest(flake=flake):
                runner = NixRunner(name="nix", flake=flake, devshell="{{ var.shell }}")
                filled = runner.with_paths_filled_in(fill_in)
                self.assertEqual((filled.flake, filled.devshell), (expected, "ci"))

    def test_a_flake_that_turns_out_to_be_remote_is_rejected(self):
        runner = NixRunner(name="nix", flake="{{ var.remote }}")
        with self.assertRaisesRegex(ValueError, "not yet supported.*'github:a/b'"):
            runner.with_paths_filled_in(fill_in)


class TestCheckingPaths(unittest.TestCase):
    def setUp(self):
        tmpdir = TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        self.root = Path(tmpdir.name)
        (self.root / "docker").mkdir()
        (self.root / "docker" / "Dockerfile").touch()

    def _check_docker(self, dockerfile: str, context: str) -> None:
        runner = DockerRunner(name="box", dockerfile=dockerfile, context=context)
        _check_docker_paths(runner, self.root)

    def test_docker_paths_that_exist_are_accepted(self):
        self._check_docker("docker/Dockerfile", "docker")
        self._check_docker(str(self.root / "docker" / "Dockerfile"), ".")

    def test_docker_paths_that_cannot_be_used_are_explained(self):
        for dockerfile, context, message in (
            ("nope/Dockerfile", "docker", "Dockerfile not found at .*nope"),
            ("docker/Dockerfile", "nope", "context directory not found at .*nope"),
            (
                "docker/Dockerfile",
                "docker/Dockerfile",
                "context must be a directory, got .*Dockerfile",
            ),
        ):
            with self.subTest(dockerfile=dockerfile, context=context):
                with self.assertRaisesRegex(ValueError, f"Runner 'box': {message}"):
                    self._check_docker(dockerfile, context)

    def test_a_flake_has_to_be_a_directory_that_exists(self):
        for flake in ("./docker", "path:./docker", str(self.root / "docker")):
            with self.subTest(flake=flake):
                _check_flake_path(NixRunner(name="nix", flake=flake), self.root)

        for flake in ("./nope", "path:./nope", "./docker/Dockerfile"):
            with self.subTest(flake=flake), self.assertRaisesRegex(
                ValueError, "Runner 'nix': flake directory not found at"
            ):
                _check_flake_path(NixRunner(name="nix", flake=flake), self.root)


if __name__ == "__main__":
    unittest.main()
