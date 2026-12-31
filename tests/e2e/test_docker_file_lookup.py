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
    Test which changes to a containerised task's files make it run again.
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
class TestImageWithoutTheToolsForALookup(unittest.TestCase):
    """
    Test that a task in such an image succeeds, runs every time, and says why.
    """

    RECIPE = """\
runners:
  bare-{name}:
    type: containerised
    engine: docker
    dockerfile: Dockerfile
    context: .
    interpreter: busybox sh
tasks:
  build:
    runner: bare-{name}
    inputs: {inputs}
    outputs: [out.txt]
    cmd: echo run >> out.txt
"""

    SPOIL = {
        "sh": "rm /bin/sh",
        "find": "rm /usr/bin/find",
        "stat": "rm /bin/stat",
        "old": "rm /usr/bin/find && echo 'exit 1' > /usr/bin/find"
        " && chmod +x /usr/bin/find",
    }

    def _run_twice(self, name: str, inputs: str) -> str:
        """Run the task twice, check that it ran both times, and return the output."""
        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "in.txt").write_text("1")
            (root / "tasktree.yaml").write_text(
                self.RECIPE.format(name=name, inputs=inputs)
            )
            (root / "Dockerfile").write_text(
                f"FROM alpine:latest\nRUN {self.SPOIL[name]}\n"
            )
            for _ in range(2):
                result = run_tasktree_cli(["build"], cwd=root, timeout=120)
                output = " ".join((result.stdout + result.stderr).split())
                self.assertEqual(result.returncode, 0, output)
            self.assertEqual((root / "out.txt").read_text(), "run\nrun\n")
            return output

    def test_missing_tool(self):
        for name, missing in [
            ("find", "find"),
            ("stat", "stat"),
            ("sh", "sh"),
            ("old", "a version of find and stat with the options it needs"),
        ]:
            with self.subTest(name=name):
                output = self._run_twice(name, "[in.txt]")
                self.assertIn("'build' will run every time", output)
                self.assertIn(f"'bare-{name}' does not have {missing}.", output)

    def test_a_task_with_no_inputs_is_not_warned_about(self):
        """It runs every time whatever the image has."""
        self.assertNotIn("Warning", self._run_twice("find", "[]"))


def _run_in(image: str, options: list[str], argv: list[str], stdin: str) -> str:
    output = subprocess.run(
        ["docker", "run", "--rm", "-i", *options, image, *argv],
        check=True,
        input=stdin.encode("utf-8", errors="surrogateescape"),
        stdout=subprocess.PIPE,
    ).stdout
    return output.decode("utf-8", errors="surrogateescape")


@unittest.skipUnless(is_docker_available(), "Docker not available")
class TestPatternsInAContainer(unittest.TestCase):
    """
    Test that patterns mean in a container what they mean on the host.
    """

    # With the tools of BusyBox, of GNU, and of uutils
    IMAGES = ["alpine:latest", "python:3.11-slim", "ubuntu:26.04"]

    def _check(self, create, cases) -> None:
        for image in self.IMAGES:
            with self.subTest(image=image):
                self._check_in(image, create, cases)

    def _check_in(self, image: str, create, cases) -> None:
        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir).resolve()
            create(root)

            def run(argv: list[str], stdin: str) -> str:
                return _run_in(image, ["-v", f"{root}:{root}"], argv, stdin)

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

    def test_names_that_are_not_valid_text(self):
        """They are made in the container, as not every host allows them."""
        create = r"""
            mkdir /files && cd /files
            for byte in 376 377; do
              name=$(printf "x\\$byte.txt")
              echo 1 > "$name" && touch -d "@1$byte" "$name"
            done
            exec "$@"
        """
        times = [("\udcfe", 1376.0), ("\udcff", 1377.0)]
        both = {f"x{byte}.txt": time for byte, time in times}
        for image in self.IMAGES:
            with self.subTest(image=image):

                def run(argv: list[str], stdin: str) -> str:
                    return _run_in(image, [], ["sh", "-c", create, "sh", *argv], stdin)

                probe = RunnerProbe("/files", run)
                self.assertEqual(
                    probe.stat_patterns(["*.txt", "x\udcff*"]),
                    {"*.txt": both, "x\udcff*": {"x\udcff.txt": 1377.0}},
                )
                self.assertEqual(probe.existing_files(list(both)), set(both))

    def test_more_patterns_than_fit_in_a_windows_command(self):
        absent = [(f"a/fairly/long/path/to/absent-{i}.txt", []) for i in range(1000)]
        self.assertGreater(sum(len(pattern) for pattern, _ in absent), 32_767)

        self._check(create_files, [*absent, *CASES])


if __name__ == "__main__":
    unittest.main()
