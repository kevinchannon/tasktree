"""E2E tests for the folders that containerised tasks run in."""

import os
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from . import is_docker_available, run_tasktree_cli


class TestDockerWorkingDir(unittest.TestCase):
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

    def _run(self, task: str) -> str:
        result = run_tasktree_cli([task], cwd=self.project)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def test_a_folder_that_only_the_container_has(self):
        (self.project / "tasktree.yaml").write_text("""
runners:
  tmp: { type: containerised, engine: docker, image: "alpine:latest", working_dir: /tmp }
tasks:
  main:
    runner: tmp
    args: [{ folder: { default: only-there } }]
    working_dir: "{{ arg.folder }}"
    cmd: pwd
""")
        self.assertIn("/tmp/only-there\n", self._run("main"))
        self.assertFalse((self.project / "only-there").exists())

    def test_the_output_of_a_dependency_in_another_folder(self):
        (self.project / "tasktree.yaml").write_text("""
runners:
  default: alpine
  alpine: { type: containerised, engine: docker, image: "alpine:latest" }
tasks:
  first:
    working_dir: sub
    inputs: [in.txt]
    outputs: [out.txt]
    cmd: cp in.txt out.txt
  main:
    deps: [first]
    cmd: cat sub/out.txt
""")
        source = self.project / "sub" / "in.txt"
        source.parent.mkdir()
        source.write_text("one")
        self.assertIn("Running: main", self._run("main"))
        self.assertNotIn("Running: main", self._run("main"))

        source.write_text("two")
        # Containers report whole seconds, so the output has to be later by one
        later = time.time() + 5
        os.utime(source, (later, later))
        time.sleep(1.1)
        self.assertIn("Running: main", self._run("main"))


if __name__ == "__main__":
    unittest.main()
