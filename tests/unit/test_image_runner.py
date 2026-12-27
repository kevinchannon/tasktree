"""
Unit tests for runners that name an image instead of a Dockerfile.
"""

import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from helpers.logging import logger_stub

from tasktree.config import parse_config_file
from tasktree.docker import DockerError, DockerManager
from tasktree.executor import Executor
from tasktree.hasher import hash_runner_definition
from tasktree.parser import (
    DockerImageRunner,
    DockerRunner,
    Recipe,
    parse_recipe,
    runner_from_config,
)
from tasktree.process_runner import TaskOutputTypes, make_process_runner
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


class TestImageRunnerFromConfigFile(unittest.TestCase):
    def test_a_machine_config_can_name_an_image(self):
        with TemporaryDirectory() as tmpdir:
            config = Path(tmpdir) / "config.yml"
            config.write_text(
                "runners:\n"
                "  default:\n"
                "    type: containerised\n"
                "    engine: docker\n"
                "    image: python:3.12-slim\n"
            )
            runner = parse_config_file(config)

        self.assertIsInstance(runner, DockerImageRunner)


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

    def test_per_task_references_are_refused(self):
        for reference in ("{{ arg.tag }}", "{{ dep.a.outputs.b }}"):
            with self.subTest(reference=reference), TemporaryDirectory() as tmpdir:
                recipe_path = Path(tmpdir) / "tasktree.yaml"
                recipe_path.write_text(
                    "runners:\n"
                    "  py:\n"
                    "    type: containerised\n"
                    "    engine: docker\n"
                    f'    image: "python:{reference}"\n'
                    "tasks:\n"
                    "  t:\n"
                    "    runner: py\n"
                    "    cmd: echo\n"
                )
                with self.assertRaisesRegex(ValueError, "Runner 'py'"):
                    parse_recipe(recipe_path)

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


class _FakeDocker:
    """Stands in for subprocess.run, holding the images that are 'present'."""

    def __init__(self, present=(), pull_fails=False, platform="linux/arm64"):
        self.platform = platform
        self.lookup_error = "Error response from daemon: No such image: x"
        self.present = set(present)
        self.pull_fails = pull_fails
        self.commands = []

    def __call__(self, cmd, **_kwargs):
        self.commands.append(cmd)
        if cmd[1:3] == ["image", "inspect"] and cmd[-1] not in self.present:
            raise subprocess.CalledProcessError(
                1, cmd, stderr=self.lookup_error
            )
        if cmd[1] == "pull":
            if self.pull_fails:
                raise subprocess.CalledProcessError(1, cmd, stderr="x: not found\n")
            self.present.add(cmd[-1])
        if "{{.Os}}/{{.Architecture}}" in cmd:
            # Real Docker succeeds, with blanks, for a platform it lacks
            asked = cmd[cmd.index("--platform") + 1] if "--platform" in cmd else None
            return Mock(stdout=self.platform if asked in (None, self.platform) else "/")
        return Mock(stdout="sha256:abc\n")

    def ran(self, verb):
        return [cmd for cmd in self.commands if cmd[1] == verb]


class TestImageRunnerPullPolicy(unittest.TestCase):
    IMAGE = "python:3.12-slim"

    def test_missing_is_the_default(self):
        self.assertEqual(_image_runner().pull, "missing")

    def test_the_policy_does_not_change_the_hash(self):
        self.assertEqual(
            hash_runner_definition(_image_runner()),
            hash_runner_definition(_image_runner(pull="always")),
        )

    def test_always_pulls_a_present_image_once_across_runners(self):
        docker = _FakeDocker(present=[self.IMAGE])
        manager = DockerManager(Path("/project"), logger_stub)
        process_runner = make_process_runner(TaskOutputTypes.ALL, logger_stub)
        with patch("subprocess.run", docker):
            for name in ("one", "two"):
                runner = runner_from_config(
                    name, {**DOCKER, "image": self.IMAGE, "pull": "always"}
                )
                manager.ensure_image_built(runner, process_runner)

        self.assertEqual(docker.ran("pull"), [["docker", "pull", self.IMAGE]])


class TestRunnerPlatform(unittest.TestCase):
    IMAGE = "python:3.12-slim"

    def _ensure(self, docker, **fields):
        manager = DockerManager(Path("/project"), logger_stub)
        with patch("subprocess.run", docker):
            manager.ensure_image_built(
                _image_runner(**fields),
                make_process_runner(TaskOutputTypes.ALL, logger_stub),
            )
        return manager

    def test_a_present_image_of_another_platform_is_pulled(self):
        docker = _FakeDocker(present=[self.IMAGE])
        self._ensure(docker, platform="linux/amd64")
        self.assertEqual(
            docker.ran("pull"),
            [["docker", "pull", "--platform", "linux/amd64", self.IMAGE]],
        )

    def test_a_present_image_of_the_platform_is_not_pulled(self):
        for platform in ("linux/arm64", "linux/aarch64", "linux/arm64/v8"):
            with self.subTest(platform=platform):
                docker = _FakeDocker()
                with patch("tasktree.docker._run_docker_inspect") as inspect:
                    inspect.return_value = "linux/arm64"
                    self._ensure(docker, platform=platform)
                self.assertEqual(docker.ran("pull"), [])

    def test_a_shorthand_platform_is_refused(self):
        with self.assertRaisesRegex(DockerError, "os/arch"):
            self._ensure(_FakeDocker(), platform="arm64")

    def test_the_platform_reaches_the_container(self):
        manager = DockerManager(Path("/project"), logger_stub)
        flags = manager._base_run_flags(_image_runner(platform="linux/amd64"))
        self.assertEqual(flags[flags.index("--platform") + 1], "linux/amd64")

    def test_an_older_docker_is_asked_without_the_option(self):
        def docker(cmd, **_kwargs):
            if "--platform" in cmd:
                raise subprocess.CalledProcessError(
                    125, cmd, stderr="unknown flag: --platform"
                )
            return Mock(stdout="[\"sha256:layer\"]\n")

        with patch("subprocess.run", docker):
            fingerprint = DockerManager.image_content_fingerprint("a", "linux/amd64")

        self.assertEqual(fingerprint, '["sha256:layer"]')

    def test_only_a_set_platform_changes_the_hash(self):
        plain = _image_runner()
        self.assertNotIn("platform", plain.hash_fields())
        self.assertNotEqual(
            hash_runner_definition(plain),
            hash_runner_definition(_image_runner(platform="linux/amd64")),
        )


class TestImageRunnerImage(unittest.TestCase):
    IMAGE = "python:3.12-slim"

    def _ensure(self, docker, times=1):
        manager = DockerManager(Path("/project"), logger_stub)
        with patch("subprocess.run", docker):
            for _ in range(times):
                result = manager.ensure_image_built(
                    _image_runner(), make_process_runner(TaskOutputTypes.ALL, logger_stub)
                )
        return result

    def test_a_missing_image_is_pulled(self):
        docker = _FakeDocker()
        self.assertEqual(self._ensure(docker), (self.IMAGE, "sha256:abc"))
        self.assertEqual(docker.ran("pull"), [["docker", "pull", self.IMAGE]])
        self.assertEqual(docker.ran("build"), [])

    def test_a_present_image_is_not_pulled(self):
        docker = _FakeDocker(present=[self.IMAGE])
        self._ensure(docker)
        self.assertEqual(docker.ran("pull"), [])

    def test_the_image_is_looked_up_once_per_invocation(self):
        docker = _FakeDocker()
        self._ensure(docker, times=2)
        self.assertEqual(len(docker.ran("pull")), 1)

    def test_a_blank_or_option_like_image_never_reaches_docker(self):
        for image in ("", "  ", "--all-tags"):
            with self.subTest(image=image):
                docker = _FakeDocker()
                manager = DockerManager(Path("/project"), logger_stub)
                with patch("subprocess.run", docker):
                    with self.assertRaises(DockerError) as raised:
                        manager.ensure_image_built(
                            _image_runner(image=image),
                            make_process_runner(TaskOutputTypes.ALL, logger_stub),
                        )
                self.assertIn("is not an image name", str(raised.exception))
                self.assertEqual(docker.ran("image") + docker.ran("pull"), [])

    def test_a_lookup_that_could_not_be_made_is_not_treated_as_missing(self):
        for reason in (
            "failed to connect to the docker API at unix:///x.sock",
            "permission denied while trying to connect to the Docker daemon",
            "invalid reference format",
        ):
            with self.subTest(reason=reason):
                docker = _FakeDocker()
                docker.lookup_error = reason
                with self.assertRaises(DockerError) as raised:
                    self._ensure(docker)
                self.assertIn(reason, str(raised.exception))
                self.assertIn("'py'", str(raised.exception))
                self.assertEqual(docker.ran("pull"), [])

    def test_a_failed_pull_gives_dockers_reason_even_with_output_off(self):
        for output in (TaskOutputTypes.ALL, TaskOutputTypes.NONE):
            with self.subTest(output=output):
                manager = DockerManager(Path("/project"), logger_stub)
                with patch("subprocess.run", _FakeDocker(pull_fails=True)):
                    with self.assertRaisesRegex(DockerError, "x: not found"):
                        manager.ensure_image_built(
                            _image_runner(),
                            make_process_runner(output, logger_stub),
                        )

    def test_a_failed_pull_names_the_runner_and_image(self):
        with self.assertRaises(DockerError) as raised:
            self._ensure(_FakeDocker(pull_fails=True))
        self.assertIn("'py'", str(raised.exception))
        self.assertIn(self.IMAGE, str(raised.exception))


if __name__ == "__main__":
    unittest.main()
