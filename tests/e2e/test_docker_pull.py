"""E2E test of 'tt --pull' against real Docker and a real registry."""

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
        (self.project / "tasktree.yaml").write_text(f"""
runners:
  box:
    type: containerised
    engine: docker
    image: {image}
""")
        return run_tasktree_cli(["--pull"], cwd=self.project, timeout=180)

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
            rf"^docker\.io/library/alpine:latest  \S+ -> {image_id[:8]}\n$",
        )

    def test_a_tag_that_does_not_exist_is_an_error_from_docker(self):
        result = self._pull("alpine:no-such-tag")

        self.assertEqual(result.returncode, 1)
        self.assertIn("alpine:no-such-tag", result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
