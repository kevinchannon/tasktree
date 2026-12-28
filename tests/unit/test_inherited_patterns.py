"""Unit tests for where the patterns inherited from a dependency are looked for."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from helpers.logging import logger_stub
from tasktree.executor import Executor
from tasktree.parser import DockerImageRunner, Recipe, Task
from tasktree.process_runner import make_process_runner


class TestInheritedPatterns(unittest.TestCase):
    def setUp(self):
        tmpdir = TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        self.root = Path(tmpdir.name)
        no_container = patch.dict(os.environ, {"TT_CONTAINERIZED_RUNNER": ""})
        no_container.start()
        self.addCleanup(no_container.stop)

    def _inherited(self, pattern="*.out", dependency=None, dependent=None):
        """The inputs of a task whose only ones are a dependency's outputs."""
        first = Task(name="first", cmd="", outputs=[pattern], **(dependency or {}))
        main = Task(name="main", cmd="", deps=["first"], **(dependent or {}))
        runners = {
            name: DockerImageRunner(name=name, image="x", working_dir=working_dir)
            for name, working_dir in (("plain", ""), ("work", "/work"), ("tmp", "/tmp"))
        }
        recipe = Recipe(
            tasks={"first": first, "main": main},
            project_root=self.root,
            recipe_path=self.root / "tasktree.yaml",
            runners=runners,
        )
        executor = Executor(recipe, Mock(), logger_stub, make_process_runner)
        return executor._get_all_inputs(main, {})

    def test_the_path_leads_from_one_folder_to_the_other(self):
        for folder, dependents_folder, expected in (
            (".", ".", "*.out"),
            ("sub", "sub", "*.out"),
            ("sub", "./sub/", "*.out"),
            ("sub", ".", "sub/*.out"),
            (".", "sub", "../*.out"),
            ("a/b", "a/c", "../b/*.out"),
        ):
            with self.subTest(folder=folder, dependents_folder=dependents_folder):
                inherited = self._inherited(
                    dependency={"working_dir": folder},
                    dependent={"working_dir": dependents_folder},
                )
                self.assertEqual(inherited, [expected])

    def test_an_absolute_pattern_is_unchanged(self):
        pattern = str(self.root / "made" / "a.out")
        inherited = self._inherited(pattern, dependency={"working_dir": "sub"})
        self.assertEqual(inherited, [pattern])

    def test_container_folders(self):
        for runner, dependents_runner, expected in (
            # Both in the project, which containers see at its own path
            ("plain", None, "sub/*.out"),
            (None, "plain", "sub/*.out"),
            # Both under one folder of the container
            ("work", "work", "sub/*.out"),
            # Nothing says how one leads to the other
            ("work", None, "*.out"),
            (None, "work", "*.out"),
            ("work", "tmp", "*.out"),
        ):
            with self.subTest(runner=runner, dependents_runner=dependents_runner):
                inherited = self._inherited(
                    dependency={"working_dir": "sub", "runner": runner or ""},
                    dependent={"runner": dependents_runner or ""},
                )
                self.assertEqual(inherited, [expected])

    def test_a_link_leads_to_the_parent_of_its_target(self):
        (self.root / "far" / "away").mkdir(parents=True)
        try:
            (self.root / "link").symlink_to(self.root / "far" / "away")
        except OSError:
            self.skipTest("Links cannot be created here")
        inherited = self._inherited(dependent={"working_dir": "link"})
        self.assertEqual(inherited, ["../../*.out"])


if __name__ == "__main__":
    unittest.main()
