"""Unit tests for matching paths against glob patterns."""

import unittest

from tasktree.globbing import matches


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

    def test_absolute_pattern(self):
        self._check("/build/**/*.so", ["/build/a.so", "/build/x/y/a.so"], ["/a.so"])

    def test_absolute_and_relative_do_not_match_each_other(self):
        self._check("/a/*.c", [], ["a/x.c"])
        self._check("**/*.c", [], ["/a/x.c"])

    def test_redundant_separators_and_dots_are_ignored(self):
        self._check("./src/*.c", ["src/a.c"], ["a.c"])
        self._check("src//./*.c", ["src/a.c"], ["a.c"])
        self._check("src/*.c", ["./src/a.c"], [])

    def test_parent_directory_is_literal(self):
        self._check("../shared/*.h", ["../shared/a.h"], ["shared/a.h"])


if __name__ == "__main__":
    unittest.main()
