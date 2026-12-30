"""
The flake lists Tasktree's dependencies by their nixpkgs names, separately
from pyproject.toml. A Nix build fails if one is missing, but does not notice
one that is no longer needed.
"""

import re
import tomllib
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).parents[2]


def pyproject_dependencies() -> list[str]:
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
    requirements = pyproject["project"]["dependencies"]
    return sorted(re.match(r"[\w.-]+", item).group() for item in requirements)


def flake_dependencies() -> list[str]:
    flake = (REPO_ROOT / "flake.nix").read_text()
    names = re.search(r"\sdependencies = with [\w.]+; \[(.*?)\]", flake, re.DOTALL)
    return sorted(names.group(1).split())


class TestNixDependencies(unittest.TestCase):
    def test_flake_has_the_same_dependencies_as_pyproject(self):
        self.assertEqual(flake_dependencies(), pyproject_dependencies())


if __name__ == "__main__":
    unittest.main()
