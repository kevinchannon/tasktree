"""Unit tests for the user guide that --docs prints."""

import re
import unittest

from tasktree.user_guide import user_guide, user_guide_path


class TestUserGuide(unittest.TestCase):
    """
    The guide is the README, unchanged, with the same primer at each end.
    """

    def setUp(self):
        self.guide = user_guide("1.2.3")
        self.before, self.readme, self.after = self.guide.partition(
            user_guide_path().read_bytes()
        )

    def test_the_readme_is_unchanged(self):
        self.assertTrue(self.readme, "the README is not in the guide verbatim")

    def test_the_same_primer_is_at_each_end(self):
        primer = self.before.partition(b"\n---\n")[0].strip()

        self.assertIn(b"NOTE FOR AI AGENTS", primer)
        self.assertEqual(self.after.partition(b"\n---\n")[2].strip(), primer)

    def test_ten_lines_from_either_end_hold_the_whole_primer(self):
        """An agent may see no more than `head` or `tail` shows by default."""
        self.assertLessEqual(len(self.before.splitlines()), 10)
        self.assertLessEqual(len(self.after.splitlines()), 10)

    def test_the_primer_gives_the_number_of_lines_printed(self):
        stated = re.findall(rb"It is (\d+) lines long", self.guide)

        self.assertEqual(stated, [b"%d" % self.guide.count(b"\n")] * 2)

    def test_the_primer_gives_the_version(self):
        self.assertIn(b"version 1.2.3", self.before)

    def test_the_guide_ends_with_one_newline(self):
        """Otherwise the count would disagree with `wc -l`, or a line be blank."""
        self.assertRegex(self.guide, rb"[^\n]\n\Z")


if __name__ == "__main__":
    unittest.main()
