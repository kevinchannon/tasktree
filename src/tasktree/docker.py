"""Docker integration for Task Tree.

Provides Docker image building and container execution capabilities.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import subprocess
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterator

from tasktree.interpreter import Interpreter
from tasktree.parser import DockerImageRunner
from tasktree.temp_script import TempScript

if TYPE_CHECKING:
    from tasktree.logging import Logger
    from tasktree.parser import ContainerisedRunner, DockerRunner, Runner
    from tasktree.process_runner import ProcessRunner


# The exit code of 'docker run' when the command is not in the image
_DOCKER_COMMAND_NOT_FOUND = 127

# What Docker allows between the other parts of a tag
_TAG_NAME = re.compile(r"[a-z0-9]+((\.|_|__|-+)[a-z0-9]+)*")

_VERSION_LABEL = "org.opencontainers.image.version"


class DockerError(Exception):
    """
    Raised when Docker operations fail.
    """

    pass


class ContainerCommandNotFound(DockerError):
    """
    Raised when an image does not have the command it was asked to run.
    """


class ContainerCommandFailed(DockerError):
    """
    Raised when what was run in a container exits with an error.
    """

    def __init__(self, exit_code: int):
        super().__init__(
            f"Docker container execution failed with exit code {exit_code}"
        )
        self.exit_code = exit_code


def project_tag_suffix(project_root: Path) -> str:
    """
    Return what tells a project's image tags apart from other projects'.
    """
    root = str(project_root.resolve())
    # Short, to keep tags readable: it only has to tell apart the projects on
    # one machine
    return hashlib.sha256(root.encode("utf-8", "surrogateescape")).hexdigest()[:8]


def _as_part_of_tag(name: str) -> str:
    """
    A runner's name, or something like it if Docker does not allow it in a tag.

    That of an in-line runner always needs it, and a script's has its file name.
    """
    if _TAG_NAME.fullmatch(name):
        return name
    # The digest keeps apart names that are then the same, such as 'a b' and 'a_b'
    digest = hashlib.sha256(name.encode("utf-8", "surrogateescape")).hexdigest()[:8]
    words = re.findall("[a-z0-9]+", name.lower())
    return "-".join([*words, digest])


def _build_environment() -> dict[str, str]:
    # The build metadata that Docker attaches by default gives an image a new ID
    # on every build, even when nothing has changed. A nested or parallel tt
    # would then replace the image that this one is about to run.
    return {**os.environ, "BUILDX_NO_DEFAULT_ATTESTATIONS": "1"}


def _platform_args(platform_name: str) -> list[str]:
    return ["--platform", platform_name] if platform_name else []


def check_image_name(image: str, where: str) -> None:
    """
    Raise DockerError if what is given as an image in some place cannot be one.
    """
    # A template can render to anything, and docker would read a leading
    # dash as one of its own options
    if not image.strip() or image.startswith("-"):
        raise DockerError(f"{where}: '{image}' is not an image name")


def with_default_tag(image: str) -> str:
    """
    An image name with the tag that Docker takes it to have if it gives none.
    """
    has_tag = ":" in image.rpartition("/")[2]
    return image if has_tag or "@" in image else f"{image}:latest"


def likely_full_name(image: str) -> str:
    """
    What Docker will probably call an image in full, for laying out a table
    before Docker has said.

    Do not show it, or decide by it what to pull: only Docker knows the name,
    and what stands in for Docker, such as Podman, can be set up with another
    default registry.
    """
    first, slash, _ = image.partition("/")
    has_registry = slash and ("." in first or ":" in first or first == "localhost")
    if not has_registry:
        image = f"docker.io/{image}" if slash else f"docker.io/library/{image}"
    return with_default_tag(image)


@dataclass(frozen=True)
class ImageContent:
    """
    What an image name stands for at some moment.
    """

    id: str  # Docker's own, in full
    version: str = ""  # From the image's label, if it has one


@dataclass(frozen=True)
class PulledImage:
    """
    What a pull did to an image.
    """

    name: str  # In full, with the registry and tag
    old: ImageContent | None  # None if the image was not present
    new: ImageContent


@contextmanager
def _failures_as_docker_errors(what_failed: str) -> Iterator[None]:
    try:
        yield
    except FileNotFoundError as e:
        raise DockerError("Docker is not installed, or is not on the PATH") from e
    except OSError as e:
        raise DockerError(f"{what_failed}: {e}") from e
    except subprocess.CalledProcessError as e:
        raise DockerError(f"{what_failed}: {e.stderr.strip()}") from e


def pull_image(
    image: str,
    platform_name: str = "",
    on_progress: Callable[[int, int], None] = lambda done, total: None,
) -> PulledImage:
    """
    Pull an image, whether or not there is a newer one.

    Args:
    image: Image name, as Docker is to be given it
    platform_name: Which of a multi-platform image's variants to pull
    on_progress: Told how many layers are done, and how many there are

    Raises:
    DockerError: If the image cannot be pulled, with Docker's own reason
    """
    with _failures_as_docker_errors(f"Failed to pull {image}"):
        old = _content_if_present(image, platform_name)
        name = _run_docker_pull(image, platform_name, on_progress)
        new = _image_content(image, platform_name)

    return PulledImage(
        name=name or image,
        old=old,
        new=new,
    )


@dataclass(frozen=True)
class CheckedImage:
    """
    How an image compares with the one in its registry. The IDs are registry
    digests, which Docker's own IDs are not unless it uses the containerd store.
    """

    name: str  # In full, with the registry and tag
    present: ImageContent | None  # None if the image is not present
    latest: ImageContent


def check_image(image: str, platform_name: str = "") -> CheckedImage:
    """
    Compare an image with the one in its registry, without pulling it.

    Raises:
    DockerError: If either cannot be looked up, with Docker's own reason
    """
    with _failures_as_docker_errors(f"Failed to check {image}"):
        name, latest_digest = _look_up_in_registry(image)
        details = _details_if_downloaded(image, platform_name)
        if details is None:
            _require_docker_daemon()
        present = _as_registry_content(details, latest_digest) if details else None
        up_to_date = present is not None and present.id == latest_digest
        # Only looked up when it is needed: it takes requests for every platform
        # of the image, and registries such as Docker Hub limit those
        version = present.version if up_to_date else _version_in_registry(image)

    return CheckedImage(name, present, ImageContent(latest_digest, version))


def local_image_version(image: str, platform_name: str = "") -> str:
    """
    The version in an image's label, or "" if it is not known or not present.
    """
    try:
        content = _content_if_present(image, platform_name)
    except (OSError, DockerError):
        return ""
    return content.version if content else ""


def _look_up_in_registry(image: str) -> tuple[str, str]:
    """
    The full name of an image, and the digest that its registry has for it now.
    """
    # Not with a --format, as that gives the name only as it is given here
    fields: dict[str, str] = {}
    for line in _inspect_in_registry(image).splitlines():
        field_name, _, value = line.partition(":")
        # The first is the image itself. Its platforms follow, indented
        fields.setdefault(field_name, value.strip())
    digest = fields.get("Digest", "")
    if not digest:
        raise DockerError(f"Failed to check {image}: Docker did not give its digest")
    return fields.get("Name") or image, digest


def _version_in_registry(image: str) -> str:
    """
    The version in the label of an image in its registry, or "" if it has none,
    or if it is not the same for all platforms.
    """
    try:
        output = _inspect_in_registry(image, "--format", "{{json .Image}}")
        details = _as_dict(json.loads(output))
    except (subprocess.CalledProcessError, ValueError):
        return ""  # Not worth failing a check for that has its answer
    # An image for one platform is given by itself, and others by platform
    variants = [details] if "config" in details else list(details.values())
    versions = {_version(_as_dict(variant).get("config")) for variant in variants}
    return versions.pop() if len(versions) == 1 else ""


def _inspect_in_registry(image: str, *options: str) -> str:
    return subprocess.run(
        ["docker", "buildx", "imagetools", "inspect", *options, image],
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def _require_docker_daemon() -> None:
    """
    Raise CalledProcessError if the reason for a failed lookup is that there is
    no Docker daemon to ask, rather than that it does not have the image.
    """
    subprocess.run(
        ["docker", "version", "--format", "{{.Server.Version}}"],
        check=True,
        capture_output=True,
        text=True,
    )


def _as_registry_content(details: dict[str, Any], latest_digest: str) -> ImageContent:
    # An image can have several digests, if a tag was moved without changing it
    digests = [
        name.partition("@")[2] for name in details.get("RepoDigests") or []
    ]
    content = _content(details)
    if latest_digest in digests:
        return ImageContent(latest_digest, content.version)
    return ImageContent(digests[0], content.version) if digests else content


def _content_if_present(image: str, platform_name: str) -> ImageContent | None:
    # Any other reason for a failed lookup makes the pull fail too, and Docker
    # then reports it
    details = _details_if_downloaded(image, platform_name)
    return _content(details) if details else None


def _details_if_downloaded(image: str, platform_name: str) -> dict[str, Any] | None:
    try:
        details = _image_details(image, platform_name)
    except subprocess.CalledProcessError:
        return None
    # The containerd image store knows of every platform that an image is for
    # once it has one of them. It gives the others an ID, but no architecture.
    return details if details.get("Architecture") != "" else None


def _image_content(image: str, platform_name: str) -> ImageContent:
    return _content(_image_details(image, platform_name))


def _image_details(image: str, platform_name: str) -> dict[str, Any]:
    # Read as JSON because a template fails on an image that has no labels
    output = _run_docker_inspect(image, platform_name, "{{json .}}")
    try:
        details = _as_dict(json.loads(output))
    except ValueError:
        details = {}
    if not details.get("Id"):
        raise DockerError(f"Docker did not give the details of {image} as expected")
    return details


def _as_dict(value: Any) -> dict[str, Any]:
    """
    A value from Docker's JSON, or an empty dict if it is of any other type.
    """
    return value if isinstance(value, dict) else {}


def _content(details: dict[str, Any]) -> ImageContent:
    return ImageContent(details["Id"], _version(details.get("Config")))


def _version(config: Any) -> str:
    labels = _as_dict(_as_dict(config).get("Labels"))
    return labels.get(_VERSION_LABEL, "")


def _run_docker_pull(
    image: str, platform_name: str, on_progress: Callable[[int, int], None]
) -> str:
    """
    Run 'docker pull' and return its last line, which is the image's full name.

    Raises:
    subprocess.CalledProcessError: If the pull fails, with what Docker says
    """
    command = ["docker", "pull", *_platform_args(platform_name), image]
    layers = _LayerCount()
    last_line = ""
    with (
        subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        ) as docker,
        ThreadPoolExecutor(1) as pool,
    ):
        # Read at the same time, as a pipe that nothing reads could fill up. Not
        # sent to a file, as /tmp in a container can be a mount that refuses it
        errors = pool.submit(docker.stderr.read)
        for line in docker.stdout:
            last_line = line.strip() or last_line
            if layers.read(line):
                on_progress(layers.done, layers.total)
    if docker.returncode:
        raise subprocess.CalledProcessError(
            docker.returncode, command, stderr=errors.result()
        )
    return last_line


class _LayerCount:
    """
    Counts layers from the lines that 'docker pull' prints.

    Only for showing progress: nothing may depend on it, as Docker can change
    what it prints.
    """

    def __init__(self):
        self._started: set[str] = set()
        self._finished: set[str] = set()

    @property
    def done(self) -> int:
        return len(self._finished)

    @property
    def total(self) -> int:
        return len(self._started)

    def read(self, line: str) -> bool:
        """
        Take in a line, and return whether it was about a layer that counts.
        """
        layer, _, state = line.strip().partition(": ")
        if state == "Pulling fs layer":
            self._started.add(layer)
        # Never without a start, so that the count cannot pass the total
        elif state == "Pull complete" and layer in self._started:
            self._finished.add(layer)
        else:
            return False
        return True


class DockerManager:
    """
    Manages Docker image building and container execution.
    """

    def __init__(
        self, project_root: Path, logger: Logger, script_folder: Path | None = None
    ):
        """
        Initialize Docker manager.

        Args:
            project_root: Root directory of the project (where tasktree.yaml is located)
            logger: Logger instance for debug/trace messages
            script_folder: The folder of the ad hoc script that is running, if
                one is. What its images are built from is there, and only the
                output of its command is shown
        """
        self._project_root = project_root
        self._is_script = script_folder is not None
        self._build_files_root = script_folder or project_root
        self._logger = logger
        self._built_images: dict[
            str, tuple[str, str]
        ] = {}  # env_name -> (image_tag, image_id) cache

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
        Make a runner's image ready: build it from the Dockerfile, once per
        invocation. A runner that names an image needs nothing done.

        Args:
        env: Containerised runner definition
        process_runner: ProcessRunner instance for subprocess execution

        Returns:
        Tuple of (image_tag, image_id)
        - image_tag: Tag like "tt-env-builder-3f9a1c2b", or the image the runner names
        - image_id: Full image ID like "sha256:abc123...", or empty for a
          named image, which may not have been pulled yet

        Raises:
        DockerError: If docker command not available or build fails
        """
        # Check if already built this invocation
        if env.name in self._built_images:
            tag, image_id = self._built_images[env.name]
            return tag, image_id

        # Check if docker is available
        self._check_docker_available()

        if isinstance(env, DockerImageRunner):
            # Nothing to prepare: 'docker run' pulls a missing image itself
            check_image_name(env.image, f"Runner '{env.name}'")
            return env.image, ""

        image_tag = self._build_image(env, process_runner)

        # Another tt in this project could move the tag before this lookup, if the
        # Dockerfile changes at that moment. '--iidfile' would avoid that, but with
        # attestations off it can give an ID that 'docker run' does not find.
        image_id = self.image_id(image_tag)

        # Cache both tag and ID
        self._built_images[env.name] = (image_tag, image_id)
        return image_tag, image_id

    def image_to_run(
        self, env: ContainerisedRunner, process_runner: ProcessRunner
    ) -> str:
        """
        Make a runner's image ready, and return what to call it when using it.

        That is its ID where it has one, because another build can move a tag to
        a different image.
        """
        image_tag, image_id = self.ensure_image_built(env, process_runner)
        return image_id or image_tag

    def _build_image(self, env: DockerRunner, process_runner: ProcessRunner) -> str:
        """
        Build the image for a runner that has a Dockerfile, and return its tag.
        """
        # Resolve paths
        dockerfile_path = self._build_files_root / env.dockerfile
        context_path = self._build_files_root / env.context

        # Log resolved paths for debugging
        self._logger.debug(
            f"Resolved paths for runner '{env.name}': "
            f"dockerfile='{dockerfile_path}' (from '{env.dockerfile}'), "
            f"context='{context_path}' (from '{env.context}')"
        )

        image_tag = self._image_tag(env)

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
                env=_build_environment(),
                **self._build_output_options(),
            )
        except subprocess.CalledProcessError as e:
            hidden_output = f"\n{e.stderr}" if self._is_script and e.stderr else ""
            raise DockerError(
                f"Failed to build Docker image for environment '{env.name}': "
                f"docker build exited with code {e.returncode}{hidden_output}"
            ) from e
        except FileNotFoundError:
            raise DockerError(
                "Docker command not found. Please install Docker and ensure it's in your PATH."
            )

        return image_tag

    def _build_output_options(self) -> dict[str, Any]:
        """
        How to run a build: with its output shown, or kept to report if it fails.
        """
        if not self._is_script:
            return {"capture_output": False}
        return {"capture_output": True, "encoding": "utf-8", "errors": "replace"}

    def _image_tag(self, env: DockerRunner) -> str:
        # Tags are shared by the whole machine, so a tag made from the runner's
        # name alone would let projects overwrite each other's images
        suffix = project_tag_suffix(self._build_files_root)
        return f"tt-env-{_as_part_of_tag(env.name)}-{suffix}"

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
        image = self.image_to_run(env, process_runner)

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
                if self._is_script:
                    # Pass on piped input, and say nothing of pulling an image
                    docker_cmd.extend(["--interactive", "--quiet"])

                # Mount temp script into container at unique path (read-only for security)
                docker_cmd.extend(["-v", f"{script_path}:{container_script_path}:ro"])

                # Add working directory
                if container_working_dir:
                    docker_cmd.extend(["-w", container_working_dir])

                docker_cmd.append(image)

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
                    raise ContainerCommandFailed(e.returncode) from e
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
        self, env: Runner, argv: list[str], stdin: str, process_runner: ProcessRunner
    ) -> str:
        """
        Run a command inside the container, with this input, and capture its stdout.

        Uses the same image and mounts as task execution (via _base_run_flags) so
        that filesystem queries (e.g. freshness probing) resolve paths exactly as
        the task itself would. Intended for short internal commands, not task
        execution, so output is captured rather than streamed.

        Args:
            env: Runner definition
            argv: Command (and args) to run in the container
            stdin: What the command reads from its standard input
            process_runner: ProcessRunner used to build the image if needed

        Returns:
            The command's stdout as a string.

        Raises:
            ContainerCommandNotFound: If the image does not have the command.
            DockerError: If the docker command fails in any other way.
        """
        image = self.image_to_run(env, process_runner)
        docker_cmd = (
            ["docker", "run", "--rm", "-i"]
            + self._base_run_flags(env)
            + [image]
            + list(argv)
        )
        try:
            # Encoded and decoded here because subprocess would use the host's locale,
            # and change the line breaks and carriage returns in file names
            result = subprocess.run(
                docker_cmd,
                check=True,
                capture_output=True,
                input=stdin.encode("utf-8", errors="surrogateescape"),
            )
            return result.stdout.decode("utf-8", errors="surrogateescape")
        except subprocess.CalledProcessError as e:
            error = (
                ContainerCommandNotFound
                if e.returncode == _DOCKER_COMMAND_NOT_FOUND
                else DockerError
            )
            raise error(
                f"Docker freshness probe failed with exit code {e.returncode}: "
                f"{e.stderr.decode('utf-8', errors='replace')}"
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
    def image_id(image: str, platform_name: str = "") -> str:
        """
        Return an image's full ID, Docker's own digest of the whole image.

        Tasks re-run when it changes. Comparing chosen parts of an image instead
        would risk missing one that matters. The cost is that a rebuild without
        Docker's cache can change the ID, and so re-run tasks, when nothing else
        has changed.

        Args:
            image: Image ID, tag or name
            platform_name: Which of a multi-platform image's variants to use

        Returns:
            Full image ID (e.g., "sha256:abc123def456...")

        Raises:
            DockerError: If the image cannot be inspected.
        """
        try:
            return _run_docker_inspect(image, platform_name)
        except subprocess.CalledProcessError as e:
            raise DockerError(f"Failed to inspect image {image}: {e.stderr}")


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
    image_name: str, platform_name: str = "", output_format: str = "{{.Id}}"
) -> str:
    """
    Run 'docker image inspect' and return what it prints, by default the image's ID.

    Args:
    image_name: Docker image reference (e.g., "python:3.11", "tt-env-builder-3f9a1c2b")
    platform_name: Which of a multi-platform image's variants to report on
    output_format: Go template for what to print

    Raises:
    subprocess.CalledProcessError: If image not found or inspect fails
    FileNotFoundError: If docker is not installed
    PermissionError: If docker daemon is unavailable
    """

    # A failure is not retried without the platform: that could answer for a
    # variant other than the one the user asked for
    result = subprocess.run(
        [
            "docker",
            "image",
            "inspect",
            *_platform_args(platform_name),
            "--format",
            output_format,
            image_name,
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()
