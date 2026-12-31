"""E2E test of a containerised default runner that a config file gives."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from . import is_docker_available, run_tasktree_cli


class TestDockerConfigRunner(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not is_docker_available():
            raise RuntimeError(
                "Docker is not available or not running. "
                "E2E tests require Docker to be installed and the daemon to be running."
            )

    def test_its_image_can_use_a_variable_that_the_task_does_not_mention(self):
        with TemporaryDirectory() as tmpdir:
            project = Path(tmpdir)
            (project / ".tasktree-config.yml").write_text("""
runners:
  default:
    type: containerised
    engine: docker
    image: "alpine:{{ var.tag }}"
""")
            # Not 3.19: test_docker_image_runner.py pulls that for another platform
            (project / "tasktree.yaml").write_text("""
variables: { tag: "3.20" }
tasks:
  a: { cmd: cat /etc/alpine-release }
  b: { cmd: "echo {{ var.tag }}; cat /etc/alpine-release" }
""")
            for task in ("a", "b"):
                with self.subTest(task=task):
                    result = run_tasktree_cli([task], cwd=project, timeout=180)
                    self.assertEqual(
                        result.returncode, 0, result.stdout + result.stderr
                    )
                    self.assertRegex(result.stdout, r"(?m)^3\.20\.\d+$")

    def test_a_task_is_skipped_until_the_image_changes(self):
        with TemporaryDirectory() as tmpdir:
            project = Path(tmpdir)
            (project / "in.txt").write_text("in")
            (project / ".tasktree-config.yml").write_text("""
runners:
  default:
    type: containerised
    engine: docker
    image: "alpine:{{ var.tag }}"
""")

            def ran_with(tag: str) -> bool:
                (project / "tasktree.yaml").write_text(f"""
variables: {{ tag: "{tag}" }}
tasks:
  a:
    inputs: [in.txt]
    outputs: [out.txt]
    cmd: cat /etc/alpine-release > out.txt
""")
                result = run_tasktree_cli(["a"], cwd=project, timeout=180)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                return "Running: a" in result.stdout + result.stderr

            self.assertTrue(ran_with("3.20"))
            self.assertFalse(ran_with("3.20"))
            self.assertTrue(ran_with("latest"))


if __name__ == "__main__":
    unittest.main()
