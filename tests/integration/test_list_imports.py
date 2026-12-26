"""Integration tests for listing tasks from imported recipe files."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from typer.testing import CliRunner

from tasktree.cli import app
from tasktree.raw_merge import merge_recipe_files


class ListTestCase(unittest.TestCase):
    """
    Base class running `tt` against a recipe tree written to a temp dir.
    """

    FILES: dict[str, str] = {}

    def setUp(self):
        tmpdir = TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        for name, content in self.FILES.items():
            (Path(tmpdir.name) / name).write_text(content)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmpdir.name)

    def tt(self, *args: str):
        return CliRunner().invoke(app, list(args), env={"NO_COLOR": "1"})


class TestListLabelArgument(ListTestCase):
    """
    Test the optional import label after --list.
    """

    FILES = {"tasktree.yaml": "tasks:\\n  build:\\n    cmd: echo build\\n"}

    def test_more_than_one_label_is_rejected(self):
        result = self.tt("-l", "foo", "bar")

        self.assertEqual(result.exit_code, 1)
        self.assertIn("at most one import label", result.stdout)


IMPORT_TREE = {
    "tasktree.yaml": """
imports:
  - file: zed.yaml
    as: zed
  - file: foo.yaml
    as: foo
  - file: hidden.yaml
    as: hidden
tasks:
  zz-local:
    cmd: echo zz
  build:
    desc: Build it
    cmd: echo build
""",
    "zed.yaml": "tasks:\n  zed-task:\n    cmd: echo zed\n",
    "foo.yaml": """
imports:
  - file: bar.yaml
    as: bar
tasks:
  compile:
    desc: Compile foo
    cmd: echo compile
""",
    "bar.yaml": "tasks:\n  deep:\n    cmd: echo deep\n",
    "hidden.yaml": "tasks:\n  secret:\n    private: true\n    cmd: echo s\n",
}


def first_words(output: str) -> list[str]:
    return [line.split()[0] for line in output.splitlines() if line.strip()]


class TestListCollapsesImports(ListTestCase):
    """
    Test that --list shows one row per direct import, above the local tasks.
    """

    FILES = IMPORT_TREE

    def test_labels_come_first_then_local_tasks_each_alphabetical(self):
        result = self.tt("--list")

        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertEqual(
            first_words(result.stdout), ["foo", "zed", "build", "zz-local"]
        )
        self.assertIn("foo-related tasks", result.stdout)


class TestListOneImport(ListTestCase):
    """
    Test listing the contents of one import with --list <label>.
    """

    FILES = IMPORT_TREE

    def test_shows_nested_imports_then_own_tasks_under_full_names(self):
        result = self.tt("-l", "foo")

        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertEqual(first_words(result.stdout), ["foo.bar", "foo.compile"])
        self.assertIn("Compile foo", result.stdout)

    def test_dotted_label_lists_a_nested_import(self):
        result = self.tt("-l", "foo.bar")

        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertEqual(first_words(result.stdout), ["foo.bar.deep"])

    def test_label_with_only_private_tasks_says_there_are_none(self):
        for args in (["-l", "hidden"], ["hidden"]):
            with self.subTest(args=args):
                result = self.tt(*args)

                self.assertEqual(result.exit_code, 0, result.stdout)
                self.assertEqual(result.stdout.strip(), "No available tasks")

    def test_unknown_label_is_reported_then_the_top_level_is_listed(self):
        result = self.tt("-l", "nope")

        self.assertEqual(result.exit_code, 1)
        lines = result.stdout.splitlines()
        self.assertIn("No import labelled 'nope'", lines[0])
        self.assertEqual(
            first_words("\n".join(lines[1:])), ["foo", "zed", "build", "zz-local"]
        )


class TestListAsFallback(ListTestCase):
    """
    Test that giving options but no task prints the --list output.
    """

    FILES = IMPORT_TREE

    def test_no_task_lists_the_chosen_file(self):
        fallback = self.tt("-T", "foo.yaml")

        self.assertEqual(fallback.exit_code, 0, fallback.stdout)
        self.assertEqual(fallback.stdout, self.tt("-T", "foo.yaml", "-l").stdout)
        self.assertEqual(first_words(fallback.stdout), ["bar", "compile"])


class TestNameThatIsNotATask(ListTestCase):
    """
    Test giving a label, or an unknown name, where a task is expected.
    """

    FILES = {
        **IMPORT_TREE,
        # Listing must not depend on the file passing validation
        "broken.yaml": """
imports:
  - file: foo.yaml
    as: foo
tasks:
  bad:
    cmd: echo bad
    nonsense: true
""",
    }

    def test_label_lists_that_import(self):
        result = self.tt("foo.bar")

        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertEqual(result.stdout, self.tt("-l", "foo.bar").stdout)

    def test_label_lists_even_if_another_task_is_broken(self):
        result = self.tt("-T", "broken.yaml", "foo")

        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertEqual(first_words(result.stdout), ["foo.bar", "foo.compile"])

    def test_unknown_name_is_reported_then_the_top_level_is_listed(self):
        result = self.tt("nope")

        self.assertEqual(result.exit_code, 1)
        lines = result.stdout.splitlines()
        self.assertIn("Task not found: nope", lines[0])
        self.assertEqual(
            first_words("\n".join(lines[1:])), ["foo", "zed", "build", "zz-local"]
        )


class TestLabelWithArguments(ListTestCase):
    """
    Test giving arguments after an import label where a task is expected.
    """

    FILES = IMPORT_TREE

    def test_is_rejected_as_a_label_then_the_top_level_is_listed(self):
        result = self.tt("foo", "extra")

        self.assertEqual(result.exit_code, 1)
        lines = result.stdout.splitlines()
        self.assertIn("'foo' is an import label", lines[0])
        self.assertEqual(
            first_words("\n".join(lines[1:])), ["foo", "zed", "build", "zz-local"]
        )


class TestLabelWithRunFlags(ListTestCase):
    """
    Test giving an option that only affects running a task with an import label.
    """

    FILES = IMPORT_TREE

    def test_is_rejected_then_the_top_level_is_listed(self):
        for flags in (
            ["--force"],
            ["--only"],
            ["--runner", "x"],
            ["--interpreter", "x"],
        ):
            with self.subTest(flags=flags):
                result = self.tt(*flags, "foo")

                self.assertEqual(result.exit_code, 1)
                lines = result.stdout.splitlines()
                self.assertIn(f"does not take {flags[0]}", lines[0])
                self.assertEqual(
                    first_words("\n".join(lines[1:])),
                    ["foo", "zed", "build", "zz-local"],
                )


class TestNestedPrivateImports(ListTestCase):
    """
    Test which imports are listed when private tasks sit several levels down.
    """

    FILES = {
        "tasktree.yaml": """
imports:
  - file: deep.yaml
    as: deep
  - file: secret.yaml
    as: secret
""",
        # Public tasks only in its own import
        "deep.yaml": """
imports:
  - file: public.yaml
    as: public
  - file: private.yaml
    as: private
""",
        # Private at every level
        "secret.yaml": """
imports:
  - file: private.yaml
    as: private
tasks:
  s:
    private: true
    cmd: echo s
""",
        "public.yaml": "tasks:\n  p:\n    cmd: echo p\n",
        "private.yaml": "tasks:\n  q:\n    private: true\n    cmd: echo q\n",
    }

    def test_only_imports_with_a_public_task_beneath_them_are_listed(self):
        self.assertEqual(first_words(self.tt("-l").stdout), ["deep"])

    def test_private_only_nested_import_is_left_out_of_its_parent(self):
        self.assertEqual(first_words(self.tt("-l", "deep").stdout), ["deep.public"])


class TestRecipeIsMergedOnce(ListTestCase):
    """
    Test that no command merges the recipe more than once.
    """

    FILES = IMPORT_TREE

    def test_once_whether_running_or_listing(self):
        for args in (["build"], ["foo"], ["nope"], ["-l"], ["-T", "tasktree.yaml"]):
            with (
                self.subTest(args=args),
                patch(
                    "tasktree.parser.merge_recipe_files", wraps=merge_recipe_files
                ) as merge,
            ):
                self.tt(*args)

                self.assertEqual(merge.call_count, 1)


class TestFileDescription(ListTestCase):
    """
    Test the top-level description of a recipe file.
    """

    FILES = {
        "tasktree.yaml": "description: Root\nimports:\n  - file: foo.yaml\n    as: foo\n",
        "foo.yaml": "description: Foo things\ntasks:\n  x:\n    cmd: echo x\n",
        "bad.yaml": "description: [a]\ntasks:\n  x:\n    cmd: echo x\n",
    }

    def test_description_is_shown_for_the_import(self):
        result = self.tt("--list")

        self.assertIn("Foo things", result.stdout)
        self.assertNotIn("foo-related tasks", result.stdout)
        self.assertNotIn("Root", result.stdout)

    def test_tasks_still_run_from_described_files(self):
        result = self.tt("foo.x")

        self.assertEqual(result.exit_code, 0, result.stdout)

    def test_description_must_be_a_string(self):
        result = self.tt("-T", "bad.yaml", "x")

        self.assertNotEqual(result.exit_code, 0)
        self.assertIn(
            "description must be a string",
            " ".join(f"{result.stdout}{result.exception}".split()),
        )


class TestNameSharedByTaskAndImport(ListTestCase):
    """
    Test a name that is both a task and an import label.
    """

    FILES = {
        "tasktree.yaml": """
imports:
  - file: foo.yaml
    as: foo
tasks:
  foo:
    inputs: [tasktree.yaml]
    outputs: [ran.txt]
    cmd: echo ran >> ran.txt
""",
        "foo.yaml": "tasks:\n  x:\n    cmd: echo x\n",
    }

    def runs_after(self, *args: str) -> int:
        result = self.tt(*args)

        self.assertEqual(result.exit_code, 0, result.stdout)
        return len(Path("ran.txt").read_text().splitlines())

    def test_the_task_runs_and_can_be_forced(self):
        self.assertEqual(self.runs_after("foo"), 1)
        self.assertEqual(self.runs_after("foo"), 1)
        self.assertEqual(self.runs_after("--force", "foo"), 2)


class TestDescriptionWithMarkup(ListTestCase):
    """
    Test that an import's description is not read as Rich markup.
    """

    FILES = {
        "tasktree.yaml": "imports:\n  - file: foo.yaml\n    as: foo\n",
        "foo.yaml": 'description: "[red]hot[/red]"\ntasks:\n  x:\n    cmd: echo x\n',
    }

    def test_brackets_are_printed_as_written(self):
        result = self.tt("-l")

        self.assertEqual(result.exit_code, 0, result.stdout)
        self.assertIn("[red]hot[/red]", result.stdout)

if __name__ == "__main__":
    unittest.main()
