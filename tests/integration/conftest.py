"""Pytest configuration for the integration tests."""

import pytest

from helpers.docker import built_projects
from tasktree.docker import DockerManager


@pytest.fixture(autouse=True)
def _note_projects_that_build_images(monkeypatch):
    """
    Note where images are built, so that they are removed after the tests.
    """
    build_image = DockerManager._build_image

    def build_and_note(self, env, process_runner):
        built_projects.add(self._project_root)
        return build_image(self, env, process_runner)

    monkeypatch.setattr(DockerManager, "_build_image", build_and_note)
