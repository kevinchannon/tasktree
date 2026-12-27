"""Unit tests for matching paths against glob patterns."""

import unittest
from functools import reduce
from pathlib import PurePosixPath, PureWindowsPath
from unittest.mock import patch

from tasktree.globbing import PartialMatch, expand_braces, split_at_first_wildcard


def matches(pattern: str, path: str) -> bool:
    segments = path.split("/") if path else []
    return reduce(PartialMatch.enter, segments, PartialMatch.start(pattern)).is_complete


class TestMatches(unittest.TestCase):
    """
    Test the meaning of each piece of glob syntax.
    """

    def _check(self, pattern: str, matching: list[str], others: list[str]) -> None:
        for path in matching:
            with self.subTest(pattern=pattern, path=path):
                self.assertTrue(matches(pattern, path))
        for path in others:
            with self.subTest(pattern=pattern, path=path):
                self.assertFalse(matches(pattern, path))

    def test_literal(self):
        self._check("src/a.c", ["src/a.c"], ["src/a.cc", "a.c", "x/src/a.c", "src"])

    def test_matching_is_case_sensitive(self):
        self._check("a.js", ["a.js"], ["A.js", "a.JS"])

    def test_regex_syntax_is_literal(self):
        self._check("a+(b).c", ["a+(b).c"], ["aab.c", "a+(b)xc"])

    def test_question_mark_is_one_character(self):
        self._check("a?c", ["abc", "a.c"], ["ac", "abbc", "a/c"])

    def test_star_stays_within_a_segment(self):
        self._check("*.js", ["a.js", ".js", "a.b.js"], ["d/a.js", "a.jsx"])
        self._check("src/*/a.c", ["src/x/a.c"], ["src/a.c", "src/x/y/a.c"])

    def test_wildcards_match_hidden_files(self):
        self._check("*.js", [".hidden.js"], [])
        self._check("?a", [".a"], [])
        self._check("**/*.js", [".git/a.js", "d/.hidden.js"], [])

    def test_spaces_are_ordinary_characters(self):
        self._check("my dir/*.js", ["my dir/a b.js"], ["my/a.js", "dir/a.js"])

    def test_character_set(self):
        self._check("[ab].js", ["a.js", "b.js"], ["c.js", "ab.js", ".js"])
        self._check("[a-c]", ["a", "b", "c"], ["d", "-"])

    def test_negated_character_set(self):
        self._check("[!a].js", ["b.js"], ["a.js", ".js"])
        self._check("[!a-c]", ["d"], ["a", "b", "c"])

    def test_unclosed_bracket_is_literal(self):
        self._check("a[b", ["a[b"], ["ab"])

    def test_a_set_can_hold_a_closing_bracket(self):
        self._check("[]a]", ["]", "a"], ["b", "[]a]"])

    def test_a_separator_always_separates_even_inside_brackets(self):
        self._check("a[/]b", ["a[/]b"], ["a/b"])

    def test_a_set_holding_a_special_character_makes_it_literal(self):
        self._check("a[*]", ["a*"], ["ab", "a"])
        self._check("a[?]", ["a?"], ["ab"])
        self._check("x[[]1].js", ["x[1].js"], ["x1.js"])

    def test_double_star_is_any_number_of_directories(self):
        self._check(
            "foo/**/*.bar",
            ["foo/x.bar", "foo/a/x.bar", "foo/a/b/x.bar"],
            ["x.bar", "foo/a/x.baz", "other/foo/x.bar", "foobar/x.bar"],
        )

    def test_leading_double_star(self):
        self._check("**/a.c", ["a.c", "x/a.c", "x/y/a.c"], ["ba.c", "a.c/b"])

    def test_trailing_double_star_is_every_file_below(self):
        self._check("foo/**", ["foo/a", "foo/a/b/c"], ["foo", "bar/a"])
        self._check("**", ["a", "a/b/c"], [])

    def test_several_double_stars(self):
        self._check(
            "a/**/b/**/*.c",
            ["a/b/x.c", "a/1/b/x.c", "a/b/2/x.c", "a/1/2/b/3/4/x.c"],
            ["a/x.c", "b/x.c", "a/1/x.c"],
        )
        self._check("a/**/**/b", ["a/b", "a/1/b", "a/1/2/b"], ["a", "b"])

    def test_double_star_within_a_segment_is_a_star(self):
        self._check("a**.js", ["a.js", "abc.js"], ["a/b.js"])

    def test_redundant_separators_and_dots_are_ignored(self):
        self._check("./src/*.c", ["src/a.c"], ["a.c"])
        self._check("src//./*.c", ["src/a.c"], ["a.c"])

    def test_trailing_separator_is_ignored(self):
        self._check("foo/", ["foo"], ["foo/a"])

    def test_empty_pattern_matches_no_file(self):
        self._check("", [], ["a", "a/b"])

    def test_no_pattern_matches_an_empty_path(self):
        self._check("a", [], [""])
        self._check("*", [], [""])
        self._check("**", [], [""])

    def test_backslash_is_a_separator_on_windows(self):
        with patch("tasktree.globbing.PurePath", PureWindowsPath):
            self._check(r"src\**\*.c", ["src/a.c", "src/x/y/a.c"], ["a.c"])
            self._check(r"src\sub/*.c", ["src/sub/a.c"], ["src/a.c"])

    def test_backslash_is_part_of_a_name_elsewhere(self):
        with patch("tasktree.globbing.PurePath", PurePosixPath):
            self._check(r"src\*.c", [r"src\a.c"], ["src/a.c"])

    def test_many_double_stars_stay_fast(self):
        """Trying every way to share out the directories would take hours here."""
        deep_path = "/".join(["d"] * 40)
        self._check("/".join(["**/d"] * 12) + "/nope", [], [deep_path])
        self._check("/".join(["**"] * 12) + "/nope", [], [deep_path])

    def test_parent_directory_after_a_wildcard(self):
        self._check("*/../a.c", ["a.c"], ["x/a.c"])
        self._check("*/x/../a.c", ["y/a.c"], ["a.c", "y/x/a.c"])
        self._check("**/../a.c", ["a.c", "x/y/a.c"], ["b.c"])


class TestSplitAtFirstWildcard(unittest.TestCase):
    """
    Test finding the part of a pattern that needs no search.
    """

    def _check(self, *cases: tuple[str, tuple[str, str]]) -> None:
        for pattern, expected in cases:
            with self.subTest(pattern=pattern):
                self.assertEqual(split_at_first_wildcard(pattern), expected)

    def test_split(self):
        self._check(
            ("src/x/*.c", ("src/x", "*.c")),
            ("src/a?/b/*.c", ("src", "a?/b/*.c")),
            ("[ab]/c", (".", "[ab]/c")),
            ("*.c", (".", "*.c")),
            ("src/a.c", ("src/a.c", "")),
            ("../shared/*.h", ("../shared", "*.h")),
            ("/build/**/*.so", ("/build", "**/*.so")),
            ("/*.so", ("/", "*.so")),
        )

    def test_windows_separators(self):
        with patch("tasktree.globbing.PurePath", PureWindowsPath):
            self._check(
                (r"src\x\*\a.c", ("src/x", "*/a.c")),
                (r"C:\src\**\*.c", ("C:/src", "**/*.c")),
                ("/build/*.so", ("/build", "*.so")),
            )


class TestExpandBraces(unittest.TestCase):
    """
    Test turning a pattern with alternatives into one pattern for each.
    """

    def _check(self, pattern: str, expected: list[str]) -> None:
        with self.subTest(pattern=pattern):
            self.assertEqual(expand_braces(pattern), expected)

    def test_no_braces(self):
        self._check("src/**/*.c", ["src/**/*.c"])

    def test_alternatives(self):
        self._check("{a,b}", ["a", "b"])
        self._check("src/*.{js,ts,jsx}", ["src/*.js", "src/*.ts", "src/*.jsx"])

    def test_an_alternative_can_be_empty(self):
        self._check("a.c{,.bak}", ["a.c", "a.c.bak"])

    def test_alternatives_can_hold_wildcards_and_separators(self):
        self._check("{src/**,lib}/*.c", ["src/**/*.c", "lib/*.c"])

    def test_several_groups_give_every_combination(self):
        self._check("{a,b}/{c,d}", ["a/c", "a/d", "b/c", "b/d"])

    def test_groups_can_nest(self):
        self._check("x{a,{b,c}d}", ["xa", "xbd", "xcd"])

    def test_repeated_alternatives_are_given_once(self):
        self._check("{a,a}", ["a"])

    def test_braces_that_hold_no_comma_or_do_not_close_are_literal(self):
        for pattern in ("{a}", "{}", "{a,b", "a,b}", "a,b"):
            self._check(pattern, [pattern])
        self._check("{a}{b,c}", ["{a}b", "{a}c"])

    def test_a_brace_in_a_set_is_literal(self):
        self._check("[{]a,b}", ["[{]a,b}"])


if __name__ == "__main__":
    unittest.main()
