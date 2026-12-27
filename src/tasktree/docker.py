"""Docker integration for Task Tree.

Provides Docker image building and container execution capabilities.
"""

from __future__ import annotations

import os
import platform
import subprocess
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from tasktree.interpreter import Interpreter
from tasktree.parser import DockerImageRunner
from tasktree.temp_script import TempScript

if TYPE_CHECKING:
    from tasktree.logging import Logger
    from tasktree.parser import ContainerisedRunner, DockerRunner, Runner
    from tasktree.process_runner import ProcessRunner


class DockerError(Exception):
    """
    Raised when Docker operations fail.
    """

    pass


# Other names Docker accepts for an architecture, which it reports differently
_ARCHITECTURE_ALIASES = {"x86_64": "amd64", "aarch64": "arm64"}


def _os_and_architecture(platform_name: str) -> list[str]:
    parts = platform_name.lower().split("/")[:2]
    return [_ARCHITECTURE_ALIASES.get(part, part) for part in parts]


def _means_missing(stderr: str) -> bool:
    """
    Whether a failed lookup says Docker simply does not have the image, rather
    than that it could not be asked: no daemon, no permission, a bad name.
    """
    reason = stderr.lower()
    return (
        "no such image" in reason
        or "does not provide the specified platform" in reason
    )


def _platform_args(platform_name: str) -> list[str]:
    return ["--platform", platform_name] if platform_name else []


class DockerManager:
    """
    Manages Docker image building and container execution.
    """

    def __init__(self, project_root: Path, logger: Logger):
        """
        Initialize Docker manager.

        Args:
            project_root: Root directory of the project (where tasktree.yaml is located)
            logger: Logger instance for debug/trace messages
        """
        self._project_root = project_root
        self._logger = logger
        self._built_images: dict[
            str, tuple[str, str]
        ] = {}  # env_name -> (image_tag, image_id) cache
        # (image, platform) pairs pulled this invocation
        self._pulled_images: set[tuple[str, str]] = set()

    @staticmethod
    def _should_add_user_flag() -> bool:
        """
        Check if --user flag should be added to docker run.

        Returns False on Windows (where Docker Desktop handles UID mapping automatically).
        Returns True on Linux/macOS where os.getuid() and os.getgid() are available.

        Returns:
        True if --user flag should be added, False otherwise
        """
        # Skip on Windows - Docker Desktop handles UID mapping differently
        return platform.system() != "Windows"

    def ensure_image_built(
        self, env: ContainerisedRunner, process_runner: ProcessRunner
    ) -> tuple[str, str]:
        """
        Make a runner's image ready, once per invocation: build it from the
        Dockerfile, or pull it if the runner names an image that is missing.

        Args:
        env: Containerised runner definition
        process_runner: ProcessRunner instance for subprocess execution

        Returns:
        Tuple of (image_tag, image_id)
        - image_tag: Tag like "tt-env-builder", or the image the runner names
        - image_id: Full image ID like "sha256:abc123..."

        Raises:
        DockerError: If docker command not available or build fails
        """
        # Check if already built this invocation
        if env.name in self._built_images:
            tag, image_id = self._built_images[env.name]
            return tag, image_id

        # Check if docker is available
        self._check_docker_available()
        self._check_platform(env)

        if isinstance(env, DockerImageRunner):
            image_tag = self._prepare_named_image(env, process_runner)
        else:
            image_tag = self._build_image(env, process_runner)

        # Get the image ID
        image_id = self._get_image_id(image_tag)

        # Cache both tag and ID
        self._built_images[env.name] = (image_tag, image_id)
        return image_tag, image_id

    @staticmethod
    def _check_platform(env: ContainerisedRunner) -> None:
        # A shorthand such as 'arm64' could never be matched against what
        # Docker reports, so the image would be pulled on every run
        if env.platform and len(_os_and_architecture(env.platform)) != 2:
            raise DockerError(
                f"Runner '{env.name}': platform '{env.platform}' should be "
                f"'os/arch', such as 'linux/amd64'"
            )

    def _build_image(self, env: DockerRunner, process_runner: ProcessRunner) -> str:
        """
        Build the image for a runner that has a Dockerfile, and return its tag.
        """
        # Resolve paths
        dockerfile_path = self._project_root / env.dockerfile
        context_path = self._project_root / env.context

        # Log resolved paths for debugging
        self._logger.debug(
            f"Resolved paths for runner '{env.name}': "
            f"dockerfile='{dockerfile_path}' (from '{env.dockerfile}'), "
            f"context='{context_path}' (from '{env.context}')"
        )

        # Generate image tag
        image_tag = f"tt-env-{env.name}"

        # Build the image
        try:
            docker_build_cmd = [
                "docker",
                "build",
                "-t",
                image_tag,
                "-f",
                str(dockerfile_path),
            ]
            docker_build_cmd.extend(_platform_args(env.platform))

            # Add build args if environment has them
            docker_build_cmd.extend(env.args.build)

            docker_build_cmd.append(str(context_path))

            process_runner.run(
                docker_build_cmd,
                check=True,
                capture_output=False,  # Show build output to user
            )
        except subprocess.CalledProcessError as e:
            raise DockerError(
                f"Failed to build Docker image for environment '{env.name}': "
                f"docker build exited with code {e.returncode}"
            ) from e
        except FileNotFoundError:
            raise DockerError(
                "Docker command not found. Please install Docker and ensure it's in your PATH."
            )

        return image_tag

    def _prepare_named_image(
        self, env: DockerImageRunner, process_runner: ProcessRunner
    ) -> str:
        """
        Make sure the image a runner names is present, and return that name.

        By default only a missing image is pulled, so that a run works offline
        and can use an image that was built locally and never pushed anywhere.
        A runner with 'pull: always' pulls it, once however many runners share
        the image.
        """
        # Checked here because a template can render to anything, and docker
        # would read a leading dash as one of its own options
        if not env.image.strip() or env.image.startswith("-"):
            raise DockerError(
                f"Runner '{env.name}': '{env.image}' is not an image name"
            )

        if env.pull == "always":
            if (env.image, env.platform) not in self._pulled_images:
                self._pull_image(env, process_runner)
        elif not self._is_image_present(env):
            self._pull_image(env, process_runner)
        return env.image

    def _pull_image(
        self, env: DockerImageRunner, process_runner: ProcessRunner
    ) -> None:
        # Not through the process runner, which can discard stderr, and that is
        # where Docker says why. Progress is on stdout, and streams as usual.
        try:
            subprocess.run(
                ["docker", "pull", *_platform_args(env.platform), env.image],
                check=True,
                stdout=None if process_runner.shows_stdout else subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
            )
        except subprocess.CalledProcessError as e:
            raise DockerError(
                f"Failed to pull image '{env.image}' for runner '{env.name}': "
                f"{(e.stderr or '').strip()}"
            ) from e
        self._pulled_images.add((env.image, env.platform))

    @staticmethod
    def _is_image_present(env: DockerImageRunner) -> bool:
        try:
            found = _run_docker_inspect(
                env.image, "{{.Os}}/{{.Architecture}}", env.platform
            )
        except subprocess.CalledProcessError as e:
            if _means_missing(e.stderr or ""):
                return False
            raise DockerError(
                f"Could not look up image '{env.image}' for runner "
                f"'{env.name}': {(e.stderr or '').strip()}"
            ) from e
        # Asked about a platform it does not have, Docker can succeed and
        # report blanks, so the answer has to be read
        return not env.platform or _os_and_architecture(
            found
        ) == _os_and_architecture(env.platform)

    def run_in_container(
        self,
        env: Environment,
        cmd: str,
        working_dir: Path,
        container_working_dir: str | None,
        process_runner: ProcessRunner,
        interpreter: Interpreter,
    ) -> subprocess.CompletedProcess:
        """
        Execute command inside Docker container.

        Args:
        env: Runner definition
        cmd: Command to execute
        working_dir: Host working directory (for resolving relative volume paths)
        container_working_dir: Working directory inside container, or None to use Dockerfile's WORKDIR
        process_runner: ProcessRunner instance to use for subprocess execution
        interpreter: Interpreter used to run the script inside the container

        Returns:
        CompletedProcess from subprocess.run

        Raises:
        DockerError: If docker run fails
        """
        # Ensure image is built (returns tag and ID)
        image_tag, image_id = self.ensure_image_built(env, process_runner)

        # Script extension comes verbatim from the interpreter (empty = none).
        script_ext = interpreter.ext

        # Generate unique container script path to avoid collisions between concurrent executions
        script_id = uuid.uuid4()
        script_filename = f"tt-script-{script_id}{script_ext}"
        container_script_path = f"/tmp/{script_filename}"

        # Create temp script on host with the interpreter's preamble + command,
        # then mount into container. The extension is the interpreter's literal ext,
        # not the host platform. The interpreter is invoked explicitly, so no shebang
        # is needed.
        try:
            with TempScript(
                logger=self._logger,
                cmd=cmd,
                preamble=interpreter.preamble,
                interpreter=interpreter,
            ) as script_path:
                # Build docker run command from the shared flags (user mapping,
                # run args, volume mounts incl. the auto repo-mount, ports, env).
                docker_cmd = ["docker", "run", "--rm"] + self._base_run_flags(env)

                # Mount temp script into container at unique path (read-only for security)
                docker_cmd.extend(["-v", f"{script_path}:{container_script_path}:ro"])

                # Add working directory
                if container_working_dir:
                    docker_cmd.extend(["-w", container_working_dir])

                # Add image tag
                docker_cmd.append(image_tag)

                # Execute the script with the interpreter's invocation, used verbatim.
                docker_cmd.extend(interpreter.invocation + [container_script_path])

                # Execute
                try:
                    result = process_runner.run(
                        docker_cmd,
                        cwd=working_dir,
                        check=True,
                        capture_output=False,  # Stream output to terminal
                    )
                    return result
                except subprocess.CalledProcessError as e:
                    raise DockerError(
                        f"Docker container execution failed with exit code {e.returncode}"
                    ) from e
        except OSError as e:
            raise DockerError(
                f"Failed to create temporary script for Docker execution: {e}"
            ) from e

    def _base_run_flags(self, env: Runner) -> list[str]:
        """
        Build the docker run flags shared by task execution and freshness probing.

        Covers user mapping, run args, the auto project-root mount, user-defined
        volumes, port mappings and environment variables -- everything that makes
        the container see the same filesystem the task runs against. Does NOT
        include the working directory, image tag, or the command to run.
        """
        flags: list[str] = []

        # Run as the current host user unless disabled or on Windows, so files
        # created in mounted volumes are owned by the host user. This is a
        # numeric UID:GID mapping only -- it does not require the UID to exist
        # in the image's passwd database. Ownership works either way, but
        # identity does not: without a matching passwd entry, `id`/`whoami`
        # fail and $HOME falls back to `/`. See {{ tt.uid }} / {{ tt.gid }}
        # for wiring the host UID into an image build that adds one.
        if not env.run_as_root and self._should_add_user_flag():
            flags.extend(["--user", f"{os.getuid()}:{os.getgid()}"])

        flags.extend(_platform_args(env.platform))
        flags.extend(env.args.run)

        # Auto-mount the project root at its own (resolved) path unless the user
        # already maps it. See run_in_container for the rationale on resolve().
        if not self._project_root_is_mounted(env.volumes):
            root = self._project_root.resolve()
            flags.extend(["-v", f"{root}:{root}"])

        for volume in env.volumes:
            flags.extend(["-v", self._resolve_volume_mount(volume)])

        for port in env.ports:
            flags.extend(["-p", port])

        for var_name, var_value in env.env_vars.items():
            flags.extend(["-e", f"{var_name}={var_value}"])

        return flags

    def capture_in_container(
        self, env: Runner, argv: list[str], process_runner: ProcessRunner
    ) -> str:
        """
        Run a command inside the container and capture its stdout.

        Uses the same image and mounts as task execution (via _base_run_flags) so
        that filesystem queries (e.g. freshness probing) resolve paths exactly as
        the task itself would. Intended for short internal commands, not task
        execution, so output is captured rather than streamed.

        Args:
            env: Runner definition
            argv: Command (and args) to run in the container
            process_runner: ProcessRunner used to build the image if needed

        Returns:
            The command's stdout as a string.

        Raises:
            DockerError: If the docker command fails.
        """
        image_tag, _ = self.ensure_image_built(env, process_runner)
        docker_cmd = (
            ["docker", "run", "--rm"]
            + self._base_run_flags(env)
            + [image_tag]
            + list(argv)
        )
        try:
            result = subprocess.run(
                docker_cmd, check=True, capture_output=True, text=True
            )
            return result.stdout
        except subprocess.CalledProcessError as e:
            raise DockerError(
                f"Docker freshness probe failed with exit code {e.returncode}: {e.stderr}"
            ) from e

    def _project_root_is_mounted(self, volumes: list[str]) -> bool:
        """
        Check whether any volume already bind-mounts the project root.

        Compares the resolved host side of each volume against the project root
        so we don't add a duplicate same-path mount when the user has already
        mapped the project root (at its own path or a different container path).

        Args:
            volumes: Volume specifications from the runner definition

        Returns:
            True if some volume's host path is the project root, False otherwise
        """
        root = self._project_root.resolve()
        for volume in volumes:
            host_path = self._resolve_volume_mount(volume).split(":", 1)[0]
            try:
                if Path(host_path).resolve() == root:
                    return True
            except OSError:
                continue
        return False

    def _resolve_volume_mount(self, volume: str) -> str:
        """
        Resolve volume mount specification.

        Handles:
        - Relative paths (resolved relative to project_root)
        - Home directory expansion (~)
        - Absolute paths (used as-is)

        Args:
        volume: Volume specification (e.g., "./src:/workspace/src" or "~/.cargo:/root/.cargo")

        Returns:
        Resolved volume specification with absolute host path
        """
        if ":" not in volume:
            raise ValueError(
                f"Invalid volume specification: '{volume}'. "
                f"Format should be 'host_path:container_path'"
            )

        host_path, container_path = volume.split(":", 1)

        # Expand home directory (preserve as string to keep forward slashes on all platforms)
        if host_path.startswith("~"):
            host_path = os.path.expanduser(host_path)
        # Treat paths starting with / as absolute (POSIX-style, used in Docker volume specs)
        # and paths that are absolute on the native OS as absolute too
        elif not host_path.startswith("/") and not Path(host_path).is_absolute():
            # Relative path: resolve relative to project root
            host_path = str(self._project_root / host_path)
        # Absolute paths (POSIX /... or native OS absolute) used as-is

        return f"{host_path}:{container_path}"

    @staticmethod
    def _check_docker_available() -> None:
        """
        Check if docker command is available.

        Raises:
        DockerError: If docker is not available
        """
        try:
            subprocess.run(
                ["docker", "--version"],
                check=True,
                capture_output=True,
                text=True,
            )
        except (subprocess.CalledProcessError, FileNotFoundError):
            raise DockerError(
                "Docker is not available. Please install Docker and ensure it's running.\n"
                "Visit https://docs.docker.com/get-docker/ for installation instructions."
            )

    @staticmethod
    def _get_image_id(image_tag: str) -> str:
        """
        Get the full image ID for a given tag.

        Args:
        image_tag: Docker image tag (e.g., "tt-env-builder")

        Returns:
        Full image ID (e.g., "sha256:abc123def456...")

        Raises:
        DockerError: If cannot inspect image
        """
        try:
            return _run_docker_inspect(image_tag)
        except subprocess.CalledProcessError as e:
            raise DockerError(f"Failed to inspect image {image_tag}: {e.stderr}")

    @staticmethod
    def image_content_fingerprint(image_tag: str, platform_name: str = "") -> str:
        """
        Return a content fingerprint for a built image.

        The fingerprint is the image's RootFS layer digests, which are
        content-addressed: it is stable across identical rebuilds but changes
        whenever the image content does (e.g. a Dockerfile edit or a new base
        image). This is used to detect environment changes that should force a
        task re-run. We deliberately do NOT use the image Id, which BuildKit
        regenerates on every rebuild even when nothing changed.

        Args:
            image_tag: Docker image tag (e.g. "tt-env-builder")

        Returns:
            A stable fingerprint string for the image's content.

        Raises:
            DockerError: If the image cannot be inspected.
        """
        try:
            return _run_docker_inspect(
                image_tag, "{{json .RootFS.Layers}}", platform_name
            )
        except subprocess.CalledProcessError as e:
            raise DockerError(
                f"Failed to fingerprint image {image_tag}: {e.stderr}"
            )


def resolve_container_working_dir(
    env_working_dir: str, task_working_dir: str
) -> str | None:
    """
    Resolve working directory inside container.

    Combines environment's working_dir with task's working_dir:
    - If task specifies working_dir: container_dir = env_working_dir / task_working_dir
    - If task doesn't specify: container_dir = env_working_dir
    - If neither specify: container_dir = None (use Dockerfile's WORKDIR)

    Args:
    env_working_dir: Working directory from environment definition
    task_working_dir: Working directory from task definition

    Returns:
    Resolved working directory path, or None if neither specified
    """
    if not env_working_dir and not task_working_dir:
        return None

    if not task_working_dir:
        return env_working_dir

    # Combine paths
    if env_working_dir:
        # Join paths using POSIX separator (works inside Linux containers)
        return f"{env_working_dir.rstrip('/')}/{task_working_dir.lstrip('/')}"
    else:
        return f"/{task_working_dir.lstrip('/')}"


def _run_docker_inspect(
    image_name: str, template: str = "{{.Id}}", platform_name: str = ""
) -> str:
    """
    Run 'docker image inspect' and return the stripped output of a template.

    Args:
    image_name: Docker image reference (e.g., "python:3.11", "tt-env-builder")
    template: Go template for what to report
    platform_name: Which of a multi-platform image's variants to report on.
        A Docker too old to be asked holds only one, so it is asked plainly.

    Returns:
    Stripped output

    Raises:
    subprocess.CalledProcessError: If image not found or inspect fails
    FileNotFoundError: If docker is not installed
    PermissionError: If docker daemon is unavailable
    """

    def inspect(options: list[str]) -> str:
        result = subprocess.run(
            ["docker", "image", "inspect", *options, "--format", template, image_name],
            check=True,
            capture_output=True,
            text=True,
        )
        return result.stdout.strip()

    try:
        return inspect(_platform_args(platform_name))
    except subprocess.CalledProcessError as e:
        if platform_name and _lacks_platform_option(e.stderr or ""):
            return inspect([])
        raise


def _lacks_platform_option(stderr: str) -> bool:
    return "unknown flag: --platform" in stderr or "requires API version" in stderr
