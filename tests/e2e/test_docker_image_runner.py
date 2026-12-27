"""E2E tests for a containerised runner that names an image."""

import subprocess
import unittest
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory

from . import is_docker_available, run_tasktree_cli


class TestDockerImageRunner(unittest.TestCase):
    """
    Run tasks in a named image against real Docker.
    """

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
        self.project = Path(tmpdir.name)
        (self.project / "source.txt").write_text("data\n")
        self.out = self.project / "out.txt"

    def _write_recipe(self, image: str, pull: str = "missing") -> None:
        (self.project / "tasktree.yaml").write_text(f"""
variables:
  image: "{image}"

runners:
  box:
    type: containerised
    engine: docker
    image: "{{{{ var.image }}}}"
    pull: {pull}

tasks:
  build:
    runner: box
    inputs: [source.txt]
    outputs: [out.txt]
    cmd: cat source.txt /etc/alpine-release > out.txt
""")

    def _run(self) -> subprocess.CompletedProcess:
        return run_tasktree_cli(["build"], cwd=self.project, timeout=180)

    def _run_successfully(self) -> int:
        """Run the task and return when its output was last written."""
        result = self._run()
        self.assertEqual(
            result.returncode,
            0,
            f"Run failed:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}",
        )
        return self.out.stat().st_mtime_ns

    def test_runs_in_the_image_skips_when_fresh_and_reruns_on_a_new_image(self):
        self._write_recipe("alpine:latest")
        first = self._run_successfully()
        self.assertTrue(self.out.read_text().startswith("data\n"))

        self.assertEqual(self._run_successfully(), first, "Task re-ran while fresh")

        # Not pre-pulled by CI, so there this also pulls a missing image
        self._write_recipe("alpine:3.20")
        self.assertGreater(self._run_successfully(), first)
        self.assertIn("3.20", self.out.read_text())

    def test_a_local_image_is_used_and_new_content_under_its_name_reruns(self):
        tag = f"tt-e2e-image-{uuid.uuid4().hex[:12]}:local"
        self.addCleanup(subprocess.run, ["docker", "rmi", "-f", tag], capture_output=True)

        def build(dockerfile: str) -> None:
            subprocess.run(
                ["docker", "build", "-t", tag, "-"],
                input=dockerfile,
                text=True,
                check=True,
                capture_output=True,
            )

        build("FROM alpine:latest\n")
        self._write_recipe(tag)
        first = self._run_successfully()

        # The image is nowhere but here, so asking to pull it has to fail
        self._write_recipe(tag, pull="always")
        self.assertNotEqual(self._run().returncode, 0)
        self._write_recipe(tag)

        build("FROM alpine:latest\nRUN touch /changed\n")
        self.assertGreater(self._run_successfully(), first)

    def test_an_image_that_cannot_be_pulled_is_named_in_the_error(self):
        self._write_recipe("localhost:9/tasktree/absent:1")

        result = self._run()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            "Failed to pull image 'localhost:9/tasktree/absent:1'",
            " ".join((result.stdout + result.stderr).split()),
        )


if __name__ == "__main__":
    unittest.main()
