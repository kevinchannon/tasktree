"""E2E test of 'tt --pull-runners' against real Docker and a real registry."""

import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from . import is_docker_available, run_tasktree_cli


class TestDockerPull(unittest.TestCase):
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

    def _pull(self, image: str) -> subprocess.CompletedProcess:
        return self._run_with_image(image, "--pull-runners")

    def _check(self, image: str) -> subprocess.CompletedProcess:
        return self._run_with_image(image, "--check-runner-updates")

    def _run_with_image(self, image: str, option: str) -> subprocess.CompletedProcess:
        (self.project / "tasktree.yaml").write_text(f"""
runners:
  box:
    type: containerised
    engine: docker
    image: {image}
""")
        return run_tasktree_cli([option], cwd=self.project, timeout=180)

    def test_reports_the_full_name_and_the_id_docker_has_afterwards(self):
        result = self._pull("alpine:latest")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        image_id = subprocess.run(
            ["docker", "image", "inspect", "--format", "{{.Id}}", "alpine:latest"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.removeprefix("sha256:")
        self.assertRegex(
            result.stdout,
            rf"^docker\.io/library/alpine:latest  .*\b{image_id[:8]}\b.*\n$",
        )

    def test_pulling_again_needs_no_update_and_a_pin_is_shown_as_one(self):
        self._pull("alpine:latest")
        self.assertIn("no update needed.", self._pull("alpine:latest").stdout)

        digest = subprocess.run(
            ["docker", "image", "inspect", "-f", "{{index .RepoDigests 0}}", "alpine:latest"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip().partition("@")[2]
        result = self._pull(f"alpine@{digest}")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            result.stdout,
            f"docker.io/library/alpine@{digest}  pinned at {digest[7:15]}\n",
        )

    def test_a_tag_that_does_not_exist_is_an_error_from_docker(self):
        result = self._pull("alpine:no-such-tag")

        self.assertEqual(result.returncode, 1)
        self.assertIn("alpine:no-such-tag", result.stdout + result.stderr)

    def test_an_image_that_was_just_pulled_is_up_to_date(self):
        self._pull("alpine:latest")
        result = self._check("alpine:latest")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertRegex(
            result.stdout,
            r"Up to date:\n  docker\.io/library/alpine:latest  [0-9a-f]{8}",
        )

    def test_an_image_that_cannot_be_checked_is_an_error_from_docker(self):
        result = self._check("alpine:no-such-tag")

        self.assertEqual(result.returncode, 1)
        self.assertRegex(
            result.stdout, r"Could not be checked:\n.*alpine:no-such-tag.*not found"
        )


if __name__ == "__main__":
    unittest.main()
