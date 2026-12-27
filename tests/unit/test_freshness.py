"""Unit tests for the filesystem freshness probe abstraction."""

import os
import platform
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from helpers.globs import CASES, create_files
from tasktree.freshness import HostProbe, RunnerProbe


class TestHostProbe(unittest.TestCase):
    """
    Test the host-filesystem freshness probe.
    """

    def test_literal_path_returns_mtime(self):
        """A literal (non-glob) pattern returns the file's mtime."""
        with TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            (base / "out.txt").write_text("hi")

            result = HostProbe(base).stat_patterns(["out.txt"])

            self.assertIn("out.txt", result["out.txt"])
            self.assertEqual(
                result["out.txt"]["out.txt"], (base / "out.txt").stat().st_mtime
            )

    def test_absolute_pattern_inside_the_base_dir_is_keyed_relatively(self):
        """An absolute pattern matches, and shares its key with a relative one."""
        with TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            (base / "out.txt").write_text("hi")
            pattern = f"{base.as_posix()}/*.txt"

            result = HostProbe(base).stat_patterns([pattern])

            self.assertEqual(list(result[pattern]), ["out.txt"])

    def test_absolute_pattern_outside_the_base_dir_keeps_its_path(self):
        with TemporaryDirectory() as tmpdir, TemporaryDirectory() as elsewhere:
            target = Path(elsewhere) / "lib.a"
            target.write_text("hi")
            pattern = target.as_posix()

            result = HostProbe(Path(tmpdir)).stat_patterns([pattern])

            self.assertEqual(list(result[pattern]), [pattern])

    def test_glob_expands_to_relative_paths(self):
        """A glob returns matched files keyed by path relative to the base dir."""
        with TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            (base / "build").mkdir()
            (base / "build" / "a.bin").write_text("a")
            (base / "build" / "b.bin").write_text("b")

            result = HostProbe(base).stat_patterns(["build/*.bin"])

            self.assertEqual(
                set(result["build/*.bin"].keys()),
                {"build/a.bin", "build/b.bin"},
            )

    def test_non_matching_pattern_maps_to_empty(self):
        """A pattern that matches nothing maps to an empty dict (not missing)."""
        with TemporaryDirectory() as tmpdir:
            result = HostProbe(Path(tmpdir)).stat_patterns(["nope/*.txt"])
            self.assertEqual(result, {"nope/*.txt": {}})

    def test_directories_are_excluded(self):
        """Only regular files are reported; directories matched by a glob are skipped."""
        with TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            (base / "sub").mkdir()
            (base / "sub" / "file.txt").write_text("x")

            # The glob "*" matches the directory "sub" too, but it must be excluded.
            result = HostProbe(base).stat_patterns(["*"])

            self.assertNotIn("sub", result["*"])

    def test_each_pattern_keyed_separately(self):
        """Results are grouped per pattern so callers can detect a pattern with no match."""
        with TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            (base / "present.txt").write_text("x")

            result = HostProbe(base).stat_patterns(["present.txt", "absent.txt"])

            self.assertEqual(set(result["present.txt"].keys()), {"present.txt"})
            self.assertEqual(result["absent.txt"], {})

    def test_missing_base_dir_yields_empty_matches(self):
        """A non-existent base directory yields empty matches rather than erroring."""
        with TemporaryDirectory() as tmpdir:
            base = Path(tmpdir) / "does-not-exist"
            result = HostProbe(base).stat_patterns(["*.txt"])
            self.assertEqual(result, {"*.txt": {}})

    def test_every_kind_of_pattern(self):
        with TemporaryDirectory() as tmpdir:
            create_files(Path(tmpdir))
            for pattern, expected in CASES:
                with self.subTest(pattern=pattern):
                    result = HostProbe(Path(tmpdir)).stat_patterns([pattern])
                    self.assertEqual(sorted(result[pattern]), expected)

    def test_absolute_recursive_pattern(self):
        with TemporaryDirectory() as tmpdir, TemporaryDirectory() as elsewhere:
            target = Path(elsewhere) / "build" / "x" / "lib.so"
            target.parent.mkdir(parents=True)
            target.write_text("so")
            pattern = f"{Path(elsewhere).as_posix()}/build/**/*.so"

            result = HostProbe(Path(tmpdir)).stat_patterns([pattern])

            self.assertEqual(list(result[pattern]), [target.as_posix()])

    def test_pattern_above_the_base_dir(self):
        with TemporaryDirectory() as tmpdir:
            base = Path(tmpdir) / "project"
            base.mkdir()
            (Path(tmpdir) / "shared").mkdir()
            (Path(tmpdir) / "shared" / "a.h").write_text("h")

            result = HostProbe(base).stat_patterns(["../shared/*.h"])

            self.assertEqual(list(result["../shared/*.h"]), ["../shared/a.h"])

    @unittest.skipUnless(platform.system() == "Windows", "native Windows separators")
    def test_native_windows_pattern(self):
        with TemporaryDirectory() as tmpdir:
            create_files(Path(tmpdir))
            absolute = f"{tmpdir}\\foo\\**\\d*.bar"

            result = HostProbe(Path(tmpdir)).stat_patterns(
                ["foo\\**\\d*.bar", absolute]
            )

            for matches in result.values():
                self.assertEqual(list(matches), ["foo/one/two/deep.bar"])

    def test_only_double_star_stops_at_a_linked_directory(self):
        with TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            (base / "real" / "src" / "deep").mkdir(parents=True)
            (base / "real" / "src" / "deep" / "a.ts").write_text("a")
            (base / "packages").mkdir()
            _link_or_skip(self, base / "packages" / "one", base / "real")
            found = ["packages/one/src/deep/a.ts"]

            for pattern, expected in [
                ("packages/one/**/*.ts", found),
                ("packages/*/src/**/*.ts", found),
                ("packages/**/one/src/*/*.ts", found),
                ("packages/**/*.ts", []),
                ("packages/**", []),
            ]:
                with self.subTest(pattern=pattern):
                    result = HostProbe(base).stat_patterns([pattern])
                    self.assertEqual(list(result[pattern]), expected)

    def test_links_that_lead_nowhere_or_in_a_circle(self):
        with TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            (base / "a.c").write_text("a")
            _link_or_skip(self, base / "dangling.c", base / "absent")
            _link_or_skip(self, base / "self.c", base / "self.c")
            _link_or_skip(self, base / "loop", base)

            for pattern in ("*.c", "**/*.c"):
                with self.subTest(pattern=pattern):
                    result = HostProbe(base).stat_patterns([pattern])
                    self.assertEqual(list(result[pattern]), ["a.c"])

    @unittest.skipIf(
        platform.system() == "Windows" or getattr(os, "geteuid", lambda: 1)() == 0,
        "needs a directory that its owner cannot read",
    )
    def test_unreadable_directory_is_passed_over(self):
        with TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            create_files(base)
            locked = base / "foo" / "one"
            locked.chmod(0)
            try:
                result = HostProbe(base).stat_patterns(
                    ["foo/**/*.bar", "foo/one/mid.bar"]
                )
            finally:
                locked.chmod(0o755)

            self.assertEqual(
                sorted(result["foo/**/*.bar"]), ["foo/.hidden/h.bar", "foo/top.bar"]
            )
            self.assertEqual(result["foo/one/mid.bar"], {})

    def test_directories_that_cannot_match_are_not_read(self):
        with TemporaryDirectory() as tmpdir:
            create_files(Path(tmpdir))
            with patch("tasktree.freshness.os.scandir", wraps=os.scandir) as scandir:
                HostProbe(Path(tmpdir)).stat_patterns(["*/one/*.bar"])

            read = {
                Path(call.args[0]).relative_to(tmpdir).as_posix()
                for call in scandir.call_args_list
            }
            self.assertEqual(read, {".", "foo", "foo/one", "my dir"})


def _link_or_skip(test: unittest.TestCase, link: Path, target: Path) -> None:
    try:
        link.symlink_to(target, target_is_directory=target.is_dir())
    except OSError as e:
        # Windows allows links only to administrators and in developer mode
        test.skipTest(f"cannot create a symbolic link: {e}")


class TestRunnerProbe(unittest.TestCase):
    """
    Test the container freshness probe (parsing + invocation), with a stub runner
    standing in for the actual container execution.
    """

    def test_passes_base_dir_and_patterns_to_runner(self):
        """The probe invokes the runner with the base dir and each pattern as args."""
        captured = {}

        def fake_run(argv):
            captured["argv"] = argv
            return ""

        RunnerProbe("/work", fake_run).stat_patterns(["a.txt", "build/*.bin"])

        argv = captured["argv"]
        self.assertEqual(argv[0], "sh")
        self.assertEqual(argv[1], "-c")
        # After the script and the "sh" argv[0] sentinel come the base dir + patterns.
        self.assertEqual(argv[3:], ["sh", "/work", "a.txt", "build/*.bin"])

    def test_parses_output_into_per_pattern_mtimes(self):
        """Tab-separated 'pattern\\trelpath\\tmtime' lines parse into the result map."""
        def fake_run(argv):
            return (
                "build/*.bin\tbuild/a.bin\t1000\n"
                "build/*.bin\tbuild/b.bin\t1001\n"
                "a.txt\ta.txt\t1002\n"
            )

        result = RunnerProbe("/work", fake_run).stat_patterns(
            ["a.txt", "build/*.bin", "absent/*"]
        )

        self.assertEqual(result["a.txt"], {"a.txt": 1002.0})
        self.assertEqual(
            result["build/*.bin"], {"build/a.bin": 1000.0, "build/b.bin": 1001.0}
        )
        # A pattern with no output line maps to an empty dict (not missing).
        self.assertEqual(result["absent/*"], {})

    def test_empty_patterns_short_circuits(self):
        """No patterns means no container call and an empty result."""
        called = False

        def fake_run(argv):
            nonlocal called
            called = True
            return ""

        result = RunnerProbe("/work", fake_run).stat_patterns([])

        self.assertEqual(result, {})
        self.assertFalse(called, "runner should not be invoked for empty patterns")

    def test_ignores_malformed_lines(self):
        """Lines that are not 3 tab-separated fields are skipped."""
        def fake_run(argv):
            return "garbage line\na.txt\ta.txt\t1002\n\n"

        result = RunnerProbe("/work", fake_run).stat_patterns(["a.txt"])

        self.assertEqual(result["a.txt"], {"a.txt": 1002.0})

    @unittest.skipIf(platform.system() == "Windows", "needs a POSIX sh")
    def test_script_succeeds_when_the_last_pattern_matches_nothing(self):
        """A failing script would be reported as a failure of the user's task."""
        with TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "a.txt").write_text("a")

            def run_locally(argv):
                return subprocess.run(
                    argv, check=True, stdout=subprocess.PIPE, text=True
                ).stdout

            for patterns in (["absent/*"], ["a.txt", "absent/*"]):
                with self.subTest(patterns=patterns):
                    result = RunnerProbe(tmpdir, run_locally).stat_patterns(patterns)
                    self.assertEqual(result["absent/*"], {})


if __name__ == "__main__":
    unittest.main()
