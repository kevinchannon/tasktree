import subprocess
from pathlib import Path

from tasktree.docker import project_tag_suffix


# The projects the tests have built images for
built_projects: set[Path] = set()


def remove_project_images(project_root: Path) -> None:
    """Remove the images Tasktree has built for a project."""
    listed = subprocess.run(
        [
            "docker",
            "images",
            "--filter",
            f"reference=tt-env-*-{project_tag_suffix(project_root)}",
            "--format",
            "{{.Repository}}:{{.Tag}}",
        ],
        capture_output=True,
        text=True,
    )
    tags = listed.stdout.split()
    if tags:
        subprocess.run(["docker", "image", "rm", *tags], capture_output=True)


def is_docker_available() -> bool:
    """Check if Docker is installed and running.

    Returns:
        True if docker command exists and daemon is running
    """
    try:
        result = subprocess.run(
            ["docker", "info"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return result.returncode == 0 and "OSType: linux" in result.stdout
    except (
        subprocess.CalledProcessError,
        FileNotFoundError,
        subprocess.TimeoutExpired,
    ):
        return False
