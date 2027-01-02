"""E2E tests for what an ad hoc script prints, and its exit code."""

import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from e2e import run_tasktree_cli


class TestAdHocOutput(unittest.TestCase):
    """
    Test that only the command's output is seen.
    """

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def _run(
        self, text: str, *args: str, options: tuple[str, ...] = ()
    ) -> subprocess.CompletedProcess:
        (self.folder / "greet").write_text(text)
        return run_tasktree_cli([*options, "-a", "greet", *args], cwd=self.folder)

    def _path_with_tt(self, before: str = "") -> str:
        """
        A PATH with a stand-in for an installed tt, which runs the code under
        test, after any other shell command.
        """
        tt = self.folder / "bin" / "tt"
        tt.parent.mkdir(exist_ok=True)
        tt.write_text(
            f'#!/bin/sh\n{before}\nexec "{sys.executable}" -m tasktree.cli "$@"\n'
        )
        tt.chmod(0o755)
        return f"{tt.parent}{os.pathsep}{os.environ['PATH']}"

    @unittest.skipIf(os.name == "nt", "the stand-in for tt is a shell script")
    def test_install_check_notices_extra_output(self):
        """
        Test the script that checks each release, as GitHub Actions runs it: it
        has to run a script, and not decide that this version has none.
        """
        check = Path(__file__).parents[2] / ".github" / "check-ad-hoc-script.sh"
        for before, code, said in (
            ("", 0, "tt runs ad hoc scripts"),
            ("echo Running: greet", 1, "::error::"),
        ):
            with self.subTest(before):
                result = subprocess.run(
                    [check],
                    env={
                        **os.environ,
                        "PATH": self._path_with_tt(before),
                        "GITHUB_ACTIONS": "true",
                    },
                    capture_output=True,
                    text=True,
                    timeout=60,
                )

                self.assertIn(said, result.stdout, result.stderr)
                self.assertEqual(result.returncode, code)

    def test_prints_only_what_the_command_does(self):
        """
        Test both streams, for a command that succeeds and one that fails.
        """
        for code in (0, 3):
            with self.subTest(code):
                # Redirected first, or cmd prints the space before it
                result = self._run(f"cmd: |\n  echo out\n  >&2 echo err\n  exit {code}\n")

                self.assertEqual(result.stdout.split(), ["out"])
                self.assertEqual(result.stderr.split(), ["err"])
                self.assertEqual(result.returncode, code)

    def test_mistakes_go_to_stderr(self):
        """
        Test one in the arguments, one in the script, and one in its command.
        """
        for text, args in (
            ("cmd: echo ran", ["--nonsense"]),
            ("cmd: echo ran\ndeps: [a]", []),
            ("cmd: echo ran {{ arg.missing }}", []),
        ):
            with self.subTest(text):
                result = self._run(text, *args)

                self.assertEqual((result.returncode, result.stdout), (1, ""))
                self.assertNotEqual(result.stderr, "")
                self.assertNotIn("Traceback", result.stderr)

    def test_help_goes_to_stdout(self):
        """
        Test that it does at any log level, as it was asked for.
        """
        for options in ((), ("--log-level", "error")):
            with self.subTest(options):
                result = self._run("cmd: echo ran", "--help", options=options)

                self.assertEqual((result.returncode, result.stderr), (0, ""))
                self.assertIn("Usage: greet", result.stdout)

    def test_log_level_shows_messages_on_stderr(self):
        """
        Test that the command's output can still be piped.
        """
        for level in ("info", "debug"):
            with self.subTest(level):
                result = self._run("cmd: echo out", options=("--log-level", level))

                self.assertEqual(result.stdout.split(), ["out"])
                self.assertIn("Running: greet", result.stderr)

    @unittest.skipIf(os.name == "nt", "Windows has no signals to end a command with")
    def test_a_signal_is_reported_as_a_shell_does(self):
        """
        Test a command that is ended by SIGTERM, which is 15.
        """
        result = self._run("cmd: kill -TERM $$")

        self.assertEqual((result.returncode, result.stdout, result.stderr), (143, "", ""))

    @unittest.skipIf(os.name == "nt", "Windows does not use a script's first line")
    def test_runs_through_its_first_line(self):
        """
        Test the line that the user guide gives, with a stand-in for an
        installed tt that runs the code under test.
        """
        path = self._path_with_tt()
        script = self.folder / "greet"
        script.write_text(
            "#!/usr/bin/env -S tt -a\n"
            "args: [{ n|name: {} }]\n"
            "cmd: echo hello {{ arg.name }}; exit 3\n"
        )
        script.chmod(0o755)

        result = subprocess.run(
            ["./greet", "--name", "Ann B"],
            cwd=self.folder,
            env={**os.environ, "PATH": path},
            capture_output=True,
            text=True,
            timeout=30,
        )

        self.assertEqual(
            (result.returncode, result.stdout, result.stderr), (3, "hello Ann B\n", "")
        )

    def test_reads_what_is_piped_to_it(self):
        """
        Test that standard input reaches the command.
        """
        (self.folder / "greet").write_text("cmd: sort")
        result = subprocess.run(
            [sys.executable, "-m", "tasktree.cli", "-a", "greet"],
            cwd=self.folder,
            input="b\na\n",
            capture_output=True,
            text=True,
            timeout=30,
        )

        self.assertEqual(result.stdout.split(), ["a", "b"])


if __name__ == "__main__":
    unittest.main()
