"""
E2E tests for the repo's own flake, which packages Tasktree for Nix.

Requires Nix with flakes usable; skipped otherwise (CI installs Nix on the
Linux and macOS legs, so the skip condition is exercised there).
"""

import re
import shutil
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from helpers.nix import is_nix_available

REPO_ROOT = Path(__file__).parents[2]
# Nix refuses a shallow clone, which is what CI checks out, unless told to expect it
REPO_FLAKE = f"git+file://{REPO_ROOT}?shallow=1"


def build_flake(flake: str) -> Path:
    result = subprocess.run(
        [
            "nix",
            "build",
            "--no-link",
            "--print-out-paths",
            "--no-update-lock-file",
            flake,
        ],
        capture_output=True,
        text=True,
        timeout=600,
    )
    if result.returncode != 0:
        raise RuntimeError(f"nix build failed: {result.stderr}")
    return Path(result.stdout.strip())


def reported_version(flake: str) -> str:
    tt = build_flake(flake) / "bin" / "tt"
    result = subprocess.run(
        [str(tt), "--version"], capture_output=True, text=True, timeout=30, check=True
    )
    return result.stdout.strip().removeprefix("task-tree version ")


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True
    )
    return result.stdout.strip()


def copy_tracked_files(destination: Path) -> None:
    for name in git(REPO_ROOT, "ls-files", "-z").split("\0"):
        source = REPO_ROOT / name
        if source.is_file():
            target = destination / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)


def set_version(repo: Path, version: str) -> None:
    pyproject = repo / "pyproject.toml"
    stamped = re.sub(
        r'^version = ".*"$',
        f'version = "{version}"',
        pyproject.read_text(),
        flags=re.MULTILINE,
    )
    pyproject.write_text(stamped)


def build_release_sdist(repo: Path, version: str) -> Path:
    """Follows the steps in release.yml."""
    copy_tracked_files(repo)
    set_version(repo, version)
    subprocess.run(
        ["uv", "build", "--sdist"],
        cwd=repo,
        capture_output=True,
        text=True,
        timeout=300,
        check=True,
    )
    return repo / "dist" / f"tasktree-{version}.tar.gz"


def flake_using(sdist: Path) -> str:
    return f"""
{{
  inputs.tasktree.url = "tarball+file://{sdist}";
  inputs.nixpkgs.follows = "tasktree/nixpkgs";

  outputs = {{ self, nixpkgs, tasktree }}: {{
    devShells = builtins.mapAttrs (system: packages: {{
      default = nixpkgs.legacyPackages.${{system}}.mkShellNoCC {{
        packages = [ packages.default ];
      }};
    }}) tasktree.packages;
  }};
}}
"""


def commit_everything(repo: Path) -> str:
    """Returns the commit's hash."""
    git(repo, "init", "--quiet")
    git(repo, "add", "--all")
    identity = ["-c", "user.name=Test", "-c", "user.email=test@example.com"]
    signing = ["-c", "commit.gpgsign=false"]
    git(repo, *identity, *signing, "commit", "--quiet", "--message", "Test")
    return git(repo, "rev-parse", "HEAD")


@unittest.skipUnless(is_nix_available(), "Nix with flakes not available")
class TestNixPackage(unittest.TestCase):
    """
    The flake lists the dependencies by their nixpkgs names, separately from
    pyproject.toml. The build fails if one that pyproject.toml needs is missing.
    """

    @classmethod
    def setUpClass(cls):
        cls.bin = build_flake(REPO_FLAKE) / "bin"

    def test_tt_runs(self):
        result = self._run("tt", "--version")

        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertIn("task-tree version", result.stdout)

    def test_tt_finds_the_recipe_schema(self):
        """The schema is outside the package, so the wheel must carry a copy."""
        result = self._run("tt", "--schema")

        self.assertEqual(result.returncode, 0, msg=result.stderr)
        authored = REPO_ROOT / "schema" / "tasktree-schema.json"
        self.assertEqual(result.stdout.strip(), authored.read_text().strip())

    def test_language_server_starts(self):
        """With nothing to read, it starts and then stops."""
        result = self._run("tt-lsp")

        self.assertEqual(result.returncode, 0, msg=result.stderr)

    def _run(self, command: str, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [str(self.bin / command), *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
        )


@unittest.skipUnless(is_nix_available(), "Nix with flakes not available")
class TestNixPackageVersion(unittest.TestCase):
    """
    pyproject.toml has a placeholder version, except in a release's sdist. Nix
    tells a flake its commit but not its tag, so the commit is the most that a
    build from the repo can say about itself.
    """

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # Nix does not accept a path that goes through a symlink, as macOS's does
        self.repo = Path(tmp.name).resolve()
        copy_tracked_files(self.repo)

    def test_build_from_a_commit_names_the_commit(self):
        commit = commit_everything(self.repo)

        version = reported_version(f"git+file://{self.repo}")

        self.assertEqual(version, f"0.0.0.dev0+g{commit[:7]}")

    def test_build_with_uncommitted_changes_says_so(self):
        commit = commit_everything(self.repo)
        with (self.repo / "README.md").open("a") as readme:
            readme.write("A change\n")

        version = reported_version(f"git+file://{self.repo}")

        self.assertEqual(version, f"0.0.0.dev0+g{commit[:7]}.dirty")

    def test_build_without_a_commit_keeps_the_placeholder(self):
        version = reported_version(f"path:{self.repo}")

        self.assertEqual(version, "0.0.0.dev0+local")

    def test_real_version_is_reported_as_it_is(self):
        set_version(self.repo, "1.6.0")
        commit_everything(self.repo)

        version = reported_version(f"git+file://{self.repo}")

        self.assertEqual(version, "1.6.0")


@unittest.skipUnless(is_nix_available(), "Nix with flakes not available")
@unittest.skipIf(shutil.which("uv") is None, "sdist build needs the uv CLI")
class TestReleaseSdistAsFlake(unittest.TestCase):
    """
    A project adds Tasktree to its flake by using the sdist that is attached to
    a release, since that is the only place that has the release's version.
    """

    def test_devshell_provides_the_released_commands(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        sdist = build_release_sdist(root / "tasktree", "1.6.0")
        project = root / "project"
        project.mkdir()
        (project / "flake.nix").write_text(flake_using(sdist))

        result = subprocess.run(
            ["nix", "develop", f"path:{project}", "--command", "sh", "-c"]
            + ["command -v tt tt-lsp && tt --version"],
            capture_output=True,
            text=True,
            timeout=600,
        )

        self.assertEqual(result.returncode, 0, msg=result.stderr)
        tt, tt_lsp, version = result.stdout.splitlines()
        self.assertRegex(tt, r"^/nix/store/.*/bin/tt$")
        self.assertRegex(tt_lsp, r"^/nix/store/.*/bin/tt-lsp$")
        self.assertEqual(version, "task-tree version 1.6.0")


if __name__ == "__main__":
    unittest.main()
