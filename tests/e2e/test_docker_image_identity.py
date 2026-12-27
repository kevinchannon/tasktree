"""E2E tests that a task runs in the image built for it, against real Docker."""

import shlex
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from helpers.docker import built_projects
from helpers.logging import logger_stub
from tasktree.docker import DockerManager
from tasktree.parser import DockerRunner
from tasktree.process_runner import TaskOutputTypes, make_process_runner

from . import is_docker_available, run_tasktree_cli


class TestDockerImageIdentity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not is_docker_available():
            raise RuntimeError(
                "Docker is not available or not running. "
                "E2E tests require Docker to be installed and the daemon to be running."
            )

    def setUp(self):
        tmpdir = TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        self.root = Path(tmpdir.name)

    def _build(self, project_root: Path) -> str:
        """
        Build a project's image as a new tt invocation would, and return its ID.
        """
        built_projects.add(project_root)
        runner = DockerRunner(name="shared", dockerfile="Dockerfile", context=".")
        _, image_id = DockerManager(project_root, logger_stub).ensure_image_built(
            runner, make_process_runner(TaskOutputTypes.NONE, logger_stub)
        )
        return image_id

    def test_an_unchanged_image_keeps_its_id(self):
        (self.root / "Dockerfile").write_text(
            "FROM alpine:latest\nRUN echo hello > /greeting\n"
        )

        self.assertEqual(self._build(self.root), self._build(self.root))

    def test_projects_whose_runners_share_a_name_keep_their_own_images(self):
        """
        Project 'one' has project 'two' build its image after 'one' has built its
        own, and before 'one' runs a task in it.
        """
        one = self._write_project("one")
        two = self._write_project("two")
        built_projects.add(two)

        result = run_tasktree_cli(["after-the-other"], cwd=one, timeout=180)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((two / "out.txt").read_text(), "two\n")
        self.assertEqual((one / "out.txt").read_text(), "one\n")
        self.assertEqual((one / "after.txt").read_text(), "one\n")

    def _write_project(self, name: str) -> Path:
        project = self.root / name
        project.mkdir()
        (project / "Dockerfile").write_text(
            f"FROM alpine:latest\nRUN echo {name} > /whoami\n"
        )
        tt = f"{shlex.quote(sys.executable)} -m tasktree.cli"
        (project / "tasktree.yaml").write_text(f"""
runners:
  shared:
    type: containerised
    engine: docker
    dockerfile: Dockerfile
    context: .
tasks:
  build:
    runner: shared
    outputs: [out.txt]
    cmd: cat /whoami > out.txt
  run-the-other:
    deps: [build]
    cmd: cd ../two && {tt} build
  after-the-other:
    deps: [run-the-other]
    runner: shared
    outputs: [after.txt]
    cmd: cat /whoami > after.txt
""")
        return project


if __name__ == "__main__":
    unittest.main()
