"""E2E test for the help of one task."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from . import run_tasktree_cli

RECIPE = """
tasks:
  prepare:
    cmd: echo prepared > prepared.txt

  deploy:
    desc: Deploy the service
    deps: [prepare]
    args:
      - region: { desc: Where to deploy to }
      - e|env: { choices: [staging, prod], default: staging }
    cmd: echo {{ arg.region }} > out.txt
"""


class TestTaskHelp(unittest.TestCase):
    """
    Test that a real command line gets help, or runs the task, as it should.
    """

    def test_help_and_then_a_run(self):
        """
        Test that help runs nothing, and that --help can still be a value.
        """
        with TemporaryDirectory() as folder:
            project = Path(folder)
            (project / "tasktree.yaml").write_text(RECIPE)

            for words in (["--help"], ["-h"], ["--env", "prod", "--help"]):
                with self.subTest(words):
                    result = run_tasktree_cli(["deploy", *words], cwd=project)

                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    for text in (
                        "Usage: tt deploy [ARGUMENTS]",
                        "Deploy the service",
                        "Where to deploy to [required]",
                        "-e, --env [staging|prod]",
                    ):
                        self.assertIn(text, result.stdout)
                    self.assertEqual(
                        [path.name for path in project.iterdir()], ["tasktree.yaml"]
                    )

            result = run_tasktree_cli(["deploy", "--region", "--help"], cwd=project)

            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual((project / "out.txt").read_text().strip(), "--help")
