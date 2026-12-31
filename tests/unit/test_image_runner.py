"""
Unit tests for runners that name an image instead of a Dockerfile.
"""

import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import yaml
from helpers.logging import logger_stub
from helpers.rendering import runner_field_when_used

from tasktree.config import parse_config_file
from tasktree.docker import DockerError, DockerManager
from tasktree.executor import Executor
from tasktree.hasher import hash_runner_definition
from tasktree.interpreter import Interpreter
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
    def _task_hash(self, fields: dict, tag: str, other: str) -> str:
        """The hash of a task whose runner has the fields, given two variables."""
        recipe = {
            "variables": {"tag": tag, "other": other},
            "runners": {"box": {**DOCKER, **fields}},
            "tasks": {"t": {"runner": "box", "cmd": "echo"}},
        }
        with TemporaryDirectory() as tmpdir:
            for folder in ("a", "b"):
                (Path(tmpdir) / folder).mkdir()
                (Path(tmpdir) / folder / "Dockerfile").touch()
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text(yaml.safe_dump(recipe))
            parsed = parse_recipe(recipe_path, root_task="t")
            executor = Executor(
                parsed, StateManager(Path(tmpdir) / ".tasktree-state"), logger_stub, make_process_runner
            )
            return executor.task_hash(parsed.tasks["t"])

    def test_only_a_variable_that_the_runner_uses_changes_the_tasks_hash(self):
        for fields in (
            {"image": "python:{{ var.tag }}"},
            {"image": "alpine", "volumes": ["/{{ var.tag }}:/data"]},
            {
                "image": "alpine",
                "env_vars": {"TAG": "{% if var.tag == 'a' %}x{% endif %}"},
            },
            {"dockerfile": "{{ var.tag }}/Dockerfile"},
            {"dockerfile": "a/Dockerfile", "context": "{{ var.tag }}"},
        ):
            with self.subTest(fields=fields):
                before = self._task_hash(fields, tag="a", other="a")
                unrelated = self._task_hash(fields, tag="a", other="b")
                changed = self._task_hash(fields, tag="b", other="a")
                self.assertEqual(before, unrelated)
                self.assertNotEqual(before, changed)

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

            image = runner_field_when_used(recipe, recipe.runners["py"].image)
            self.assertEqual(image, "python:3.12-slim")

    @patch.dict(os.environ, {"ARCH": "arm64"})
    def test_platform_templates_are_filled_in(self):
        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "tasktree.yaml").write_text(
                "variables:\n"
                "  os: linux\n"
                "runners:\n"
                "  py:\n"
                "    type: containerised\n"
                "    engine: docker\n"
                "    image: a\n"
                '    platform: "{{ var.os }}/{{ env.ARCH }}"\n'
                "tasks:\n"
                "  t:\n"
                "    runner: py\n"
                "    cmd: echo\n"
            )
            recipe = parse_recipe(root / "tasktree.yaml")
            recipe.evaluate_variables("t")
            executor = Executor(
                recipe, StateManager(root / ".tasktree-state"), logger_stub, make_process_runner
            )

            rendered = executor._substitute_builtin_in_runner(
                recipe.runners["py"], {"task_name": "t"}
            )

            self.assertEqual(rendered.platform, "linux/arm64")

    def test_an_image_that_is_gone_counts_as_changed(self):
        executor = Executor(
            Recipe(tasks={}, project_root=Path("."), recipe_path=Path("t.yaml")),
            Mock(),
            logger_stub,
            make_process_runner,
        )
        cached = Mock(input_state={"_runner_image_fp_py": "[]"})

        with patch.object(
            executor, "_docker_env_for_top_level_task", return_value=_image_runner()
        ), patch.object(
            executor, "_get_effective_runner_name", return_value="py"
        ), patch("subprocess.run", _FakeDocker()):
            changed = executor._image_fingerprint_changed(
                Mock(),
                cached,
                make_process_runner(TaskOutputTypes.ALL, logger_stub),
            )

        self.assertTrue(changed)

    def test_a_task_reruns_only_if_the_id_of_its_image_changed(self):
        dockerfile_runner = DockerRunner(name="py", dockerfile="Dockerfile", context=".")
        for runner in (dockerfile_runner, _image_runner()):
            for current_id, expected in (("sha256:old", False), ("sha256:new", True)):
                with self.subTest(runner=type(runner).__name__, id=current_id):
                    executor = Executor(
                        Recipe(
                            tasks={}, project_root=Path("."), recipe_path=Path("t.yaml")
                        ),
                        Mock(),
                        logger_stub,
                        make_process_runner,
                    )
                    cached = Mock(input_state={"_runner_image_fp_py": "sha256:old"})

                    with patch.object(
                        executor, "_docker_env_for_top_level_task", return_value=runner
                    ), patch.object(
                        executor, "_get_effective_runner_name", return_value="py"
                    ), patch(
                        "subprocess.run", return_value=Mock(stdout=f"{current_id}\n")
                    ):
                        changed = executor._image_fingerprint_changed(
                            Mock(),
                            cached,
                            make_process_runner(TaskOutputTypes.ALL, logger_stub),
                        )

                    self.assertEqual(changed, expected)

    def test_the_image_that_runs_is_the_one_fingerprinted(self):
        dockerfile_runner = DockerRunner(name="py", dockerfile="Dockerfile", context=".")
        for runner, image in (
            (dockerfile_runner, "sha256:abc"),
            (_image_runner(), "python:3.12-slim"),
        ):
            with self.subTest(image=image):
                executor = Executor(
                    Recipe(tasks={}, project_root=Path("."), recipe_path=Path("t.yaml")),
                    Mock(),
                    logger_stub,
                    make_process_runner,
                )
                process_runner = make_process_runner(TaskOutputTypes.ALL, logger_stub)
                cached = Mock(input_state={"_runner_image_fp_py": "sha256:abc"})
                docker = Mock(return_value=Mock(stdout="sha256:abc\n"))

                with patch.object(
                    executor, "_docker_env_for_top_level_task", return_value=runner
                ), patch.object(
                    executor, "_get_effective_runner_name", return_value="py"
                ), patch("subprocess.run", docker):
                    executor._current_image_fingerprint(Mock(), process_runner)
                    changed = executor._image_fingerprint_changed(
                        Mock(), cached, process_runner
                    )

                self.assertFalse(changed)
                commands = [call.args[0] for call in docker.call_args_list]
                inspected = [cmd[-1] for cmd in commands if "inspect" in cmd]
                # A build also looks its ID up through the tag, before these two
                self.assertEqual(inspected[-2:], [image] * 2)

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
                recipe, StateManager(root / ".tasktree-state"), logger_stub, make_process_runner
            )
            runner = _image_runner(image="{{ env.REGISTRY }}/{{ tt.task_name }}")

            rendered = executor._substitute_builtin_in_runner(
                runner, {"task_name": "build"}
            )

            self.assertIsInstance(rendered, DockerImageRunner)
            self.assertEqual(rendered.image, "harbor.example.com/build")


class _FakeDocker:
    """Stands in for subprocess.run, holding no images."""

    def __init__(self):
        self.commands = []

    def __call__(self, cmd, **_kwargs):
        self.commands.append(cmd)
        if cmd[1:3] == ["image", "inspect"]:
            raise subprocess.CalledProcessError(1, cmd, stderr="No such image")
        return Mock(stdout="")


class TestImageRunnerImage(unittest.TestCase):
    IMAGE = "python:3.12-slim"

    def _ensure(self, docker, **fields):
        manager = DockerManager(Path("/project"), logger_stub)
        with patch("subprocess.run", docker):
            return manager.ensure_image_built(
                _image_runner(**fields),
                make_process_runner(TaskOutputTypes.ALL, logger_stub),
            )

    def test_pulling_is_left_to_docker_run(self):
        docker = _FakeDocker()
        self.assertEqual(self._ensure(docker), (self.IMAGE, ""))
        self.assertEqual([cmd[1] for cmd in docker.commands], ["--version"])

    def test_the_image_is_run_and_looked_into_by_its_name(self):
        docker = Mock(return_value=Mock(stdout=b""))
        manager = DockerManager(Path("/project"), logger_stub)
        process_runner = make_process_runner(TaskOutputTypes.ALL, logger_stub)

        with patch("subprocess.run", docker):
            manager.run_in_container(
                env=_image_runner(),
                cmd="true",
                working_dir=Path("/project"),
                container_working_dir=None,
                process_runner=process_runner,
                interpreter=Interpreter(cmd="sh"),
            )
            manager.capture_in_container(_image_runner(), ["true"], "", process_runner)

        commands = [call.args[0] for call in docker.call_args_list]
        runs = [cmd for cmd in commands if cmd[1] == "run"]
        self.assertEqual(len(runs), 2)
        for cmd in runs:
            self.assertIn(self.IMAGE, cmd)

    def test_a_blank_or_option_like_image_is_refused(self):
        for image in ("", "  ", "--privileged"):
            with self.subTest(image=image):
                with self.assertRaisesRegex(DockerError, "is not an image name"):
                    self._ensure(_FakeDocker(), image=image)


class TestRunnerPlatform(unittest.TestCase):
    def test_the_platform_reaches_the_container(self):
        manager = DockerManager(Path("/project"), logger_stub)
        flags = manager._base_run_flags(_image_runner(platform="linux/amd64"))
        self.assertEqual(flags[flags.index("--platform") + 1], "linux/amd64")

    def test_a_failed_lookup_is_not_retried_without_the_platform(self):
        commands = []

        def docker(cmd, **_kwargs):
            commands.append(cmd)
            raise subprocess.CalledProcessError(125, cmd, stderr="unknown flag")

        with patch("subprocess.run", docker):
            with self.assertRaisesRegex(DockerError, "unknown flag"):
                DockerManager.image_id("a", "linux/amd64")

        self.assertEqual(len(commands), 1)
        self.assertIn("--platform", commands[0])

    def test_only_a_set_platform_changes_the_hash(self):
        plain = _image_runner()
        self.assertNotIn("platform", plain.hash_fields())
        self.assertNotEqual(
            hash_runner_definition(plain),
            hash_runner_definition(_image_runner(platform="linux/amd64")),
        )


if __name__ == "__main__":
    unittest.main()
