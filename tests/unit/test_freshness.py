"""Unit tests for the filesystem freshness probe abstraction."""

import os
import platform
import shlex
import shutil
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from helpers.globs import (
    CASES,
    LINK_CASES,
    ODD_NAME_CASES,
    create_files,
    create_links,
    create_oddly_named_files,
)
from tasktree.freshness import CannotLookUpFiles, HostProbe, RunnerProbe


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

    def test_existing_files_are_names_not_patterns(self):
        with TemporaryDirectory() as tmpdir:
            create_files(Path(tmpdir))
            absolute = (Path(tmpdir) / "a.js").as_posix()
            existing = HostProbe(Path(tmpdir)).existing_files(
                ["x[1].js", "foo/top.bar", absolute, "*.js", "foo", "absent"]
            )
            self.assertEqual(existing, {"x[1].js", "foo/top.bar", absolute})

    def test_a_file_deleted_during_the_lookup_is_left_out(self):
        with TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            (base / "a.c").write_text("a")
            with patch.object(Path, "stat", side_effect=FileNotFoundError):
                result = HostProbe(base).stat_patterns(["*.c"])

            self.assertEqual(result, {"*.c": {}})

    @unittest.skipUnless(platform.system() == "Windows", "Windows junctions")
    def test_double_star_does_not_enter_a_junction(self):
        with TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            (base / "a.c").write_text("a")
            subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(base / "loop"), str(base)],
                check=True,
                capture_output=True,
            )

            result = HostProbe(base).stat_patterns(["**/*.c", "loop/*.c", "*/*.c"])

            self.assertEqual(list(result["**/*.c"]), ["a.c"])
            self.assertEqual(list(result["loop/*.c"]), ["loop/a.c"])
            self.assertEqual(list(result["*/*.c"]), ["loop/a.c"])

    @unittest.skipIf(platform.system() == "Windows", "names Windows does not allow")
    def test_odd_names(self):
        with TemporaryDirectory() as tmpdir:
            create_oddly_named_files(Path(tmpdir))
            for pattern, expected in ODD_NAME_CASES:
                with self.subTest(pattern=pattern):
                    result = HostProbe(Path(tmpdir)).stat_patterns([pattern])
                    self.assertEqual(sorted(result[pattern]), expected)

    def test_links(self):
        with TemporaryDirectory() as tmpdir:
            try:
                create_links(Path(tmpdir))
            except OSError as e:
                # Windows allows links only to administrators and in developer mode
                self.skipTest(f"cannot create a symbolic link: {e}")

            for pattern, expected in LINK_CASES:
                with self.subTest(pattern=pattern):
                    result = HostProbe(Path(tmpdir)).stat_patterns([pattern])
                    self.assertEqual(sorted(result[pattern]), expected)

    def test_unreadable_directory_is_passed_over(self):
        with TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            create_files(base)
            scandir = os.scandir

            def refuse_one_directory(directory):
                if Path(directory) == base / "foo" / "one":
                    raise PermissionError(directory)
                return scandir(directory)

            with patch("tasktree.freshness.os.scandir", refuse_one_directory):
                result = HostProbe(base).stat_patterns(["foo/**/*.bar", "foo/one/*.bar"])

            self.assertEqual(
                sorted(result["foo/**/*.bar"]), ["foo/.hidden/h.bar", "foo/top.bar"]
            )
            self.assertEqual(result["foo/one/*.bar"], {})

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


class TestRunnerProbe(unittest.TestCase):
    """
    Test the container freshness probe, with a stub standing in for the container.
    """

    def _look_up(self, patterns: list[str], *replies: str):
        """
        Look patterns up in a container that gives these replies, one per run.

        Returns the result and the searches that each run was asked for.
        """
        remaining = list(replies)
        runs = []

        def fake_run(argv, stdin):
            self.assertEqual(argv, ["sh", "-s", "/work"])
            runs.append(_searches(stdin))
            return remaining.pop(0)

        return RunnerProbe("/work", fake_run).stat_patterns(patterns), runs

    def test_asks_only_for_what_each_pattern_could_match(self):
        """Each search is a place to start, how deep to go, and a name to look for."""
        for pattern, search in [
            ("a.txt", ["./a.txt", "0", "*"]),
            ("*.c", ["./.", "1", "*.c"]),
            ("src/*/x[ab]y.c", ["./src", "2", "*y.c"]),
            ("src/**/*.c", ["./src", "9999", "*.c"]),
            ("src/**", ["./src", "9999", "*"]),
            ("/build/*.so", ["/build", "1", "*.so"]),
            ("-x/*.c", ["./-x", "1", "*.c"]),
        ]:
            with self.subTest(pattern=pattern):
                _, runs = self._look_up([pattern], "")
                self.assertEqual(runs, [[search]])

    def test_all_patterns_share_one_run(self):
        result, runs = self._look_up(
            ["a.txt", "build/*.bin", "absent/*"],
            "1 f 1000 ./build/a.bin//\n1 f 1001 ./build/b.bin//\n0 f 1002 ./a.txt//\n",
        )

        self.assertEqual(len(runs), 1)
        self.assertEqual(result["a.txt"], {"a.txt": 1002.0})
        self.assertEqual(
            result["build/*.bin"], {"build/a.bin": 1000.0, "build/b.bin": 1001.0}
        )
        self.assertEqual(result["absent/*"], {})

    def test_listed_files_that_do_not_match_are_left_out(self):
        result, _ = self._look_up(
            ["src/*/a?.c"],
            "0 f 1 ./src/x/ab.c//\n0 f 1 ./src/x/abc.c//\n0 f 1 ./src/ab.c//\n",
        )
        self.assertEqual(result, {"src/*/a?.c": {"src/x/ab.c": 1.0}})

    def test_a_named_link_to_a_directory_is_searched_in_a_second_run(self):
        result, runs = self._look_up(
            ["packages/*/src/**/*.ts"],
            "0 d 0 ./packages/one//\n",
            "0 f 5 ./packages/one/src/x/a.ts//\n",
        )

        self.assertEqual(runs[1], [["./packages/one", "9999", "*.ts"]])
        self.assertEqual(
            result["packages/*/src/**/*.ts"], {"packages/one/src/x/a.ts": 5.0}
        )

    def test_double_star_does_not_enter_a_link(self):
        _, runs = self._look_up(["packages/**/*.ts"], "0 d 0 ./packages/one//\n")
        self.assertEqual(len(runs), 1)

    def test_existing_files_are_searched_for_by_name(self):
        runs = []

        def fake_run(argv, stdin):
            runs.append(_searches(stdin))
            return "0 f 1 ./x[1].js//\n"

        existing = RunnerProbe("/work", fake_run).existing_files(["x[1].js", "/a*"])

        self.assertEqual(existing, {"x[1].js"})
        self.assertEqual(runs, [[["./x[1].js", "0", "*"], ["/a*", "0", "*"]]])

    def test_the_command_is_no_longer_for_many_files(self):
        """Windows limits its length."""
        paths = [f"some/quite/deep/directory/file-{i}.txt" for i in range(3000)]
        commands = []

        def fake_run(argv, stdin):
            commands.append(argv)
            return "".join(
                f"{i} f 1 {start}//\n"
                for i, (start, _, _) in enumerate(_searches(stdin))
            )

        probe = RunnerProbe("/work", fake_run)

        self.assertEqual(probe.existing_files(paths), set(paths))
        self.assertTrue(all(probe.stat_patterns(paths).values()))
        self.assertEqual(commands, [["sh", "-s", "/work"]] * 2)

    def test_empty_patterns_short_circuits(self):
        """No patterns means no container call and an empty result."""
        result, runs = self._look_up([])

        self.assertEqual(result, {})
        self.assertEqual(runs, [], "runner should not be invoked for empty patterns")

    def test_a_line_break_in_a_name_does_not_end_it(self):
        result, _ = self._look_up(
            ["*.txt"],
            "0 f 1 ./a\nb.txt//\n0 f 2 ./\n0 f 3 c.txt//\n0 f 4 ./d.txt//\n",
        )
        self.assertEqual(
            result["*.txt"], {"a\nb.txt": 1.0, "\n0 f 3 c.txt": 2.0, "d.txt": 4.0}
        )

    def test_an_image_that_cannot_list_files_is_an_error(self):
        """No files found would look like nothing having changed."""
        with self.assertRaisesRegex(CannotLookUpFiles, "^find$"):
            self._look_up(["*.txt"], "missing find\n")

    def test_ignores_malformed_records(self):
        result, _ = self._look_up(
            ["*.txt"],
            "garbage//\n0 f ? ./b.txt//\n9 f 1 ./c.txt//\n0 f 1002 ./a.txt//\n\n",
        )
        self.assertEqual(result["*.txt"], {"a.txt": 1002.0})


@unittest.skipUnless(platform.system() == "Linux", "needs Linux's stat")
class TestRunnerProbeScript(unittest.TestCase):
    """
    Test the real script, with this machine standing in for the container.
    """

    def test_names_that_mean_something_to_a_shell(self):
        # The last two are not valid text
        names = ["it's $HOME.txt", "`id`;#.txt", "a\nb.txt", "a\rb.txt"]
        names += ["\udcff.txt", "\udcfe.txt"]
        with TemporaryDirectory() as tmpdir:
            for name in names:
                (Path(tmpdir) / name).write_text("1")
            probe = RunnerProbe(tmpdir, _run_locally)

            self.assertEqual(probe.existing_files(names), set(names))
            for name, matches in probe.stat_patterns(names).items():
                with self.subTest(name=name):
                    self.assertEqual(list(matches), [name])

    def test_a_file_deleted_during_the_lookup_does_not_shift_the_times(self):
        with TemporaryDirectory() as tmpdir, TemporaryDirectory() as tools:
            for i, name in enumerate(["a.txt", "b.txt", "c.txt", "d.txt"]):
                (Path(tmpdir) / name).write_text("1")
                os.utime(Path(tmpdir) / name, (1000 + i, 1000 + i))
            # Deletes a file when it is first asked for times
            stat = Path(tools) / "stat"
            stat.write_text(
                "#!/bin/sh\n"
                f'case "$*" in *%Y*) rm -f {tmpdir}/b.txt;; esac\n'
                f'exec {shutil.which("stat")} "$@"\n'
            )
            stat.chmod(0o755)

            path = f"{tools}{os.pathsep}{os.environ['PATH']}"
            with patch.dict(os.environ, {"PATH": path}):
                result = RunnerProbe(tmpdir, _run_locally).stat_patterns(["*.txt"])

            self.assertEqual(
                result["*.txt"], {"a.txt": 1000.0, "c.txt": 1002.0, "d.txt": 1003.0}
            )

    def test_script_succeeds_when_the_last_pattern_matches_nothing(self):
        """A failing script would be reported as a failure of the user's task."""
        with TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "a.txt").write_text("a")

            for patterns in (["absent/*"], ["a.txt", "absent/*"]):
                with self.subTest(patterns=patterns):
                    result = RunnerProbe(tmpdir, _run_locally).stat_patterns(patterns)
                    self.assertEqual(result["absent/*"], {})

    def test_every_kind_of_pattern(self):
        with TemporaryDirectory() as tmpdir:
            create_files(Path(tmpdir))
            result = RunnerProbe(tmpdir, _run_locally).stat_patterns(
                [pattern for pattern, _ in CASES]
            )
            for pattern, expected in CASES:
                with self.subTest(pattern=pattern):
                    self.assertEqual(sorted(result[pattern]), expected)

    def test_existing_files(self):
        with TemporaryDirectory() as tmpdir:
            create_files(Path(tmpdir))
            existing = RunnerProbe(tmpdir, _run_locally).existing_files(
                ["x[1].js", "foo/top.bar", "*.js", "foo", "absent"]
            )
            self.assertEqual(existing, {"x[1].js", "foo/top.bar"})

    def test_odd_names(self):
        with TemporaryDirectory() as tmpdir:
            create_oddly_named_files(Path(tmpdir))
            result = RunnerProbe(tmpdir, _run_locally).stat_patterns(
                [pattern for pattern, _ in ODD_NAME_CASES]
            )
            for pattern, expected in ODD_NAME_CASES:
                with self.subTest(pattern=pattern):
                    self.assertEqual(sorted(result[pattern]), expected)

    def test_links(self):
        with TemporaryDirectory() as tmpdir:
            create_links(Path(tmpdir))
            result = RunnerProbe(tmpdir, _run_locally).stat_patterns(
                [pattern for pattern, _ in LINK_CASES]
            )
            for pattern, expected in LINK_CASES:
                with self.subTest(pattern=pattern):
                    self.assertEqual(sorted(result[pattern]), expected)


def _searches(stdin: str) -> list[list[str]]:
    """The arguments of each search that follows the script."""
    words = shlex.split(stdin.removeprefix(RunnerProbe._SCRIPT))
    return [words[i + 1 : i + 4] for i in range(0, len(words), 4)]


def _run_locally(argv: list[str], stdin: str) -> str:
    output = subprocess.run(
        argv,
        check=True,
        input=stdin.encode("utf-8", errors="surrogateescape"),
        stdout=subprocess.PIPE,
    ).stdout
    return output.decode("utf-8", errors="surrogateescape")


if __name__ == "__main__":
    unittest.main()
