import os

import pytest

from helpers.docker import (
    built_projects,
    is_docker_available,
    remove_project_images,
)


_TT_RUNTIME_ENV_VARS = (
    "TT_CONTAINERIZED_RUNNER",
    "TT_PROJECT_ROOT",
    "TT_CALL_CHAIN",
    "TT_FORCE",
)


@pytest.fixture(autouse=True)
def _isolate_tt_runtime_env(monkeypatch):
    for name in _TT_RUNTIME_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    yield


@pytest.fixture(scope="session", autouse=True)
def _remove_built_images():
    """
    Remove the images the tests built.

    An image's tag names its project, and each test's project is a new temporary
    directory, so the images would otherwise pile up with every run.
    """
    yield
    if built_projects and is_docker_available():
        for project_root in built_projects:
            remove_project_images(project_root)
