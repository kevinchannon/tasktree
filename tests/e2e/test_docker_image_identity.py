"""E2E tests that a task runs in the image built for it, against real Docker."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from helpers.docker import built_projects
from helpers.logging import logger_stub
from tasktree.docker import DockerManager
from tasktree.parser import DockerRunner
from tasktree.process_runner import TaskOutputTypes, make_process_runner

from . import is_docker_available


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


if __name__ == "__main__":
    unittest.main()
