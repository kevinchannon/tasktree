"""
Integration tests for schema validation of recipes at parse time.

Self-contained on purpose (only parse_recipe is imported) so the file can be
copied into the v1.3.2 reference worktree for the parity gate.
"""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tasktree.parser import parse_recipe


class SchemaValidationTestCase(unittest.TestCase):
    def parse(self, recipe_text: str, **kwargs):
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text(recipe_text)
            return parse_recipe(recipe_path, **kwargs)



class TestStructuralMistakesAreCaught(SchemaValidationTestCase):
    """
    Mistakes no hand-written check looks for. Each of these parsed happily
    before, and went wrong later or not at all: a misspelled field is simply
    ignored, so the task quietly does the wrong thing.
    """

    def test_misspelled_task_field_rejected(self):
        with self.assertRaises(ValueError) as cm:
            self.parse("tasks:\n  build:\n    cmd: make\n    outpts: [bin]\n")
        self.assertIn("outpts", str(cm.exception))

    def test_misspelled_runner_field_rejected(self):
        with self.assertRaises(ValueError) as cm:
            self.parse(
                "runners:\n  sh:\n    shell: {cmd: bash}\n"
                "tasks:\n  build:\n    cmd: make\n    runner: sh\n"
            )
        self.assertIn("shell", str(cm.exception))

    def test_non_string_description_rejected(self):
        with self.assertRaises(ValueError):
            self.parse("tasks:\n  build:\n    cmd: make\n    desc: 42\n")

    def test_dependency_arguments_of_the_wrong_shape_rejected(self):
        """Args must be a list or a mapping; a bare string is neither."""
        with self.assertRaises(ValueError) as cm:
            self.parse(
                "tasks:\n"
                "  build:\n"
                "    cmd: make\n"
                "    deps:\n"
                "      - other: 'msg=hi'\n"
                "  other:\n"
                "    cmd: echo\n"
            )
        self.assertIn("deps", str(cm.exception))

    def test_valid_recipe_still_parses(self):
        recipe = self.parse(
            "variables:\n"
            "  port: 8080\n"
            "runners:\n"
            "  sh:\n"
            "    interpreter: {cmd: bash}\n"
            "tasks:\n"
            "  build:\n"
            "    desc: builds\n"
            "    cmd: make\n"
            "    runner: sh\n"
        )
        self.assertIn("build", recipe.tasks)


class TestErrorMessagesLocateTheProblem(SchemaValidationTestCase):
    """
    A schema error must read like a recipe error, not a schema dump.
    """

    def test_message_names_the_task_and_the_field(self):
        with self.assertRaises(ValueError) as cm:
            self.parse("tasks:\n  build:\n    cmd: make\n    outpts: [bin]\n")
        message = str(cm.exception)
        self.assertIn("tasks.build", message)
        self.assertIn("outpts", message)

    def test_graph_checks_keep_their_own_wording(self):
        """
        Only structural checks retire. Graph and lifecycle questions the
        schema cannot answer stay in Python, with their own messages.
        """
        with self.assertRaises(ValueError) as cm:
            self.parse(
                "tasks:\n  build:\n    cmd: make\n    runner: nope\n",
                root_task="build",
            )
        self.assertIn("nope", str(cm.exception))
        self.assertNotIn("is not of type", str(cm.exception))

    def test_message_does_not_dump_the_schema(self):
        with self.assertRaises(ValueError) as cm:
            self.parse("tasks:\n  build:\n    cmd: make\n    inputs: [{a: 1}]\n")
        message = str(cm.exception)
        self.assertNotIn("additionalProperties", message)
        self.assertLess(len(message.splitlines()), 6)


class TestValidationRespectsExistingTolerance(SchemaValidationTestCase):
    """
    Validation runs on the pruned tree and after the merge's own lazy name
    reporting, so neither tolerance is lost to it.
    """

    def test_broken_unreachable_task_is_still_tolerated(self):
        recipe = self.parse(
            "tasks:\n"
            "  wanted:\n"
            "    cmd: echo hi\n"
            "  broken:\n"
            "    cmd: echo bye\n"
            "    outpts: [typo]\n",
            root_task="wanted",
            prune_unreachable=True,
        )
        self.assertIn("wanted", recipe.tasks)

    def test_unreferenced_bad_name_is_still_reported_lazily(self):
        recipe = self.parse(
            'variables:\n  "": hello\n  good: world\n'
            "tasks:\n  build:\n    cmd: echo {{ var.good }}\n",
            root_task="build",
        )
        self.assertIn("", recipe._name_errors)


class TestPruningAndValidationAgreeOnDeps(SchemaValidationTestCase):
    """
    The reachability walk ignores a dependency dict with more than one key,
    on the grounds that the schema reports it precisely once the pruned tree
    is validated. This is that claim, end to end: the walk's tolerance must
    not pre-empt the schema's complaint (PR #212 review asked for it).
    """

    def test_a_multi_key_dep_is_reported_by_the_schema(self):
        with self.assertRaises(ValueError) as cm:
            self.parse(
                "tasks:\n"
                "  a:\n    cmd: x\n    deps: [{p: [1], q: [1]}]\n"
                "  p:\n    cmd: y\n"
                "  q:\n    cmd: z\n",
                prune_unreachable=True,
                root_task="a",
            )

        message = str(cm.exception)
        self.assertIn("deps[0]", message)
        self.assertIn("too many properties", message)
        # Not the confusing error the walk's tolerance might have caused.
        self.assertNotIn("not found", message)


class TestMalformedShapesAreReportedNotCrashed(SchemaValidationTestCase):
    """
    The merge and the reachability walk run *before* schema validation, by
    design: a mistake in a part of the file nobody is invoking stays
    tolerated (decision 2). The cost is that they read unvalidated dicts,
    so every level they touch needs to refuse a wrong shape in Tasktree's
    words rather than fail on a dict operation in Python's.

    Two levels did leak -- a recipe whose root was not a mapping, and a
    malformed `imports` section -- and both were fixed. This covers every
    level at once so the next one does not go unnoticed. Raised in the PR
    #212 review, which asked for exactly this sweep.
    """

    SHAPES = {
        "tasks is a list": "tasks: [a, b]\n",
        "tasks is a scalar": "tasks: nope\n",
        "a task is a scalar": "tasks:\n  t: nope\n",
        "deps is a number": "tasks:\n  t:\n    cmd: x\n    deps: 42\n",
        "a dep entry is a number": "tasks:\n  t:\n    cmd: x\n    deps: [42]\n",
        "variables is a list": "variables: [a]\ntasks:\n  t:\n    cmd: x\n",
        "runners is a list": (
            "runners: [a]\ntasks:\n  t:\n    cmd: x\n    runner: a\n"
        ),
        "interpreters is a list": "interpreters: [a]\ntasks:\n  t:\n    cmd: x\n",
        "a runner is a number": (
            "runners:\n  r: 42\ntasks:\n  t:\n    cmd: x\n    runner: r\n"
        ),
        "the recipe root is a list": "- nope\n",
        "imports is a scalar": "imports: nope\ntasks:\n  t:\n    cmd: x\n",
        "an import entry is a scalar": (
            "imports:\n  - nope\ntasks:\n  t:\n    cmd: x\n"
        ),
    }

    def test_every_level_refuses_a_wrong_shape_cleanly(self):
        for label, recipe in self.SHAPES.items():
            with self.subTest(shape=label):
                try:
                    self.parse(recipe, prune_unreachable=True, root_task="t")
                except ValueError:
                    continue  # Tasktree's own words: what we want
                except Exception as e:
                    self.fail(
                        f"{label}: raised {type(e).__name__} rather than a "
                        f"ValueError the user can act on: {e}"
                    )
                else:
                    self.fail(f"{label}: was accepted")


class TestDottedLocalNamesAreRefused(SchemaValidationTestCase):
    """
    A dot is how an import namespace is spelled, so a locally defined name
    may not contain one. The merged-tree schema cannot enforce this -- its
    name patterns are widened precisely so namespaced names validate -- so
    the merge's own check is the only guard, and it has to cover every
    named section.

    Tasks, runners and variables were covered. Interpreters were recorded
    and never reported, so a dotted interpreter name was accepted (PR #212
    review asked which sections were covered).
    """

    def test_a_dotted_task_name_is_refused(self):
        with self.assertRaises(ValueError) as cm:
            self.parse("tasks:\n  a.b:\n    cmd: x\n")
        self.assertIn("must not contain dots", str(cm.exception))

    def test_a_dotted_runner_name_is_refused(self):
        with self.assertRaises(ValueError) as cm:
            self.parse(
                "runners:\n  a.b:\n    interpreter: bash\n"
                "tasks:\n  t:\n    cmd: x\n    runner: a.b\n",
                prune_unreachable=True,
                root_task="t",
            )
        self.assertIn("must not contain dots", str(cm.exception))

    def test_a_dotted_variable_name_is_refused(self):
        with self.assertRaises(ValueError) as cm:
            self.parse(
                "variables:\n  a.b: v\ntasks:\n  t:\n    cmd: echo {{ var.a.b }}\n",
                prune_unreachable=True,
                root_task="t",
            )
        self.assertIn("must not contain dots", str(cm.exception))

    def test_a_dotted_interpreter_name_is_refused(self):
        with self.assertRaises(ValueError) as cm:
            self.parse(
                "interpreters:\n  a.b: { cmd: bash }\n"
                "tasks:\n  t:\n    cmd: x\n    interpreter: { use: a.b }\n",
                prune_unreachable=True,
                root_task="t",
            )
        self.assertIn("must not contain dots", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
