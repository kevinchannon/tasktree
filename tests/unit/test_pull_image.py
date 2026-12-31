"""Unit tests for pulling an image and reporting what changed."""

import io
import subprocess
import unittest
from unittest.mock import Mock, patch

from rich.console import Console

from tasktree.console_logger import ConsoleLogger
from tasktree.docker import DockerError, pull_image
from tasktree.logging import LogLevel

OLD_ID = "sha256:" + "a" * 64
NEW_ID = "sha256:" + "b" * 64
FULL_NAME = "docker.io/library/python:3.12-slim"


class _FakeDocker:
    """Stands in for subprocess.run, with an image that has an update."""

    def __init__(self, present: bool = True, pull_error: str = ""):
        self.commands = []
        self._id = OLD_ID if present else ""
        self._pull_error = pull_error

    def __call__(self, cmd, **_kwargs):
        self.commands.append(cmd)
        if cmd[1] == "pull":
            if self._pull_error:
                raise subprocess.CalledProcessError(1, cmd, stderr=self._pull_error)
            self._id = NEW_ID
            return Mock(stdout=f"Status: Downloaded\n{FULL_NAME}\n")
        if not self._id:
            raise subprocess.CalledProcessError(1, cmd, stderr="No such image")
        return Mock(stdout=f"{self._id}\n")


class TestPullImage(unittest.TestCase):
    def test_gives_the_full_name_and_the_ids_before_and_after(self):
        with patch("subprocess.run", _FakeDocker()):
            pulled = pull_image("python:3.12-slim")

        self.assertEqual(
            (pulled.name, pulled.old_id, pulled.new_id), (FULL_NAME, OLD_ID, NEW_ID)
        )

    def test_an_image_that_was_not_present_has_no_old_id(self):
        with patch("subprocess.run", _FakeDocker(present=False)):
            self.assertEqual(pull_image("python:3.12-slim").old_id, "")

    def test_the_platform_reaches_every_command(self):
        docker = _FakeDocker()
        with patch("subprocess.run", docker):
            pull_image("python:3.12-slim", "linux/arm64")

        self.assertEqual(len(docker.commands), 3)
        for cmd in docker.commands:
            self.assertEqual(cmd[cmd.index("--platform") + 1], "linux/arm64")

    def test_a_failed_pull_gives_dockers_own_reason(self):
        with patch("subprocess.run", _FakeDocker(pull_error="manifest unknown\n")):
            with self.assertRaisesRegex(DockerError, "manifest unknown$"):
                pull_image("python:3.12-slim")

    def test_docker_not_being_installed_is_reported(self):
        with patch("subprocess.run", side_effect=FileNotFoundError):
            with self.assertRaisesRegex(DockerError, "not installed"):
                pull_image("python:3.12-slim")


class TestStatus(unittest.TestCase):
    def _shown(self, level: LogLevel, terminal: bool) -> str:
        out = io.StringIO()
        console = Console(file=out, force_terminal=terminal, width=80)
        with ConsoleLogger(console, level).status("Pulling it"):
            pass
        return out.getvalue()

    def test_is_shown_in_a_terminal(self):
        self.assertIn("Pulling it", self._shown(LogLevel.INFO, terminal=True))

    def test_leaves_nothing_in_piped_output(self):
        self.assertEqual(self._shown(LogLevel.INFO, terminal=False).strip(), "")

    def test_is_hidden_when_messages_are(self):
        self.assertEqual(self._shown(LogLevel.ERROR, terminal=True), "")


if __name__ == "__main__":
    unittest.main()
