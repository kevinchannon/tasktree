"""Unit tests for pulling an image and reporting what changed."""

import io
import json
import subprocess
import unittest
from unittest.mock import MagicMock, Mock, patch

from rich.console import Console

from helpers.logging import logger_stub
from tasktree.console_logger import ConsoleLogger
from tasktree.docker import DockerError, ImageContent, likely_full_name, pull_image
from tasktree.logging import LogLevel

OLD_ID = "sha256:" + "a" * 64
NEW_ID = "sha256:" + "b" * 64
FULL_NAME = "docker.io/library/python:3.12-slim"


# What Docker 29 printed for busybox:1.36. The second ID is the image's
# configuration, which is not a layer
PULL_OUTPUT = f"""3.12-slim: Pulling from library/python
821d9dafb26d: Pulling fs layer
93a1b2c3d4e5: Pulling fs layer
821d9dafb26d: Download complete
821d9dafb26d: Pull complete
f015501df97a: Download complete
93a1b2c3d4e5: Pull complete
Digest: {NEW_ID}
Status: Downloaded newer image for python:3.12-slim
{FULL_NAME}
"""


class _FakeDocker:
    """Stands in for Docker, with an image that has an update."""

    def __init__(
        self,
        present: bool = True,
        pull_error: str = "",
        config=None,
        pull_output: str = PULL_OUTPUT,
        old_architecture: str = "arm64",
    ):
        self.commands = []
        self._id = OLD_ID if present else ""
        self._pull_error = pull_error
        self._pull_output = pull_output
        self._config = config
        self._architecture = old_architecture

    def __enter__(self):
        self._patches = [
            patch("subprocess.run", self._inspect),
            patch("subprocess.Popen", self._pull),
        ]
        for each in self._patches:
            each.start()
        return self

    def __exit__(self, *_):
        for each in self._patches:
            each.stop()

    def _inspect(self, cmd, **_kwargs):
        self.commands.append(cmd)
        if not self._id:
            raise subprocess.CalledProcessError(1, cmd, stderr="No such image")
        details = {
            "Id": self._id,
            "Config": self._config,
            "Architecture": self._architecture,
        }
        return Mock(stdout=json.dumps(details))

    def _pull(self, cmd, **_kwargs):
        self.commands.append(cmd)
        process = MagicMock()
        process.__enter__.return_value = process
        process.returncode = 1 if self._pull_error else 0
        process.stdout = io.StringIO("" if self._pull_error else self._pull_output)
        process.stderr = io.StringIO(self._pull_error)
        if not self._pull_error:
            self._id = NEW_ID
            self._architecture = "arm64"
        return process


class TestPullImage(unittest.TestCase):
    def test_gives_the_full_name_and_the_ids_before_and_after(self):
        with _FakeDocker():
            pulled = pull_image("python:3.12-slim")

        self.assertEqual(
            (pulled.name, pulled.old, pulled.new),
            (FULL_NAME, ImageContent(OLD_ID), ImageContent(NEW_ID)),
        )

    def test_the_version_is_read_from_the_label_if_there_is_one(self):
        label = "org.opencontainers.image.version"
        for config, version in (
            ({"Labels": {label: "3.12.8"}}, "3.12.8"),
            ({"Labels": {"other": "x"}}, ""),
            ({"Labels": None}, ""),
            ({}, ""),
            (None, ""),
        ):
            with self.subTest(config=config):
                with _FakeDocker(config=config):
                    pulled = pull_image("python:3.12-slim")

                self.assertEqual(pulled.new.version, version)

    def test_an_image_that_was_not_present_has_no_old_content(self):
        with _FakeDocker(present=False):
            self.assertIsNone(pull_image("python:3.12-slim").old)

    def test_a_platform_that_is_known_but_not_downloaded_is_not_present(self):
        with _FakeDocker(old_architecture=""):
            pulled = pull_image("python:3.12-slim", "linux/s390x")

        self.assertEqual((pulled.old, pulled.new), (None, ImageContent(NEW_ID)))

    def test_the_platform_reaches_every_command(self):
        with _FakeDocker() as docker:
            pull_image("python:3.12-slim", "linux/arm64")

        self.assertEqual(len(docker.commands), 3)
        for cmd in docker.commands:
            self.assertEqual(cmd[cmd.index("--platform") + 1], "linux/arm64")

    def test_a_failed_pull_gives_dockers_own_reason(self):
        with _FakeDocker(pull_error="manifest unknown\n"):
            with self.assertRaisesRegex(DockerError, "manifest unknown$"):
                pull_image("python:3.12-slim")

    def _progress(self, output: str) -> list[tuple[int, int]]:
        seen = []
        with _FakeDocker(pull_output=output):
            pulled = pull_image("it", on_progress=lambda *count: seen.append(count))
        self.assertEqual(pulled.name, FULL_NAME)
        return seen

    def test_layers_are_counted_as_they_finish(self):
        self.assertEqual(
            self._progress(PULL_OUTPUT), [(0, 1), (0, 2), (1, 2), (2, 2)]
        )

    def test_output_that_is_not_understood_only_loses_the_count(self):
        output = f"fetching...\nabc: Pull complete\n: : :\n\n{FULL_NAME}\n"

        self.assertEqual(self._progress(output), [])

    def test_docker_not_being_installed_is_reported(self):
        with patch("subprocess.run", side_effect=FileNotFoundError):
            with self.assertRaisesRegex(DockerError, "not installed"):
                pull_image("python:3.12-slim")

    def test_a_docker_that_may_not_be_run_is_reported(self):
        with patch("subprocess.run", side_effect=PermissionError("not allowed")):
            with self.assertRaisesRegex(DockerError, "python:3.12-slim: not allowed"):
                pull_image("python:3.12-slim")

    def test_details_that_are_not_understood_are_an_error(self):
        with patch("subprocess.run", return_value=Mock(stdout="not JSON")):
            with self.assertRaisesRegex(DockerError, "python:3.12-slim"):
                pull_image("python:3.12-slim")


class TestLikelyFullName(unittest.TestCase):
    def test_fills_in_the_registry_and_tag_as_docker_does(self):
        digest = "@sha256:" + "c" * 64
        for image, full in (
            ("alpine", "docker.io/library/alpine:latest"),
            ("alpine:3.20", "docker.io/library/alpine:3.20"),
            ("astral/uv", "docker.io/astral/uv:latest"),
            ("ghcr.io/astral-sh/uv:1", "ghcr.io/astral-sh/uv:1"),
            ("localhost/tool", "localhost/tool:latest"),
            ("registry:5000/tool", "registry:5000/tool:latest"),
            ("alpine" + digest, "docker.io/library/alpine" + digest),
        ):
            with self.subTest(image=image):
                self.assertEqual(likely_full_name(image), full)


class TestStatus(unittest.TestCase):
    def _shown(self, level: LogLevel, terminal: bool) -> str:
        out = io.StringIO()
        console = Console(file=out, force_terminal=terminal, width=80)
        with ConsoleLogger(console, level).status("Pulling it"):
            pass
        return out.getvalue()

    def test_is_shown_in_a_terminal(self):
        self.assertIn("Pulling it", self._shown(LogLevel.INFO, terminal=True))

    def test_the_message_can_be_changed(self):
        out = io.StringIO()
        console = Console(file=out, force_terminal=True, width=80)
        with ConsoleLogger(console).status("Pulling it") as show:
            show("Pulling it (1/2 layers)")

        self.assertIn("(1/2 layers)", out.getvalue())

    def test_changing_a_message_that_is_not_shown_does_nothing(self):
        for logger in (ConsoleLogger(Console(), LogLevel.ERROR), logger_stub):
            with self.subTest(logger=logger):
                with logger.status("Pulling it") as show:
                    show("Pulling it (1/2 layers)")

    def test_leaves_nothing_in_piped_output(self):
        self.assertEqual(self._shown(LogLevel.INFO, terminal=False).strip(), "")

    def test_is_hidden_when_messages_are(self):
        self.assertEqual(self._shown(LogLevel.ERROR, terminal=True), "")


if __name__ == "__main__":
    unittest.main()
