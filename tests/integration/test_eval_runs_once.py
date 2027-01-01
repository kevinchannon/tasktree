"""
Integration tests for the promise that each 'eval:' variable runs at most once
per command, and only if something uses it.
"""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from click.testing import Result
from typer.testing import CliRunner

from tasktree.cli import app

# No quotes in the commands, as echo prints them on Windows
RECIPE = """
variables:
  tag: { eval: echo tag >> ran.txt && echo v1 }
  name: "app-{{ var.tag }}"
  other: { eval: echo other >> ran.txt && echo v1 }
  unused: { eval: echo unused >> ran.txt && echo v1 }

tasks:
  first:
    desc: "Makes {{ var.tag }}"
    outputs: ["{{ var.name }}.txt"]
    cmd: echo {{ var.tag }} > {{ var.name }}.txt

  second:
    desc: "Uses {{ var.name }}"
    deps: [first]
    args:
      - tag: { default: "{{ var.tag }}" }
    cmd: echo {{ arg.tag }} {{ var.tag }} {{ var.name }} > out.txt

  both:
    cmd: echo {{ var.tag }} {{ var.other }} > out.txt
"""


class EvalCountTestCase(unittest.TestCase):
    def setUp(self):
        """
        Work in an empty project, with no one's config files.
        """
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(folder.name)
        for level in ("user", "machine"):
            config_path = patch(
                f"tasktree.config.get_{level}_config_path",
                return_value=Path(folder.name) / level / "config.yml",
            )
            config_path.start()
            self.addCleanup(config_path.stop)

    def _run(self, *args: str) -> tuple[Result, list[str]]:
        """
        The result of a command, and the variables whose commands it ran.
        """
        Path("ran.txt").unlink(missing_ok=True)
        result = CliRunner().invoke(app, args, env={"NO_COLOR": "1"})
        ran = Path("ran.txt")
        return result, sorted(ran.read_text().split()) if ran.exists() else []


class TestTasks(EvalCountTestCase):
    """
    Test running tasks, and the commands that only print them.
    """

    def setUp(self):
        super().setUp()
        Path("tasktree.yaml").write_text(RECIPE)

    def test_a_variable_that_is_used_in_many_places_runs_once(self):
        """
        Test the first run, one with less to do, and a forced one.
        """
        for args in (["second"], ["second"], ["--force", "second"], ["--only", "second"]):
            with self.subTest(args):
                result, ran = self._run(*args)

                self.assertEqual(result.exit_code, 0, result.output)
                self.assertEqual(Path("out.txt").read_text().strip(), "v1 v1 app-v1")
                self.assertEqual(ran, ["tag"])

    def test_commands_that_only_print_run_it_once(self):
        """
        Test each of them.
        """
        for args in (
            ["--list"],
            ["--show", "second"],
            ["--tree", "second"],
            ["second", "--help"],
        ):
            with self.subTest(args):
                result, ran = self._run(*args)

                self.assertEqual(result.exit_code, 0, result.output)
                self.assertEqual(ran, ["tag"])

    def test_variables_with_the_same_output_each_run(self):
        """
        Test that they are two variables, whatever their commands have in common.
        """
        result, ran = self._run("both")

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(ran, ["other", "tag"])


class TestRunnerCommands(EvalCountTestCase):
    """
    Test the commands that are about runners' images, with Docker replaced.
    """

    def _run_for_images(self, option: str, tag: str, *images: str) -> list[str]:
        """
        The variables whose commands were run for runners with these images.
        """
        runners = "".join(
            f'  r{i}: {{ type: containerised, engine: docker, image: "{image}" }}\n'
            for i, image in enumerate(images)
        )
        Path("tasktree.yaml").write_text(
            f"variables:\n  tag: {{ eval: {tag} }}\n"
            f"runners:\n{runners}tasks:\n  build: {{ cmd: echo }}\n"
        )
        with (
            patch("tasktree.cli_commands.pull_runners.pull_image"),
            patch("tasktree.cli_commands.check_runners.check_image"),
            patch("tasktree.cli_commands.check_runners.local_image_version"),
        ):
            return self._run(option)[1]

    def test_runs_once_for_all_the_runners(self):
        """
        Test with and without a runner that has a mistake in it, and with a
        command that fails.
        """
        works = "echo tag >> ran.txt && echo v1"
        fails = "echo tag >> ran.txt && exit 1"
        one, two = "x:{{ var.tag }}", "y:{{ var.tag }}"
        mistake = "z:{{ var.missing }}"
        for option in ("--pull-runners", "--check-runner-updates"):
            for tag, images in (
                (works, (one, two)),
                (works, (one, mistake, two)),
                (fails, (one, two)),
            ):
                with self.subTest(option=option, tag=tag, images=images):
                    self.assertEqual(
                        self._run_for_images(option, tag, *images), ["tag"]
                    )
