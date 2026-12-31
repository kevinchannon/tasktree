"""Unit tests for comparing an image with the one in its registry."""

import json
import subprocess
import unittest
from unittest.mock import Mock, patch

from tasktree.docker import (
    DockerError,
    ImageContent,
    check_image,
    local_image_version,
)

OLD = "sha256:" + "a" * 64
NEW = "sha256:" + "b" * 64
IMAGE_ID = "sha256:" + "d" * 64
FULL_NAME = "docker.io/library/python:3.12-slim"
LABEL = "org.opencontainers.image.version"

# As Docker 29 prints it: the fields of each platform are indented
REGISTRY_OUTPUT = f"""Name:      {FULL_NAME}
MediaType: application/vnd.oci.image.index.v1+json
Digest:    {NEW}

Manifests:
  Name:        {FULL_NAME}@{IMAGE_ID}
  MediaType:   application/vnd.oci.image.manifest.v1+json
  Platform:    linux/amd64
"""


def _config(version: str) -> dict:
    return {"config": {"Labels": {LABEL: version}}}


class _FakeDocker:
    """Stands in for the Docker commands that a check runs. None means failure."""

    def __init__(
        self,
        digests: list[str] | None = None,
        architecture: str = "arm64",
        registry: str | None = REGISTRY_OUTPUT,
        registry_image: dict | None = None,
        daemon: bool = True,
    ):
        self.commands = []
        self._local = None
        if digests is not None:
            self._local = json.dumps(
                {
                    "Id": IMAGE_ID,
                    "RepoDigests": [f"python@{digest}" for digest in digests],
                    "Architecture": architecture,
                    "Config": {"Labels": {LABEL: "1.0"}},
                }
            )
        self._registry = registry
        self._registry_image = registry_image and json.dumps(registry_image)
        self._daemon = "29.6.1" if daemon else None

    def _run(self, cmd, **_kwargs):
        self.commands.append(cmd)
        if cmd[1] == "version":
            output, error = self._daemon, "Cannot connect to the daemon"
        elif cmd[1] == "image":
            output, error = self._local, "No such image"
        elif "--format" in cmd:
            output, error = self._registry_image, "too many requests"
        else:
            output, error = self._registry, "manifest unknown\n"
        if output is None:
            raise subprocess.CalledProcessError(1, cmd, stderr=error)
        return Mock(stdout=output)

    def check(self, platform: str = ""):
        with patch("subprocess.run", self._run):
            return check_image("python:3.12-slim", platform)

    def asked_for_the_version(self) -> bool:
        return any("{{json .Image}}" in cmd for cmd in self.commands)


class TestCheckImage(unittest.TestCase):
    def test_an_image_with_the_registrys_digest_is_up_to_date(self):
        # A tag can move without changing the image, which then has both digests
        for digests in ([NEW], [OLD, NEW]):
            with self.subTest(digests=digests):
                docker = _FakeDocker(digests)
                checked = docker.check()

                self.assertEqual(checked.name, FULL_NAME)
                self.assertEqual(checked.present, ImageContent(NEW, "1.0"))
                self.assertEqual(checked.latest, checked.present)
                self.assertFalse(docker.asked_for_the_version())

    def test_an_update_has_both_versions(self):
        checked = _FakeDocker([OLD], registry_image=_config("1.1")).check()

        self.assertEqual(checked.present, ImageContent(OLD, "1.0"))
        self.assertEqual(checked.latest, ImageContent(NEW, "1.1"))

    def test_an_image_that_was_never_in_a_registry_is_shown_by_its_id(self):
        self.assertEqual(_FakeDocker([]).check().present, ImageContent(IMAGE_ID, "1.0"))

    def test_an_image_that_is_absent_or_only_there_for_another_platform(self):
        for docker in (_FakeDocker(), _FakeDocker([NEW], architecture="")):
            checked = docker.check("linux/s390x")

            self.assertIsNone(checked.present)
            self.assertEqual(checked.latest.id, NEW)

    def test_the_version_in_the_registry(self):
        for image, version in (
            (_config("1.1"), "1.1"),
            ({"linux/amd64": _config("1.1"), "linux/arm64": _config("1.1")}, "1.1"),
            ({"linux/amd64": _config("1.1"), "linux/arm64": _config("1.2")}, ""),
            ({"linux/amd64": {"config": {}}}, ""),
            (None, ""),
            (["unexpected"], ""),
            ({"linux/amd64": None}, ""),
        ):
            with self.subTest(image=image):
                checked = _FakeDocker([OLD], registry_image=image).check()

                self.assertEqual(checked.latest, ImageContent(NEW, version))

    def test_the_platform_is_used_for_the_local_image(self):
        docker = _FakeDocker([NEW])
        docker.check("linux/arm64")

        local = next(cmd for cmd in docker.commands if cmd[1] == "image")
        self.assertEqual(local[local.index("--platform") + 1], "linux/arm64")

    def test_a_failed_lookup_gives_dockers_own_reason(self):
        with self.assertRaisesRegex(DockerError, "python:3.12-slim: manifest unknown$"):
            _FakeDocker([NEW], registry=None).check()

    def test_a_docker_that_is_not_running_does_not_make_an_image_absent(self):
        with self.assertRaisesRegex(DockerError, "Cannot connect to the daemon"):
            _FakeDocker(daemon=False).check()

    def test_output_without_a_digest_is_an_error(self):
        with self.assertRaisesRegex(DockerError, "digest"):
            _FakeDocker([NEW], registry="something else").check()

    def test_details_that_are_not_understood_are_an_error(self):
        for details in ("not JSON", "null", "[]", "{}"):
            with self.subTest(details=details):
                docker = _FakeDocker([NEW])
                docker._local = details

                with self.assertRaisesRegex(DockerError, "python:3.12-slim"):
                    docker.check()
                with patch("subprocess.run", docker._run):
                    self.assertEqual(local_image_version("python:3.12-slim"), "")

    def test_a_docker_that_may_not_be_run_is_reported(self):
        with patch("subprocess.run", side_effect=PermissionError("not allowed")):
            with self.assertRaisesRegex(DockerError, "python:3.12-slim: not allowed"):
                check_image("python:3.12-slim")
            self.assertEqual(local_image_version("python:3.12-slim"), "")

    def test_docker_not_being_installed_is_reported(self):
        with patch("subprocess.run", side_effect=FileNotFoundError):
            with self.assertRaisesRegex(DockerError, "not installed"):
                check_image("python:3.12-slim")
            self.assertEqual(local_image_version("python:3.12-slim"), "")


if __name__ == "__main__":
    unittest.main()
