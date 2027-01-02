"""E2E tests for ad hoc scripts that run in a container."""

import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from helpers.docker import built_projects, is_docker_available, remove_project_images
from tasktree.docker import project_tag_suffix

from . import run_tasktree_cli

BUILT = """
args: [{ name: { default: world } }]
runner: { type: containerised, engine: docker, dockerfile: Dockerfile }
"""


@unittest.skipUnless(is_docker_available(), "Docker not available")
class TestAdHocInDocker(unittest.TestCase):
    """
    Test a script with a Dockerfile beside it, run from another folder.
    """

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        self.here, self.there, self.scripts = (
            root / name for name in ("here", "there", "scripts")
        )
        for each in (self.here, self.there, self.scripts):
            each.mkdir()
        # With a space and a capital, which an image's name cannot have
        self.script = self.scripts / "My script"
        (self.scripts / "Dockerfile").write_text(
            "FROM alpine:latest\nRUN echo from-the-image > /made\n"
        )
        built_projects.add(self.scripts)
        self.addCleanup(remove_project_images, self.scripts)

    def _run(self, text: str, *args: str, cwd: Path | None = None):
        self.script.write_text(text)
        return run_tasktree_cli(
            ["-a", str(self.script), *args], cwd=cwd or self.here, timeout=120
        )

    def _images(self) -> list[str]:
        listed = subprocess.run(
            ["docker", "images", "--format", "{{.Repository}}"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.split()
        return [i for i in listed if i.endswith(project_tag_suffix(self.scripts))]

    def test_builds_one_image_wherever_it_is_run(self):
        """
        Test that nothing is said of it, and that the command can write to the
        folder that it is run in.
        """
        for folder in (self.here, self.there):
            with self.subTest(folder.name):
                result = self._run(
                    BUILT + "cmd: cat /made; echo {{ arg.name }} | tee out.txt",
                    "Ann",
                    cwd=folder,
                )

                self.assertEqual(result.stdout.split(), ["from-the-image", "Ann"])
                self.assertEqual((result.returncode, result.stderr), (0, ""))
                self.assertEqual((folder / "out.txt").read_text().split(), ["Ann"])
        self.assertEqual(len(self._images()), 1)

    def test_exits_as_the_command_does(self):
        """
        Test that nothing is said about it.
        """
        result = self._run(BUILT + "cmd: exit 3")

        self.assertEqual((result.returncode, result.stdout, result.stderr), (3, "", ""))

    def test_reads_what_is_piped_to_it(self):
        """
        Test that standard input reaches the container.
        """
        self.script.write_text(BUILT + "cmd: sort")
        result = subprocess.run(
            [sys.executable, "-m", "tasktree.cli", "-a", str(self.script)],
            cwd=self.here,
            input="b\na\n",
            capture_output=True,
            text=True,
            timeout=120,
        )

        self.assertEqual(result.stdout.split(), ["a", "b"], result.stderr)

    def test_says_why_an_image_cannot_be_built(self):
        """
        Test that what Docker said is not lost, as it was not shown.
        """
        (self.scripts / "Dockerfile").write_text(
            "FROM alpine:latest\nRUN echo the-reason >&2 && false\n"
        )
        result = self._run(BUILT + "cmd: echo ran")

        self.assertEqual((result.returncode, result.stdout), (1, ""))
        self.assertIn("the-reason", result.stderr)
        self.assertNotIn("__inline__", result.stderr)

    def test_named_image(self):
        """
        Test one that exists, with the script's own interpreter, and one that
        does not.
        """
        runner = "runner: { type: containerised, engine: docker, image: %s }\n"
        found = self._run(
            runner % "alpine:latest" + "interpreter: awk -f\ncmd: BEGIN { print 6 * 7 }"
        )
        missing = self._run(runner % "tt-no-such-image:1" + "cmd: echo ran")

        self.assertEqual((found.stdout.split(), found.stderr), (["42"], ""))
        self.assertEqual(missing.stdout, "")
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("tt-no-such-image", missing.stderr)


@unittest.skipUnless(is_docker_available(), "Docker not available")
class TestInlineDockerfile(unittest.TestCase):
    """
    Test a normal task whose own runner has a Dockerfile.
    """

    def test_its_image_has_a_valid_name(self):
        """
        Test that it can be built, as the runner's name has two underscores
        after a dot.
        """
        with TemporaryDirectory() as folder:
            project = Path(folder)
            (project / "Dockerfile").write_text("FROM alpine:latest\n")
            (project / "tasktree.yaml").write_text(
                "tasks:\n"
                "  build:\n"
                "    runner: { type: containerised, engine: docker, dockerfile: Dockerfile }\n"
                "    cmd: echo built > out.txt\n"
            )
            self.addCleanup(remove_project_images, project)

            result = run_tasktree_cli(["build"], cwd=project, timeout=120)

            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual((project / "out.txt").read_text().split(), ["built"])


if __name__ == "__main__":
    unittest.main()
