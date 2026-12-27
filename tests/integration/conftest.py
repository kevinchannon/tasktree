"""Pytest configuration for the integration tests."""

import pytest

from helpers.docker import built_projects
from tasktree.docker import DockerManager


@pytest.fixture(autouse=True)
def _note_projects_that_build_images(monkeypatch):
    """
    Note where images are built, so that they are removed after the tests.
    """
    ensure_image_built = DockerManager.ensure_image_built

    def note_and_build(self, env, process_runner):
        built_projects.add(self._project_root)
        return ensure_image_built(self, env, process_runner)

    monkeypatch.setattr(DockerManager, "ensure_image_built", note_and_build)
