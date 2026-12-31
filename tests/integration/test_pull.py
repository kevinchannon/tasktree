"""Integration tests for 'tt --pull-runners', with Docker replaced."""

import os
import re
import shlex
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from typer.testing import CliRunner

from helpers.logging import logger_stub
from tasktree.cli import app
from tasktree.docker import DockerError, ImageContent, PulledImage
from tasktree.executor import Executor
from tasktree.parser import get_recipe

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


OLD = ImageContent("sha256:" + "a" * 64)
NEW = ImageContent("sha256:" + "b" * 64)
PULLED = PulledImage("full/name:tag", None, NEW)


class PullTestCase(unittest.TestCase):
    def setUp(self):
        original_cwd = os.getcwd()
        tmpdir = TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        # Cleanups run in reverse, and Windows cannot delete the current directory
        self.addCleanup(os.chdir, original_cwd)
        os.chdir(tmpdir.name)

        # The configs of whoever runs the tests must not matter
        for level in ("user", "machine"):
            config_path = patch(
                f"tasktree.config.get_{level}_config_path",
                return_value=Path(tmpdir.name) / level / "config.yml",
            )
            config_path.start()
            self.addCleanup(config_path.stop)

    def _pull(self, recipe: str, *args: str, **docker):
        Path("tasktree.yaml").write_text(recipe, encoding="utf-8")
        with patch("tasktree.cli_commands.pull_runners.pull_image", **docker) as pull:
            result = CliRunner().invoke(app, ["--pull-runners", *args])
        return result, [call.args[:2] for call in pull.call_args_list]


class TestPull(PullTestCase):
    def test_pulls_the_image_of_each_runner_that_names_one(self):
        result, pulled = self._pull(
            RECIPE,
            side_effect=lambda image, *_: PulledImage(
                f"docker.io/library/{image}", OLD, NEW
            ),
        )

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(
            pulled, [("python:3.12-slim", ""), ("alpine:latest", "linux/arm64")]
        )
        self.assertEqual(
            result.stdout.splitlines(),
            [
                "docker.io/library/python:3.12-slim             aaaaaaaa -> bbbbbbbb",
                "docker.io/library/alpine:latest (linux/arm64)  aaaaaaaa -> bbbbbbbb",
            ],
        )
        self.assertFalse(Path("out.txt").exists(), "A task ran")

    def test_a_long_name_stays_on_one_line(self):
        name = "harbor.example.com/" + "team/" * 30 + "toolchain:1.4"
        result, _ = self._pull(
            RECIPE, "py", return_value=PulledImage(name, None, NEW)
        )

        self.assertEqual(result.stdout, f"{name}  (none) -> bbbbbbbb\n")

    def test_a_failed_pull_is_an_error(self):
        result, _ = self._pull(RECIPE, side_effect=DockerError("manifest [unknown]"))

        self.assertEqual(result.exit_code, 1)
        self.assertIn("manifest [unknown]", result.output)

    def test_a_tag_that_is_the_name_of_an_emoji_is_shown_as_it_is(self):
        message = "Failed to pull app:new: not found"
        result, _ = self._pull(RECIPE, side_effect=DockerError(message))

        self.assertIn(message, result.output)

    def test_an_invalid_image_is_an_error_and_is_not_pulled(self):
        for image in ("[a, b]", "--all-tags"):
            with self.subTest(image=image):
                recipe = RECIPE.replace("python:3.12-slim", image)
                result, pulled = self._pull(recipe, "py")

                self.assertEqual(result.exit_code, 1)
                self.assertEqual(pulled, [])

    def test_a_name_that_yaml_does_not_read_as_text_is_an_error(self):
        recipe = RECIPE.replace("  py:", "  no:")
        result, pulled = self._pull(recipe, return_value=PULLED)

        self.assertEqual(result.exit_code, 1)
        self.assertIn("Put it in quotes", result.output)
        self.assertEqual(pulled, [("alpine:latest", "linux/arm64")])

    def test_no_recipe_is_an_error(self):
        result = CliRunner().invoke(app, ["--pull-runners"])

        self.assertEqual(result.exit_code, 1)
        self.assertIn("No recipe file found", result.output)


class TestPullOutput(PullTestCase):
    def _line(self, old, new, image: str = "alpine:latest") -> str:
        recipe = f"""
runners:
  box: {{ type: containerised, engine: docker, image: "{image}" }}
"""
        result, _ = self._pull(recipe, return_value=PulledImage("name", old, new))
        self.assertEqual(result.exit_code, 0, result.output)
        return re.sub(" {2,}", "  ", result.stdout)

    def test_rows_are_aligned_except_for_a_pinned_image(self):
        pin = "alpine@sha256:" + "c" * 64
        recipe = f"""
runners:
  box: {{ type: containerised, engine: docker, image: alpine }}
  pinned: {{ type: containerised, engine: docker, image: "{pin}" }}
  builder: {{ type: containerised, engine: docker, dockerfile: Dockerfile }}
"""
        names = {"alpine": "docker.io/library/alpine:latest"}
        result, _ = self._pull(
            recipe,
            side_effect=lambda image, *_: PulledImage(names.get(image, image), OLD, NEW),
        )

        self.assertEqual(
            result.stdout.splitlines(),
            [
                "docker.io/library/alpine:latest  aaaaaaaa -> bbbbbbbb",
                f"{pin}  pinned at cccccccc",
                "Runner 'builder'                 Locally defined",
            ],
        )

    def test_the_name_shown_is_the_one_docker_gives(self):
        recipe = "runners: { box: { type: containerised, engine: docker, image: tool } }"
        name = "registry.example.com/mirror/somewhere/else/tool:latest"
        result, _ = self._pull(recipe, return_value=PulledImage(name, OLD, NEW))

        self.assertEqual(result.stdout, f"{name}  aaaaaaaa -> bbbbbbbb\n")

    def test_versions_are_shown_where_they_are_known(self):
        new = ImageContent(NEW.id, "0.9.31")

        self.assertEqual(
            self._line(ImageContent(OLD.id, "0.9.30"), new),
            "name  aaaaaaaa (0.9.30) -> bbbbbbbb (0.9.31)\n",
        )
        self.assertEqual(self._line(OLD, new), "name  aaaaaaaa -> bbbbbbbb (0.9.31)\n")
        self.assertEqual(self._line(None, new), "name  (none) -> bbbbbbbb (0.9.31)\n")

    def test_an_unchanged_image_needs_no_update(self):
        content = ImageContent(NEW.id, "24.04")

        self.assertEqual(
            self._line(content, content),
            "name  no update needed. bbbbbbbb (24.04) is latest\n",
        )

    def test_a_pinned_image_shows_the_digest_from_its_pin(self):
        pin = "alpine:3.20@sha256:" + "c" * 64
        for old in (None, NEW):
            with self.subTest(old=old):
                self.assertEqual(
                    self._line(old, ImageContent(NEW.id, "3.20"), pin),
                    "name  pinned at cccccccc (3.20)\n",
                )

    def test_a_dockerfile_runner_is_locally_defined(self):
        recipe = """
runners:
  builder: { type: containerised, engine: docker, dockerfile: Dockerfile }
  shell: { interpreter: bash }
"""
        for args in ([], ["builder"]):
            with self.subTest(args=args):
                result, pulled = self._pull(recipe, *args)

                self.assertEqual(result.exit_code, 0, result.output)
                self.assertEqual(result.stdout, "Runner 'builder'  Locally defined\n")
                self.assertEqual(pulled, [])


    def test_a_nix_runner_says_how_to_update_it(self):
        recipe = """
runners:
  dev: { type: nix, flake: . }
  shell: { interpreter: bash }
"""
        for args in ([], ["dev"]):
            with self.subTest(args=args):
                result, pulled = self._pull(recipe, *args)

                self.assertEqual(result.exit_code, 0, result.output)
                self.assertEqual(
                    result.stdout,
                    "Runner 'dev'  Nix flake. Run 'nix flake update' to update it\n",
                )
                self.assertEqual(pulled, [])


class TestPullOneRunner(PullTestCase):
    def test_pulls_only_that_runners_image(self):
        result, pulled = self._pull(RECIPE, "arm", return_value=PULLED)

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(pulled, [("alpine:latest", "linux/arm64")])

    def test_a_runner_without_an_image_is_not_an_error(self):
        result, pulled = self._pull(RECIPE, "shell")

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(
            result.stdout,
            "Runner 'shell' does not use a container image. Nothing pulled\n",
        )
        self.assertEqual(pulled, [])

    def test_an_unknown_runner_is_an_error(self):
        for name in ("nope", "default"):
            with self.subTest(name=name):
                result, pulled = self._pull(RECIPE, name)

                self.assertEqual(result.exit_code, 1)
                self.assertIn(f"Unknown runner: '{name}'", result.output)
                self.assertEqual(pulled, [])

    def test_more_than_one_name_is_an_error(self):
        result, pulled = self._pull(RECIPE, "py", "arm")

        self.assertEqual(result.exit_code, 1)
        self.assertIn("--pull-runners takes at most one runner", result.output)
        self.assertEqual(pulled, [])


class TestPullTemplates(PullTestCase):
    def _recipe(self, image: str, variables: str, others: str = "") -> str:
        return f"""
variables:
{variables}
runners:
  box:
    type: containerised
    engine: docker
    image: "{image}"
    platform: "linux/{{{{ var.arch }}}}"
{others}
"""

    def test_image_and_platform_are_filled_in(self):
        recipe = self._recipe(
            "{{ var.registry }}/{{ env.TT_TEST_NAME }}:1",
            "  arch: arm64\n  host: example.com\n  registry: '{{ var.host }}/team'",
        )
        with patch.dict(os.environ, {"TT_TEST_NAME": "tool"}):
            result, pulled = self._pull(recipe, return_value=PULLED)

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(pulled, [("example.com/team/tool:1", "linux/arm64")])

    def test_only_the_variables_an_image_uses_are_evaluated(self):
        recipe = self._recipe(
            "alpine:{{ var.tag }}",
            "  arch: arm64\n"
            "  tag: { eval: 'echo 3.20' }\n"
            "  unrelated: { eval: 'echo ran > unrelated.txt' }",
        )
        result, pulled = self._pull(recipe, return_value=PULLED)

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(pulled, [("alpine:3.20", "linux/arm64")])
        self.assertFalse(Path("unrelated.txt").exists())

    def test_defects_elsewhere_do_not_stop_the_pull(self):
        recipe = self._recipe(
            "alpine:latest",
            "  arch: arm64\n  broken: { nonsense: 1 }",
            """
  gone:
    type: containerised
    engine: docker
    dockerfile: no/such/Dockerfile
    context: .
  wrong: { volumes: 3 }
tasks:
  bad: { cmd: 'echo {{ var.undefined }}', deps: [missing], colour: red }
""",
        )
        result, pulled = self._pull(recipe, return_value=PULLED)

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(len(pulled), 1)

    def test_a_template_that_cannot_be_filled_in_is_an_error(self):
        for image, reason in (
            ("{{ var.missing }}", "missing"),
            ("{{ arg.tag }}", "arg.tag"),
        ):
            with self.subTest(image=image):
                recipe = self._recipe(image, "  arch: arm64")
                result, pulled = self._pull(recipe)

                self.assertEqual(result.exit_code, 1)
                self.assertIn("box", result.output)
                self.assertIn(reason, result.output)
                self.assertEqual(pulled, [])

    def test_nothing_is_evaluated_if_a_variable_it_uses_is_not_valid(self):
        recipe = self._recipe(
            "alpine:{{ var.tag }}",
            "  tag: { eval: 'echo ran > ran.txt' }\n  arch: { nonsense: 1 }",
        )
        result, _ = self._pull(recipe)

        self.assertEqual(result.exit_code, 1)
        self.assertFalse(Path("ran.txt").exists())


class TestPullSeveral(PullTestCase):
    def _recipe(self, variables: str = "", **runners: str) -> str:
        lines = "\n".join(
            f"  {name}: {{ type: containerised, engine: docker, {fields} }}"
            for name, fields in runners.items()
        )
        return f"variables: {{ {variables} }}\nrunners:\n{lines}\n"

    def test_a_shared_image_is_pulled_once_for_each_platform(self):
        recipe = self._recipe(
            one="image: alpine",
            two="image: 'alpine:latest'",
            three="image: alpine, volumes: ['.:/work']",
            arm="image: alpine, platform: linux/arm64",
            other="image: 'alpine:3.20'",
        )
        result, pulled = self._pull(recipe, return_value=PULLED)

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(
            pulled,
            [("alpine", ""), ("alpine", "linux/arm64"), ("alpine:3.20", "")],
        )
        self.assertEqual(len(result.stdout.splitlines()), 3)

    def test_a_failure_does_not_stop_the_rest(self):
        def pull(image, *_):
            if image == "gone":
                raise DockerError("Failed to pull gone: not found")
            return PULLED

        recipe = self._recipe(
            invalid="image: [a, b]",
            template="image: '{{ var.missing }}'",
            option="image: --all-tags",
            gone="image: gone",
            gone_too="image: gone",
            good="image: alpine",
        )
        result, pulled = self._pull(recipe, side_effect=pull)

        self.assertEqual(result.exit_code, 1)
        self.assertEqual(pulled, [("gone", ""), ("alpine", "")])
        self.assertIn("runners.invalid", result.output)
        self.assertIn("Runner 'template'", result.output)
        self.assertIn("Runner 'option'", result.output)
        self.assertEqual(result.output.count("Failed to pull gone: not found"), 1)
        self.assertIn("full/name:tag", result.output)

    def test_an_eval_that_runners_share_runs_once(self):
        recipe = self._recipe(
            "tag: { eval: 'echo ran >> ran.txt && echo 3.20' }",
            one="image: 'alpine:{{ var.tag }}'",
            two="image: 'busybox:{{ var.tag }}'",
        )
        result, pulled = self._pull(recipe, return_value=PULLED)

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(pulled, [("alpine:3.20", ""), ("busybox:3.20", "")])
        self.assertEqual(Path("ran.txt").read_text().split(), ["ran"])


class TestPullInlineAndImportedRunners(PullTestCase):
    IMAGE = "type: containerised, engine: docker, image"

    def _write(self, path: str, text: str) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(text, encoding="utf-8")

    def test_inline_runners_are_shown_by_the_name_of_their_task(self):
        recipe = f"""
tasks:
  lint: {{ cmd: x, runner: {{ {self.IMAGE}: alpine }} }}
  secret: {{ cmd: x, private: true, runner: {{ {self.IMAGE}: "tool:1" }} }}
  build:
    cmd: x
    runner: {{ type: containerised, engine: docker, dockerfile: Dockerfile }}
  nix: {{ cmd: x, runner: {{ type: nix, flake: . }} }}
  bad: {{ cmd: x, runner: {{ {self.IMAGE}: "{{{{ var.missing }}}}" }} }}
  worse: {{ cmd: x, runner: {{ {self.IMAGE}: --all-tags }} }}
  plain: {{ cmd: x }}
"""
        result, pulled = self._pull(recipe, return_value=PULLED)

        self.assertEqual(result.exit_code, 1)
        self.assertEqual(pulled, [("alpine", ""), ("tool:1", "")])
        self.assertRegex(result.output, "Task 'build' +Locally defined")
        self.assertRegex(result.output, "Task 'nix' +Nix flake")
        self.assertIn("Task 'bad': ", result.output)
        self.assertIn("Task 'worse': ", result.output)
        self.assertNotIn("__inline__", result.output)

    def test_a_mistake_in_an_inline_runner_says_which_task_has_it(self):
        recipe = f"tasks: {{ lint: {{ cmd: x, runner: {{ {self.IMAGE}: 3 }} }} }}"
        result, pulled = self._pull(recipe)

        self.assertEqual(result.exit_code, 1)
        self.assertIn("tasks.lint.runner", result.output)
        self.assertEqual(pulled, [])

    def test_a_mistake_in_the_rest_of_the_task_does_not_matter(self):
        recipe = f"tasks: {{ lint: {{ nonsense: 1, runner: {{ {self.IMAGE}: a }} }} }}"
        result, pulled = self._pull(recipe, return_value=PULLED)

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(pulled, [("a", "")])

    def test_imports_contribute_pinned_and_inline_runners(self):
        self._write(
            "sub/build.yaml",
            f"""
imports: [{{ file: deep/tools.yaml, as: tools }}]
variables: {{ tag: "3.20" }}
runners:
  pinned: {{ {self.IMAGE}: "alpine:{{{{ var.tag }}}}" }}
  unpinned: {{ {self.IMAGE}: not-part-of-the-recipe }}
tasks:
  one: {{ cmd: x, runner: pinned, pin_runner: true }}
  two: {{ cmd: x, runner: unpinned }}
  three: {{ cmd: x, runner: {{ {self.IMAGE}: "busybox:{{{{ var.tag }}}}" }} }}
""",
        )
        self._write(
            "sub/deep/tools.yaml",
            f"""
runners: {{ py: {{ {self.IMAGE}: "python:3.12-slim" }} }}
tasks: {{ run: {{ cmd: x, runner: py, pin_runner: true }} }}
""",
        )
        result, pulled = self._pull(
            "imports: [{ file: sub/build.yaml, as: build }]", return_value=PULLED
        )

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertCountEqual(
            pulled, [("alpine:3.20", ""), ("busybox:3.20", ""), ("python:3.12-slim", "")]
        )


class TestPullOneImportedRunner(PullTestCase):
    def setUp(self):
        super().setUp()
        runners = """
runners:
  used: { type: containerised, engine: docker, image: "used:1" }
  other: { type: containerised, engine: docker, image: "other:1" }
tasks:
  one: { cmd: x, runner: used, pin_runner: true }
  two: { cmd: x, runner: other }
"""
        Path("sub/more tools").mkdir(parents=True)
        Path("sub/build.yaml").write_text(
            "imports: [{ file: more tools/tt.yaml, as: tools }]" + runners
        )
        Path("sub/more tools/tt.yaml").write_text(runners)
        self.recipe = "imports: [{ file: sub/build.yaml, as: build }]"

    def test_a_runner_of_a_pinned_task_is_pulled_by_its_full_name(self):
        for name in ("build.used", "build.tools.used"):
            with self.subTest(name=name):
                result, pulled = self._pull(self.recipe, name, return_value=PULLED)

                self.assertEqual(result.exit_code, 0, result.output)
                self.assertEqual(pulled, [("used:1", "")])

    def _suggested_arguments(self, name: str) -> list[str]:
        result, pulled = self._pull(self.recipe, name)

        self.assertEqual(result.exit_code, 1)
        self.assertEqual(pulled, [])
        self.assertIn(f"Unknown runner: '{name}'", result.output)
        return shlex.split(result.output.splitlines()[-1])

    def test_the_command_suggested_for_any_other_runner_works(self):
        for name in ("build.other", "build.tools.other"):
            with self.subTest(name=name):
                command, *args = self._suggested_arguments(name)
                self.assertEqual(command, "tt")

                with patch(
                    "tasktree.cli_commands.pull_runners.pull_image", return_value=PULLED
                ) as pull:
                    result = CliRunner().invoke(app, args)

                self.assertEqual(result.exit_code, 0, result.output)
                self.assertEqual(pull.call_args.args[0], "other:1")

    def test_nothing_is_suggested_for_a_runner_that_no_file_has(self):
        for name in ("build.nope", "nope.other", "other"):
            with self.subTest(name=name):
                result, _ = self._pull(self.recipe, name)

                self.assertEqual(result.exit_code, 1)
                self.assertNotIn("tt -T", result.output)


class TestPullConfigFileRunner(PullTestCase):
    IMAGE = "type: containerised, engine: docker, image"
    CONFIG = f"runners: {{ default: {{ {IMAGE}: 'from-config:1' }} }}"
    RUNNERS = f"""
interpreters: {{ py: python3 }}
runners:
  box: {{ {IMAGE}: "box:1" }}
  shell: {{ interpreter: bash }}
"""

    def _write_config(self, text: str = CONFIG, path: str = ".tasktree-config.yml"):
        Path(path).parent.mkdir(exist_ok=True)
        Path(path).write_text(text, encoding="utf-8")

    def _executor_uses_the_config(self) -> bool:
        recipe = get_recipe(logger_stub)
        executor = Executor(recipe, Mock(), logger_stub, Mock())
        return any(
            executor.resolve_environment(task).runner_name == "default"
            for task in recipe.tasks.values()
        )

    def test_it_is_pulled_exactly_when_a_task_would_use_it(self):
        self._write_config()
        box_is_default = self.RUNNERS + "  default: box\n"
        shell_is_default = self.RUNNERS + "  default: shell\n"
        for runners, task, used in (
            (self.RUNNERS, "cmd: x", True),
            (self.RUNNERS, "cmd: x, private: true", True),
            (self.RUNNERS, "cmd: x, runner: box", False),
            (self.RUNNERS, "cmd: x, runner: { interpreter: sh }", False),
            (self.RUNNERS, "cmd: x, runner: {}", False),
            (box_is_default, "cmd: x", False),
            (box_is_default, "cmd: x, interpreter: py", True),
            (box_is_default, "cmd: x, interpreter: py, runner: box", False),
            (shell_is_default, "cmd: x, interpreter: py", False),
        ):
            with self.subTest(runners=runners, task=task):
                recipe = f"{runners}\ntasks: {{ one: {{ {task} }} }}"
                result, pulled = self._pull(recipe, return_value=PULLED)

                self.assertEqual(result.exit_code, 0, result.output)
                self.assertEqual(("from-config:1", "") in pulled, used)
                self.assertEqual(self._executor_uses_the_config(), used)

    def test_it_can_be_pulled_by_itself(self):
        self._write_config(
            f"runners: {{ default: {{ {self.IMAGE}: 'a:{{{{ var.tag }}}}', "
            "platform: linux/arm64 } }"
        )
        recipe = f"variables: {{ tag: v2 }}\n{self.RUNNERS}\ntasks: {{ one: {{ cmd: x }} }}"
        result, pulled = self._pull(recipe, "default", return_value=PULLED)

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(pulled, [("a:v2", "linux/arm64")])

    def test_asking_for_one_that_is_not_there_or_not_used_is_an_error(self):
        unused = f"{self.RUNNERS}\ntasks: {{ one: {{ cmd: x, runner: box }} }}"
        absent = "tasks: { one: { cmd: x } }"
        for config, recipe in ((self.CONFIG, unused), ("", absent)):
            with self.subTest(config=config):
                self._write_config(config)
                result, pulled = self._pull(recipe, "default")

                self.assertEqual(result.exit_code, 1)
                self.assertIn("Unknown runner: 'default'", result.output)
                self.assertIn("config file", result.output)
                self.assertEqual(pulled, [])

    def test_kinds_that_are_not_pulled(self):
        recipe = "tasks: { one: { cmd: x } }"
        docker = "type: containerised, engine: docker, dockerfile: Dockerfile"
        for definition, output in (
            (docker, "Runner 'default'  Locally defined"),
            ("type: nix, flake: .", "Runner 'default'  Nix flake."),
            ("interpreter: bash", ""),
        ):
            with self.subTest(definition=definition):
                self._write_config(f"runners: {{ default: {{ {definition} }} }}")
                result, pulled = self._pull(recipe)

                self.assertEqual(result.exit_code, 0, result.output)
                self.assertEqual(pulled, [])
                self.assertTrue(result.output.startswith(output), result.output)
                self.assertEqual(bool(result.output), bool(output))

        result, _ = self._pull(recipe, "default")
        self.assertIn("does not use a container image", result.output)

    def test_a_config_that_cannot_be_used_gives_way_to_the_next(self):
        self._write_config(path="user/config.yml")
        self._write_config("runners: { default: { image: 3 } }")
        result, pulled = self._pull("tasks: { one: { cmd: x } }", return_value=PULLED)

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Failed to load project config", result.output)
        self.assertEqual(pulled, [("from-config:1", "")])


if __name__ == "__main__":
    unittest.main()
