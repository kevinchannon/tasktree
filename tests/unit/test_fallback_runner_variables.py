"""
Which variables are evaluated for the runner that a config file gives.
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tasktree.parser import (
    DockerImageRunner,
    DockerRunner,
    HostRunner,
    Interpreter,
    NixRunner,
    Runner,
    parse_recipe,
)


class TestFallbackRunner(unittest.TestCase):
    """
    A config file's runner is not in the recipe, so its references count only
    because the parser is given it.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def write_recipe(self, content: str) -> Path:
        path = Path(self._tmp.name) / "tasktree.yaml"
        path.write_text(content, encoding="utf-8")
        return path

    RECIPE = (
        "variables:\n"
        '  tag: "3.20"\n'
        '  image: "alpine:{{ var.tag }}"\n'
        "  unused: x\n"
        "tasks:\n  t:\n    cmd: echo hi\n"
    )

    def evaluated_with(
        self, fallback_runner: Runner | None, prune: bool = True
    ) -> dict[str, str]:
        return parse_recipe(
            self.write_recipe(self.RECIPE),
            root_task="t",
            prune_unreachable=prune,
            fallback_runner=fallback_runner,
        ).evaluated_variables

    def test_nothing_is_evaluated_without_one(self):
        self.assertEqual(self.evaluated_with(None), {})

    def test_a_reference_in_its_own_field(self):
        runner = HostRunner(name="default", working_dir="{{ var.tag }}")
        self.assertEqual(self.evaluated_with(runner), {"tag": "3.20"})

    def test_a_reference_in_its_interpreter(self):
        runner = HostRunner(
            name="default",
            interpreter=Interpreter(cmd="bash", preamble="echo {{ var.tag }}"),
        )
        self.assertEqual(self.evaluated_with(runner), {"tag": "3.20"})

    def test_a_reference_in_a_container_field(self):
        runner = DockerImageRunner(name="default", env_vars={"TAG": "{{ var.tag }}"})
        self.assertEqual(self.evaluated_with(runner), {"tag": "3.20"})

    def test_a_reference_in_what_a_runner_is_built_from(self):
        for runner in (
            DockerRunner(name="default", dockerfile="{{ var.tag }}/Dockerfile"),
            DockerRunner(name="default", context="{{ var.tag }}"),
            NixRunner(name="default", flake="./{{ var.tag }}"),
        ):
            with self.subTest(runner=runner):
                self.assertEqual(self.evaluated_with(runner), {"tag": "3.20"})

    def test_a_variable_that_uses_another(self):
        runner = DockerImageRunner(name="default", image="{{ var.image }}")
        self.assertEqual(
            self.evaluated_with(runner), {"tag": "3.20", "image": "alpine:3.20"}
        )

    def test_its_values_count_only_for_a_task_that_runs_in_it(self):
        with patch.dict(os.environ, {"TT_TEST_PORT": "80"}):
            recipe = parse_recipe(
                self.write_recipe(self.RECIPE),
                root_task="t",
                prune_unreachable=True,
                fallback_runner=DockerImageRunner(
                    name="default",
                    image="{{ var.image }}",
                    ports=["{{ env.TT_TEST_PORT }}:80"],
                ),
            )
            self.assertEqual(
                recipe.referenced_values("t", "default"),
                {
                    "var.image": "alpine:3.20",
                    "var.tag": "3.20",
                    "env.TT_TEST_PORT": "80",
                },
            )
            self.assertEqual(recipe.referenced_values("t", "other"), {})

    def test_without_pruning(self):
        runner = HostRunner(name="default", working_dir="{{ var.tag }}")
        self.assertEqual(self.evaluated_with(runner, prune=False), {"tag": "3.20"})

    def test_its_eval_variable_keeps_the_recipes_default_runner(self):
        """An 'eval:' runs in the default runner's shell, so that must survive."""
        windows = sys.platform == "win32"
        shell = '{ cmd: "cmd.exe /c", ext: .bat }' if windows else "bash"
        path = self.write_recipe(
            "variables:\n  v: { eval: echo hi }\n"
            "runners:\n  default: main\n"
            f"  main: {{ interpreter: {shell} }}\n  other: {{ working_dir: . }}\n"
            "tasks:\n  t:\n    runner: other\n    cmd: echo hi\n"
        )
        recipe = parse_recipe(
            path,
            root_task="t",
            prune_unreachable=True,
            fallback_runner=HostRunner(name="default", working_dir="{{ var.v }}"),
        )
        self.assertEqual(recipe.default_runner, "main")


if __name__ == "__main__":
    unittest.main()
