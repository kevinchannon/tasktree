"""E2E tests for a containerised runner that names an image."""

import subprocess
import unittest
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory

from . import is_docker_available, run_tasktree_cli


FOREIGN_IMAGE = "alpine:3.19"


def _server_architecture() -> str:
    result = subprocess.run(
        ["docker", "version", "--format", "{{.Server.Arch}}"],
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def _foreign_platform() -> str:
    return "linux/amd64" if _server_architecture() != "amd64" else "linux/arm64"


def _foreign_machine() -> str:
    return "x86_64" if _foreign_platform() == "linux/amd64" else "aarch64"


def _can_run_foreign_images() -> bool:
    if not is_docker_available():
        return False
    result = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--platform",
            _foreign_platform(),
            FOREIGN_IMAGE,
            "true",
        ],
        capture_output=True,
    )
    return result.returncode == 0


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

    def _write_uname_recipe(self, source: str, platform: str) -> None:
        (self.project / "tasktree.yaml").write_text(f"""
runners:
  box:
    type: containerised
    engine: docker
    {source}
    platform: {platform}

tasks:
  build:
    runner: box
    cmd: uname -m > out.txt
""")

    def test_the_native_platform_can_be_named_for_both_kinds_of_runner(self):
        (self.project / "Dockerfile").write_text("FROM alpine:latest\n")
        for source in ("image: alpine:latest", "dockerfile: Dockerfile"):
            with self.subTest(source=source):
                self._write_uname_recipe(source, f"linux/{_server_architecture()}")
                self._run_successfully()

    @unittest.skipUnless(_can_run_foreign_images(), "No emulation for other platforms")
    def test_another_platform_is_pulled_and_run(self):
        # A tag of its own: an older Docker keeps one platform under each
        self._write_uname_recipe(f"image: {FOREIGN_IMAGE}", _foreign_platform())
        self._run_successfully()

        self.assertEqual(self.out.read_text().strip(), _foreign_machine())

    def test_a_badly_formed_name_is_reported_without_trying_to_pull(self):
        self._write_recipe("Bad Name")

        result = self._run()

        self.assertNotEqual(result.returncode, 0)
        output = " ".join((result.stdout + result.stderr).split())
        self.assertIn("Could not look up image 'Bad Name'", output)
        self.assertIn("invalid reference format", output)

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
