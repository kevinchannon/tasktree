"""
E2E tests for the repo's own flake, which packages Tasktree for Nix.

Requires Nix with flakes usable; skipped otherwise (CI installs Nix on the
Linux and macOS legs, so the skip condition is exercised there).
"""

import subprocess
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
