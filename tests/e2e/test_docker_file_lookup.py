"""E2E tests for looking up a containerised task's inputs and outputs."""

import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from helpers.globs import (
    CASES,
    LINK_CASES,
    ODD_NAME_CASES,
    create_files,
    create_links,
    create_oddly_named_files,
)
from tasktree.freshness import RunnerProbe

from . import is_docker_available, run_tasktree_cli

RECIPE = """\
runners:
  container:
    type: containerised
    engine: docker
    image: alpine:latest

tasks:
  build:
    runner: container
    inputs: [source.txt, "optional/*.txt", "src/**/*.{md,txt}"]
    outputs: ["out/{result,copy}.txt"]
    cmd: mkdir -p out && cp source.txt out/result.txt && cp source.txt out/copy.txt
"""


@unittest.skipUnless(is_docker_available(), "Docker not available")
class TestDockerFileLookup(unittest.TestCase):
    """
    Test that a pattern matching nothing is an answer, not an error.
    """

    def setUp(self):
        self._tmpdir = TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.project_root = Path(self._tmpdir.name)
        (self.project_root / "tasktree.yaml").write_text(RECIPE)
        (self.project_root / "source.txt").write_text("hello\n")

    def _build(self) -> None:
        result = run_tasktree_cli(["build"], cwd=self.project_root, timeout=120)
        self.assertEqual(
            result.returncode,
            0,
            f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}",
        )

    def test_task_is_up_to_date_when_an_input_pattern_matches_nothing(self):
        self._build()
        output = self.project_root / "out" / "result.txt"
        first_built = output.stat().st_mtime_ns

        self._build()

        self.assertEqual(output.stat().st_mtime_ns, first_built, "the task re-ran")

    def test_task_reruns_when_its_output_is_deleted(self):
        (self.project_root / "optional").mkdir()
        (self.project_root / "optional" / "extra.txt").write_text("extra\n")
        self._build()
        output = self.project_root / "out" / "result.txt"
        output.unlink()

        self._build()

        self.assertTrue(output.exists(), "the task did not re-run")

    def test_a_file_named_like_a_pattern(self):
        """It is not mistaken for deleted when it is there, and is noticed when not."""
        odd = self.project_root / "src" / "x[1].txt"
        odd.parent.mkdir()
        odd.write_text("1")
        output = self.project_root / "out" / "result.txt"
        self._build()
        first_built = output.stat().st_mtime_ns

        self._build()
        self.assertEqual(output.stat().st_mtime_ns, first_built)

        odd.unlink()
        self._build()
        self.assertNotEqual(output.stat().st_mtime_ns, first_built)

    def test_task_reruns_when_an_input_at_any_depth_changes(self):
        deep = self.project_root / "src" / "x" / "y" / "deep.txt"
        deep.parent.mkdir(parents=True)
        deep.write_text("1")
        self._build()
        output = self.project_root / "out" / "result.txt"
        first_built = output.stat().st_mtime_ns
        later = deep.stat().st_mtime + 10
        os.utime(deep, (later, later))

        self._build()

        self.assertNotEqual(output.stat().st_mtime_ns, first_built)


@unittest.skipUnless(is_docker_available(), "Docker not available")
class TestPatternsInAContainer(unittest.TestCase):
    """
    Test that patterns mean in a container what they mean on the host.
    """

    def _check(self, create, cases) -> None:
        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir).resolve()
            create(root)

            def run(argv: list[str]) -> str:
                mount = f"{root}:{root}"
                command = ["docker", "run", "--rm", "-v", mount, "alpine:latest"]
                output = subprocess.run(
                    command + argv, check=True, stdout=subprocess.PIPE
                ).stdout
                return output.decode("utf-8", errors="surrogateescape")

            result = RunnerProbe(str(root), run).stat_patterns(
                [pattern for pattern, _ in cases]
            )
            for pattern, expected in cases:
                with self.subTest(pattern=pattern):
                    self.assertEqual(sorted(result[pattern]), expected)

    def test_every_kind_of_pattern(self):
        self._check(create_files, CASES)

    @unittest.skipIf(os.name == "nt", "names Windows does not allow")
    def test_odd_names(self):
        self._check(create_oddly_named_files, ODD_NAME_CASES)

    def test_links(self):
        self._check(create_links, LINK_CASES)


if __name__ == "__main__":
    unittest.main()
