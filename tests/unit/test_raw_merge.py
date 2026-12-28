"""Unit tests for the raw-dict import merge (schema pipeline slice 4)."""

import tempfile
import unittest
from pathlib import Path

import yaml

from tasktree.raw_merge import (
    merge_recipe_files,
    CircularImportError,
    collect_reachable_task_names,
    merge_recipe,
    merge_recipe_files,
    prune_unreferenced_interpreters,
    prune_unreferenced_runners,
    dep_task_names,
)


class RawMergeTestCase(unittest.TestCase):
    """Base: a temp directory to write recipe fixture files into."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def write(self, relative_path: str, content: str) -> Path:
        path = self.root / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path


class TestNoImports(RawMergeTestCase):
    def test_file_without_imports_round_trips(self):
        recipe = self.write(
            "tt.yaml",
            "tasks:\n"
            "  build:\n"
            "    cmd: make\n"
            "variables:\n"
            "  version: 1.2.3\n",
        )
        merged = merge_recipe(recipe)
        self.assertEqual(
            merged,
            {
                "tasks": {"build": {"cmd": "make"}},
                "variables": {"version": "1.2.3"},
            },
        )

    def test_empty_file_merges_to_empty_dict(self):
        recipe = self.write("tt.yaml", "")
        self.assertEqual(merge_recipe(recipe), {})

    def test_comment_only_file_merges_to_empty_dict(self):
        recipe = self.write("tt.yaml", "# nothing here\n")
        self.assertEqual(merge_recipe(recipe), {})


class TestImportErrors(RawMergeTestCase):
    def test_missing_import_file_raises(self):
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: nope.yaml\n"
            "    as: nope\n",
        )
        with self.assertRaises(FileNotFoundError) as cm:
            merge_recipe(recipe)
        self.assertIn("Import file not found", str(cm.exception))
        self.assertIn("nope.yaml", str(cm.exception))

    def test_malformed_imports_are_reported_in_tasktrees_words(self):
        """
        The merge runs before schema validation by design (decision 2), so
        the shapes it reads have to be checked here or Python's words reach
        the user: a string 'imports:' was iterated character by character,
        and a missing key raised a bare KeyError (PR #212 review).
        """
        cases = [
            ("imports: just-a-string\n", "list"),
            ("imports:\n  - nope\n", "mapping"),
            ("imports:\n  - as: ns\n", "file"),
            ("imports:\n  - file: other.yaml\n", "as"),
        ]
        for body, expected in cases:
            with self.subTest(expected=expected):
                recipe = self.write("tt.yaml", body + "tasks:\n  t:\n    cmd: x\n")

                with self.assertRaises(ValueError) as cm:
                    merge_recipe(recipe)

                message = str(cm.exception)
                self.assertIn("tt.yaml", message)
                self.assertIn(expected, message)

    def test_a_malformed_import_entry_is_located_by_index(self):
        """Which entry, when there is more than one, is the useful part."""
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: good.yaml\n    as: good\n"
            "  - as: no_file\n"
            "tasks:\n  t:\n    cmd: x\n",
        )
        self.write("good.yaml", "tasks:\n  u:\n    cmd: y\n")

        with self.assertRaises(ValueError) as cm:
            merge_recipe(recipe)

        self.assertIn("imports[1]", str(cm.exception))

    def test_a_recipe_that_is_not_a_mapping_is_reported(self):
        """
        A file whose root is a list or a scalar used to reach the merge's
        dict operations and fail with AttributeError or TypeError -- Python's
        words, not Tasktree's (PR #212 review).
        """
        for body, shape in [("- foo\n", "list"), ("just-a-string\n", "scalar")]:
            with self.subTest(shape=shape):
                recipe = self.write("tt.yaml", body)

                with self.assertRaises(ValueError) as cm:
                    merge_recipe(recipe)

                message = str(cm.exception)
                self.assertIn("tt.yaml", message)
                self.assertIn("mapping", message)

    def test_an_imported_file_that_is_not_a_mapping_names_that_file(self):
        """The import is where the author has to look, so it has to be named."""
        recipe = self.write(
            "tt.yaml",
            "imports:\n  - file: bad.yaml\n    as: bad\ntasks:\n  t:\n    cmd: x\n",
        )
        self.write("bad.yaml", "- not-a-mapping\n")

        with self.assertRaises(ValueError) as cm:
            merge_recipe(recipe)

        self.assertIn("bad.yaml", str(cm.exception))

    def test_an_empty_file_is_still_fine(self):
        """An empty recipe is a mapping with nothing in it, not a mistake."""
        recipe = self.write("tt.yaml", "")

        self.assertEqual(merge_recipe(recipe), {})

    def test_self_import_raises_circular(self):
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: tt.yaml\n"
            "    as: me\n",
        )
        with self.assertRaises(CircularImportError) as cm:
            merge_recipe(recipe)
        self.assertEqual(
            str(cm.exception), "Circular import detected: tt.yaml -> tt.yaml"
        )

    def test_a_cycle_spelled_with_dots_is_still_a_cycle(self):
        """
        The same two files, reached by paths that do not compare equal:
        './sub/b.yaml' from the root, '../tt.yaml' back from the import.
        Comparing the paths as written never matched, so the merge recursed
        until Python gave up (PR #212 review).
        """
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: ./sub/b.yaml\n"
            "    as: sub\n",
        )
        self.write(
            "sub/b.yaml",
            "imports:\n"
            "  - file: ../tt.yaml\n"
            "    as: root\n",
        )

        with self.assertRaises(CircularImportError) as cm:
            merge_recipe(recipe)

        self.assertIn("Circular import detected", str(cm.exception))
        self.assertIn("tt.yaml", str(cm.exception))

    def test_a_cycle_through_a_redundant_segment_is_still_a_cycle(self):
        """'./tt.yaml' and 'tt.yaml' name one file and must compare as one."""
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: ./tt.yaml\n"
            "    as: me\n",
        )

        with self.assertRaises(CircularImportError):
            merge_recipe(recipe)

    def test_mutual_import_raises_circular_with_chain(self):
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: other.yaml\n"
            "    as: other\n",
        )
        self.write(
            "other.yaml",
            "imports:\n"
            "  - file: tt.yaml\n"
            "    as: main\n",
        )
        with self.assertRaises(CircularImportError) as cm:
            merge_recipe(recipe)
        self.assertEqual(
            str(cm.exception),
            "Circular import detected: tt.yaml -> other.yaml -> tt.yaml",
        )

    def test_diamond_import_is_not_circular(self):
        # Two routes to the same file must not be mistaken for a cycle
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: left.yaml\n"
            "    as: left\n"
            "  - file: right.yaml\n"
            "    as: right\n",
        )
        self.write(
            "left.yaml",
            "imports:\n"
            "  - file: shared.yaml\n"
            "    as: shared\n",
        )
        self.write(
            "right.yaml",
            "imports:\n"
            "  - file: shared.yaml\n"
            "    as: shared\n",
        )
        self.write("shared.yaml", "tasks:\n  t:\n    cmd: echo\n")
        merge_recipe(recipe)  # Must not raise

    def test_imports_key_is_consumed(self):
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: other.yaml\n"
            "    as: other\n"
            "tasks:\n"
            "  t:\n"
            "    cmd: echo\n",
        )
        self.write("other.yaml", "tasks:\n  o:\n    cmd: echo\n")
        merged = merge_recipe(recipe)
        self.assertNotIn("imports", merged)


class TestTaskMerging(RawMergeTestCase):
    def test_imported_tasks_are_namespaced(self):
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: build.yaml\n"
            "    as: build\n"
            "tasks:\n"
            "  local:\n"
            "    cmd: echo local\n",
        )
        self.write(
            "build.yaml",
            "tasks:\n"
            "  compile:\n"
            "    cmd: make\n",
        )
        merged = merge_recipe(recipe)
        self.assertEqual(
            merged["tasks"],
            {
                "build.compile": {"cmd": "make"},
                "local": {"cmd": "echo local"},
            },
        )

    def test_nested_imports_get_full_namespace_chain(self):
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: a.yaml\n"
            "    as: a\n",
        )
        self.write(
            "a.yaml",
            "imports:\n"
            "  - file: b.yaml\n"
            "    as: b\n"
            "tasks:\n"
            "  mid:\n"
            "    cmd: echo mid\n",
        )
        self.write(
            "b.yaml",
            "tasks:\n"
            "  deep:\n"
            "    cmd: echo deep\n",
        )
        merged = merge_recipe(recipe)
        self.assertEqual(
            set(merged["tasks"]),
            {"a.mid", "a.b.deep"},
        )

    def test_root_without_tasks_gains_imported_tasks(self):
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: build.yaml\n"
            "    as: build\n",
        )
        self.write("build.yaml", "tasks:\n  compile:\n    cmd: make\n")
        merged = merge_recipe(recipe)
        self.assertEqual(merged["tasks"], {"build.compile": {"cmd": "make"}})

    def test_import_without_tasks_section_is_harmless(self):
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: vars.yaml\n"
            "    as: v\n"
            "tasks:\n"
            "  local:\n"
            "    cmd: echo\n",
        )
        self.write("vars.yaml", "variables:\n  x: 1\n")
        merged = merge_recipe(recipe)
        self.assertEqual(merged["tasks"], {"local": {"cmd": "echo"}})

    def test_multiple_imports_all_merge(self):
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: one.yaml\n"
            "    as: one\n"
            "  - file: two.yaml\n"
            "    as: two\n",
        )
        self.write("one.yaml", "tasks:\n  t:\n    cmd: echo 1\n")
        self.write("two.yaml", "tasks:\n  t:\n    cmd: echo 2\n")
        merged = merge_recipe(recipe)
        self.assertEqual(
            merged["tasks"],
            {"one.t": {"cmd": "echo 1"}, "two.t": {"cmd": "echo 2"}},
        )


class TestDepRewriting(RawMergeTestCase):
    def merged_task(self, imported_yaml: str, task_key: str) -> dict:
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: build.yaml\n"
            "    as: build\n",
        )
        self.write("build.yaml", imported_yaml)
        return merge_recipe(recipe)["tasks"][task_key]

    def test_simple_dep_gets_namespace_prefix(self):
        task = self.merged_task(
            "tasks:\n"
            "  compile:\n"
            "    cmd: make\n"
            "  link:\n"
            "    deps: [compile]\n"
            "    cmd: ld\n",
            "build.link",
        )
        self.assertEqual(task["deps"], ["build.compile"])

    def test_string_deps_value_is_normalised_and_prefixed(self):
        task = self.merged_task(
            "tasks:\n"
            "  compile:\n"
            "    cmd: make\n"
            "  link:\n"
            "    deps: compile\n"
            "    cmd: ld\n",
            "build.link",
        )
        self.assertEqual(task["deps"], ["build.compile"])

    def test_external_dotted_dep_is_kept_absolute(self):
        task = self.merged_task(
            "tasks:\n"
            "  link:\n"
            "    deps: [other.setup]\n"
            "    cmd: ld\n",
            "build.link",
        )
        self.assertEqual(task["deps"], ["other.setup"])

    def test_parameterized_dep_name_is_rewritten_args_preserved(self):
        task = self.merged_task(
            "tasks:\n"
            "  compile:\n"
            "    cmd: make {{ arg.mode }}\n"
            "    args:\n"
            "      - mode\n"
            "  link:\n"
            "    deps:\n"
            "      - compile:\n"
            "          mode: release\n"
            "    cmd: ld\n",
            "build.link",
        )
        self.assertEqual(task["deps"], [{"build.compile": {"mode": "release"}}])

    def test_dep_on_own_import_gets_full_chain(self):
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: a.yaml\n"
            "    as: a\n",
        )
        self.write(
            "a.yaml",
            "imports:\n"
            "  - file: b.yaml\n"
            "    as: b\n"
            "tasks:\n"
            "  mid:\n"
            "    deps: [b.deep]\n"
            "    cmd: echo\n",
        )
        self.write("b.yaml", "tasks:\n  deep:\n    cmd: echo\n")
        merged = merge_recipe(recipe)
        self.assertEqual(merged["tasks"]["a.mid"]["deps"], ["a.b.deep"])

    def test_root_file_deps_are_untouched(self):
        recipe = self.write(
            "tt.yaml",
            "tasks:\n"
            "  compile:\n"
            "    cmd: make\n"
            "  link:\n"
            "    deps: [compile]\n"
            "    cmd: ld\n",
        )
        merged = merge_recipe(recipe)
        self.assertEqual(merged["tasks"]["link"]["deps"], ["compile"])


class TestRunnerTransforms(RawMergeTestCase):
    def merged_task(
        self, imported_yaml: str, task_key: str, run_in: str = ""
    ) -> dict:
        run_in_line = f"    run_in: {run_in}\n" if run_in else ""
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: build.yaml\n"
            "    as: build\n" + run_in_line,
        )
        self.write("build.yaml", imported_yaml)
        return merge_recipe(recipe)["tasks"][task_key]

    def test_imported_task_runner_name_is_prefixed(self):
        task = self.merged_task(
            "tasks:\n"
            "  compile:\n"
            "    cmd: make\n"
            "    runner: docker\n",
            "build.compile",
        )
        self.assertEqual(task["runner"], "build.docker")

    def test_inline_runner_definition_is_untouched(self):
        task = self.merged_task(
            "tasks:\n"
            "  compile:\n"
            "    cmd: make\n"
            "    runner:\n"
            "      interpreter: bash\n",
            "build.compile",
        )
        self.assertEqual(task["runner"], {"interpreter": "bash"})

    def test_run_in_applies_to_runnerless_task(self):
        task = self.merged_task(
            "tasks:\n"
            "  compile:\n"
            "    cmd: make\n",
            "build.compile",
            run_in="docker",
        )
        self.assertEqual(task["runner"], "docker")

    def test_run_in_does_not_override_named_runner(self):
        task = self.merged_task(
            "tasks:\n"
            "  compile:\n"
            "    cmd: make\n"
            "    runner: shell\n",
            "build.compile",
            run_in="docker",
        )
        self.assertEqual(task["runner"], "build.shell")

    def test_run_in_does_not_apply_to_pinned_task(self):
        task = self.merged_task(
            "tasks:\n"
            "  compile:\n"
            "    cmd: make\n"
            "    pin_runner: true\n",
            "build.compile",
            run_in="docker",
        )
        self.assertNotIn("runner", task)

    def test_run_in_does_not_override_inline_runner(self):
        task = self.merged_task(
            "tasks:\n"
            "  compile:\n"
            "    cmd: make\n"
            "    runner:\n"
            "      interpreter: bash\n",
            "build.compile",
            run_in="docker",
        )
        self.assertEqual(task["runner"], {"interpreter": "bash"})

    def test_run_in_does_not_cascade_to_nested_imports(self):
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: a.yaml\n"
            "    as: a\n"
            "    run_in: docker\n",
        )
        self.write(
            "a.yaml",
            "imports:\n"
            "  - file: b.yaml\n"
            "    as: b\n"
            "tasks:\n"
            "  mid:\n"
            "    cmd: echo\n",
        )
        self.write("b.yaml", "tasks:\n  deep:\n    cmd: echo\n")
        merged = merge_recipe(recipe)
        self.assertEqual(merged["tasks"]["a.mid"]["runner"], "docker")
        self.assertNotIn("runner", merged["tasks"]["a.b.deep"])


class TestImportedRunners(RawMergeTestCase):
    PINNED_IMPORT = (
        "runners:\n"
        "  special:\n"
        "    interpreter: bash\n"
        "  unused:\n"
        "    interpreter: sh\n"
        "tasks:\n"
        "  compile:\n"
        "    cmd: make\n"
        "    runner: special\n"
        "    pin_runner: true\n"
        "  other:\n"
        "    cmd: echo\n"
        "    runner: unused\n"
    )

    def test_only_pinned_task_runners_are_imported(self):
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: build.yaml\n"
            "    as: build\n",
        )
        self.write("build.yaml", self.PINNED_IMPORT)
        merged = merge_recipe(recipe)
        self.assertEqual(
            merged["runners"], {"build.special": {"interpreter": "bash"}}
        )

    def test_imported_default_declaration_is_dropped(self):
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: build.yaml\n"
            "    as: build\n"
            "runners:\n"
            "  default: shell\n"
            "  shell:\n"
            "    interpreter: bash\n",
        )
        self.write(
            "build.yaml",
            "runners:\n"
            "  default: special\n"
            "  special:\n"
            "    interpreter: bash\n"
            "tasks:\n"
            "  compile:\n"
            "    cmd: make\n"
            "    runner: special\n"
            "    pin_runner: true\n",
        )
        merged = merge_recipe(recipe)
        self.assertEqual(
            merged["runners"],
            {
                "default": "shell",
                "shell": {"interpreter": "bash"},
                "build.special": {"interpreter": "bash"},
            },
        )

    def test_grandchild_pinned_runner_survives_to_root(self):
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: a.yaml\n"
            "    as: a\n",
        )
        self.write(
            "a.yaml",
            "imports:\n"
            "  - file: b.yaml\n"
            "    as: b\n",
        )
        self.write(
            "b.yaml",
            "runners:\n"
            "  deep_runner:\n"
            "    interpreter: bash\n"
            "tasks:\n"
            "  deep:\n"
            "    cmd: echo\n"
            "    runner: deep_runner\n"
            "    pin_runner: true\n",
        )
        merged = merge_recipe(recipe)
        self.assertEqual(
            merged["runners"], {"a.b.deep_runner": {"interpreter": "bash"}}
        )

    def test_import_without_runners_leaves_root_section_alone(self):
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: build.yaml\n"
            "    as: build\n"
            "runners:\n"
            "  shell:\n"
            "    interpreter: bash\n",
        )
        self.write("build.yaml", "tasks:\n  t:\n    cmd: echo\n")
        merged = merge_recipe(recipe)
        self.assertEqual(merged["runners"], {"shell": {"interpreter": "bash"}})

    def test_root_without_runners_gains_imported_pinned_runner(self):
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: build.yaml\n"
            "    as: build\n",
        )
        self.write("build.yaml", self.PINNED_IMPORT)
        merged = merge_recipe(recipe)
        self.assertIn("build.special", merged["runners"])
        self.assertNotIn("build.unused", merged["runners"])


class TestVariableMerging(RawMergeTestCase):
    def test_imported_variable_keys_are_namespaced(self):
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: build.yaml\n"
            "    as: build\n"
            "variables:\n"
            "  local_var: root\n",
        )
        self.write("build.yaml", "variables:\n  version: 1.2.3\n")
        merged = merge_recipe(recipe)
        self.assertEqual(
            merged["variables"],
            {"local_var": "root", "build.version": "1.2.3"},
        )

    def test_paths_that_variables_read_are_relative_to_their_own_file(self):
        self.write("libs/build.yaml", "imports: [{file: deep/more.yaml, as: more}]\n")
        recipe = self.write("tt.yaml", "imports: [{file: libs/build.yaml, as: build}]")
        absolute = str(recipe.parent.absolute() / "elsewhere.txt")
        for path, expected in (
            ("text.txt", str(recipe.parent.absolute() / "libs/deep/text.txt")),
            (absolute, absolute),
            ("~/text.txt", "~/text.txt"),
            ("", ""),
            (5, 5),
        ):
            with self.subTest(path=path):
                (recipe.parent / "libs/deep").mkdir(exist_ok=True)
                (recipe.parent / "libs/deep/more.yaml").write_text(
                    yaml.safe_dump({"variables": {"text": {"read": path}}})
                )
                self.assertEqual(
                    merge_recipe(recipe)["variables"],
                    {"build.more.text": {"read": expected}},
                )

    def test_a_path_that_the_main_recipe_reads_is_unchanged(self):
        recipe = self.write("tt.yaml", "variables: {text: {read: text.txt}}\n")
        self.assertEqual(
            merge_recipe(recipe)["variables"], {"text": {"read": "text.txt"}}
        )

    def test_var_refs_in_imported_cmd_are_namespaced(self):
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: build.yaml\n"
            "    as: build\n",
        )
        self.write(
            "build.yaml",
            "variables:\n"
            "  version: 1.2.3\n"
            "tasks:\n"
            "  compile:\n"
            "    cmd: make VERSION={{ var.version }}\n",
        )
        merged = merge_recipe(recipe)
        self.assertEqual(
            merged["tasks"]["build.compile"]["cmd"],
            "make VERSION={{ var.build.version }}",
        )

    def test_var_ref_inside_jinja_filter_is_namespaced(self):
        # A reference is rewritten wherever it sits in the expression, not
        # only when it is the whole block (PR #212 review, slice 9).
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: build.yaml\n"
            "    as: build\n",
        )
        self.write(
            "build.yaml",
            "variables:\n"
            "  greeting: hello\n"
            "tasks:\n"
            "  hi:\n"
            "    cmd: echo {{ var.greeting | upper }}\n",
        )
        merged = merge_recipe(recipe)
        self.assertEqual(
            merged["tasks"]["build.hi"]["cmd"], "echo {{ var.build.greeting | upper }}"
        )

    def test_var_refs_in_if_else_expression_are_namespaced(self):
        # Every var.* reference in the block, not just one: all three here
        # belong to the imported file's scope.
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: build.yaml\n"
            "    as: build\n",
        )
        self.write(
            "build.yaml",
            "variables:\n"
            "  debug_flag: '-g'\n"
            "  release_flag: '-O2'\n"
            "  is_debug: 'true'\n"
            "tasks:\n"
            "  compile:\n"
            "    cmd: \"gcc {{ var.debug_flag if var.is_debug == 'true' else var.release_flag }}\"\n",
        )
        merged = merge_recipe(recipe)
        self.assertEqual(
            merged["tasks"]["build.compile"]["cmd"],
            "gcc {{ var.build.debug_flag if var.build.is_debug == 'true' "
            "else var.build.release_flag }}",
        )

    def test_var_refs_in_imported_variable_values_are_namespaced(self):
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: build.yaml\n"
            "    as: build\n",
        )
        self.write(
            "build.yaml",
            "variables:\n"
            "  base: /opt\n"
            "  full: '{{ var.base }}/bin'\n"
            "  from_env:\n"
            "    env: BUILD_DIR\n"
            "    default: '{{ var.base }}/build'\n",
        )
        merged = merge_recipe(recipe)
        self.assertEqual(merged["variables"]["build.full"], "{{ var.build.base }}/bin")
        self.assertEqual(
            merged["variables"]["build.from_env"],
            {"env": "BUILD_DIR", "default": "{{ var.build.base }}/build"},
        )

    def test_var_refs_in_parameterized_dep_args_are_namespaced(self):
        # Broader than the old object path, which never rewrote dep args
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: build.yaml\n"
            "    as: build\n",
        )
        self.write(
            "build.yaml",
            "variables:\n"
            "  mode: release\n"
            "tasks:\n"
            "  compile:\n"
            "    cmd: make {{ arg.mode }}\n"
            "    args:\n"
            "      - mode\n"
            "  link:\n"
            "    deps:\n"
            "      - compile:\n"
            "          mode: '{{ var.mode }}'\n"
            "    cmd: ld\n",
        )
        merged = merge_recipe(recipe)
        self.assertEqual(
            merged["tasks"]["build.link"]["deps"],
            [{"build.compile": {"mode": "{{ var.build.mode }}"}}],
        )

    def test_var_refs_in_imported_pinned_runner_are_namespaced(self):
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: build.yaml\n"
            "    as: build\n",
        )
        self.write(
            "build.yaml",
            "variables:\n"
            "  cache: /tmp/cache\n"
            "runners:\n"
            "  special:\n"
            "    interpreter: bash\n"
            "    volumes:\n"
            "      - '{{ var.cache }}:/cache'\n"
            "tasks:\n"
            "  compile:\n"
            "    cmd: make\n"
            "    runner: special\n"
            "    pin_runner: true\n",
        )
        merged = merge_recipe(recipe)
        self.assertEqual(
            merged["runners"]["build.special"]["volumes"],
            ["{{ var.build.cache }}:/cache"],
        )

    def test_nested_import_vars_get_full_chain(self):
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: a.yaml\n"
            "    as: a\n",
        )
        self.write(
            "a.yaml",
            "imports:\n"
            "  - file: b.yaml\n"
            "    as: b\n",
        )
        self.write(
            "b.yaml",
            "variables:\n"
            "  deep: x\n"
            "tasks:\n"
            "  t:\n"
            "    cmd: echo {{ var.deep }}\n",
        )
        merged = merge_recipe(recipe)
        self.assertEqual(merged["variables"], {"a.b.deep": "x"})
        self.assertEqual(
            merged["tasks"]["a.b.t"]["cmd"], "echo {{ var.a.b.deep }}"
        )

    def test_root_var_refs_are_untouched(self):
        recipe = self.write(
            "tt.yaml",
            "variables:\n"
            "  version: 1.2.3\n"
            "tasks:\n"
            "  build:\n"
            "    cmd: make {{ var.version }}\n",
        )
        merged = merge_recipe(recipe)
        self.assertEqual(merged["tasks"]["build"]["cmd"], "make {{ var.version }}")


class TestInterpreterMerging(RawMergeTestCase):
    def test_imported_interpreters_are_namespaced_and_default_dropped(self):
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: build.yaml\n"
            "    as: build\n"
            "interpreters:\n"
            "  default: sh\n"
            "  sh: bash\n",
        )
        self.write(
            "build.yaml",
            "interpreters:\n"
            "  default: py\n"
            "  py:\n"
            "    cmd: python3\n"
            "    ext: .py\n",
        )
        merged = merge_recipe(recipe)
        self.assertEqual(
            merged["interpreters"],
            {
                "default": "sh",
                "sh": "bash",
                "build.py": {"cmd": "python3", "ext": ".py"},
            },
        )

    def test_imported_runner_use_ref_is_rewritten(self):
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: build.yaml\n"
            "    as: build\n",
        )
        self.write(
            "build.yaml",
            "interpreters:\n"
            "  py:\n"
            "    cmd: python3\n"
            "runners:\n"
            "  special:\n"
            "    interpreter:\n"
            "      use: py\n"
            "tasks:\n"
            "  compile:\n"
            "    cmd: make\n"
            "    runner: special\n"
            "    pin_runner: true\n",
        )
        merged = merge_recipe(recipe)
        self.assertEqual(
            merged["runners"]["build.special"]["interpreter"],
            {"use": "build.py"},
        )
        self.assertIn("build.py", merged["interpreters"])

    def test_imported_task_interpreter_name_is_not_prefixed(self):
        # Task-level interpreter names resolve against the root registry
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: build.yaml\n"
            "    as: build\n"
            "interpreters:\n"
            "  py:\n"
            "    cmd: python3\n",
        )
        self.write(
            "build.yaml",
            "tasks:\n"
            "  compile:\n"
            "    cmd: print('hi')\n"
            "    interpreter: py\n",
        )
        merged = merge_recipe(recipe)
        self.assertEqual(merged["tasks"]["build.compile"]["interpreter"], "py")

    def test_inline_task_runner_use_ref_is_not_rewritten(self):
        # Inline task runner defs are materialised against the root
        # registry, so their use: refs must stay unprefixed
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: build.yaml\n"
            "    as: build\n"
            "interpreters:\n"
            "  py:\n"
            "    cmd: python3\n",
        )
        self.write(
            "build.yaml",
            "tasks:\n"
            "  compile:\n"
            "    cmd: print('hi')\n"
            "    runner:\n"
            "      interpreter:\n"
            "        use: py\n",
        )
        merged = merge_recipe(recipe)
        self.assertEqual(
            merged["tasks"]["build.compile"]["runner"],
            {"interpreter": {"use": "py"}},
        )

    def test_string_interpreter_shorthand_passes_through(self):
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: build.yaml\n"
            "    as: build\n",
        )
        self.write(
            "build.yaml",
            "runners:\n"
            "  special:\n"
            "    interpreter: bash\n"
            "tasks:\n"
            "  compile:\n"
            "    cmd: make\n"
            "    runner: special\n"
            "    pin_runner: true\n",
        )
        merged = merge_recipe(recipe)
        self.assertEqual(
            merged["runners"]["build.special"], {"interpreter": "bash"}
        )


class TestReachability(unittest.TestCase):
    """Reachability over the merged raw tasks dict (no Task objects)."""

    def test_root_alone_is_reachable(self):
        tasks = {"a": {"cmd": "x"}, "b": {"cmd": "y"}}
        self.assertEqual(collect_reachable_task_names(tasks, "a"), {"a"})

    def test_transitive_deps_are_reachable(self):
        tasks = {
            "a": {"cmd": "x", "deps": ["b"]},
            "b": {"cmd": "y", "deps": ["c"]},
            "c": {"cmd": "z"},
            "d": {"cmd": "unreached"},
        }
        self.assertEqual(
            collect_reachable_task_names(tasks, "a"), {"a", "b", "c"}
        )

    def test_string_deps_shorthand(self):
        tasks = {"a": {"cmd": "x", "deps": "b"}, "b": {"cmd": "y"}}
        self.assertEqual(collect_reachable_task_names(tasks, "a"), {"a", "b"})

    def test_parameterized_dict_dep(self):
        tasks = {
            "a": {"cmd": "x", "deps": [{"b": {"flag": 1}}]},
            "b": {"cmd": "y"},
        }
        self.assertEqual(collect_reachable_task_names(tasks, "a"), {"a", "b"})

    def test_dependency_cycle_terminates(self):
        tasks = {
            "a": {"cmd": "x", "deps": ["b"]},
            "b": {"cmd": "y", "deps": ["a"]},
        }
        self.assertEqual(collect_reachable_task_names(tasks, "a"), {"a", "b"})

    def test_missing_dep_is_kept_for_later_error(self):
        # Tolerance parity with the object-based traversal: a nonexistent
        # dep name stays in the set; graph construction reports it.
        tasks = {"a": {"cmd": "x", "deps": ["ghost"]}}
        self.assertEqual(
            collect_reachable_task_names(tasks, "a"), {"a", "ghost"}
        )

    def test_malformed_task_and_deps_are_tolerated(self):
        # Shape problems are deferred: a non-dict task is a leaf, non-list
        # deps and multi-key dep dicts contribute nothing. Construction and
        # graph building keep their existing errors for surviving tasks.
        tasks = {
            "a": {"cmd": "x", "deps": ["broken", "odd", "multi"]},
            "broken": "not-a-dict",
            "odd": {"cmd": "y", "deps": 42},
            "multi": {"cmd": "z", "deps": [{"p": [], "q": []}]},
            "p": {"cmd": "unreached"},
        }
        self.assertEqual(
            collect_reachable_task_names(tasks, "a"),
            {"a", "broken", "odd", "multi"},
        )


class TestRunnerPruning(unittest.TestCase):
    def test_unreferenced_runner_is_pruned(self):
        data = {
            "tasks": {"a": {"cmd": "x", "runner": "used"}},
            "runners": {"used": {"interpreter": "bash"}, "unused": {"bogus": 1}},
        }
        prune_unreferenced_runners(data, keep=())
        self.assertEqual(set(data["runners"]), {"used"})

    def test_default_runner_and_declaration_survive(self):
        data = {
            "tasks": {"a": {"cmd": "x"}},
            "runners": {"default": "fallback", "fallback": {}, "unused": {}},
        }
        prune_unreferenced_runners(data, keep=())
        self.assertEqual(set(data["runners"]), {"default", "fallback"})

    def test_keep_hint_protects_cli_override_runner(self):
        data = {
            "tasks": {"a": {"cmd": "x"}},
            "runners": {"cli-choice": {}, "unused": {}},
        }
        prune_unreferenced_runners(data, keep=("cli-choice",))
        self.assertEqual(set(data["runners"]), {"cli-choice"})

    def test_malformed_section_a_task_names_into_is_left_alone(self):
        data = {"tasks": {"a": {"runner": "r"}}, "runners": "bogus"}
        prune_unreferenced_runners(data, keep=())
        self.assertEqual(data["runners"], "bogus")

    def test_malformed_section_nothing_names_into_is_dropped(self):
        data = {"tasks": {"a": "not-a-dict"}, "runners": "bogus"}
        prune_unreferenced_runners(data, keep=())
        self.assertNotIn("runners", data)


class TestInterpreterPruning(unittest.TestCase):
    def test_unreferenced_interpreter_is_pruned(self):
        data = {
            "tasks": {"a": {"cmd": "x", "interpreter": "used"}},
            "interpreters": {"used": {"cmd": "bash"}, "unused": {"cmd": 42}},
        }
        prune_unreferenced_interpreters(data, keep=())
        self.assertEqual(set(data["interpreters"]), {"used"})

    def test_default_declaration_and_target_survive(self):
        data = {
            "tasks": {"a": {"cmd": "x"}},
            "interpreters": {"default": "py", "py": {"cmd": "python3"}, "unused": {}},
        }
        prune_unreferenced_interpreters(data, keep=())
        self.assertEqual(set(data["interpreters"]), {"default", "py"})

    def test_use_refs_from_runners_and_inline_defs_survive(self):
        data = {
            "tasks": {
                "a": {
                    "cmd": "x",
                    "runner": {"interpreter": {"use": "from-inline-runner"}},
                },
                "b": {"cmd": "y", "interpreter": {"use": "from-task"}},
            },
            "runners": {"r": {"interpreter": {"use": "from-runner"}}},
            "interpreters": {
                "from-inline-runner": {"cmd": "a"},
                "from-task": {"cmd": "b"},
                "from-runner": {"cmd": "c"},
                "unused": {"cmd": "d"},
            },
        }
        prune_unreferenced_interpreters(data, keep=())
        self.assertEqual(
            set(data["interpreters"]),
            {"from-inline-runner", "from-task", "from-runner"},
        )

    def test_keep_hint_protects_cli_override_interpreter(self):
        data = {
            "tasks": {"a": {"cmd": "x"}},
            "interpreters": {"cli-choice": {"cmd": "z"}, "unused": {"cmd": "w"}},
        }
        prune_unreferenced_interpreters(data, keep=("cli-choice",))
        self.assertEqual(set(data["interpreters"]), {"cli-choice"})


class TestTopLevelKeyValidation(RawMergeTestCase):
    def test_unknown_top_level_key_raises(self):
        recipe = self.write(
            "tt.yaml",
            "bogus_section: 42\n"
            "tasks:\n"
            "  build:\n"
            "    cmd: make\n",
        )
        with self.assertRaises(ValueError) as cm:
            merge_recipe(recipe)
        message = str(cm.exception)
        self.assertIn("Unknown top-level keys: bogus_section", message)
        self.assertIn(str(recipe), message)

    def test_root_level_task_definitions_get_tasks_hint(self):
        recipe = self.write(
            "tt.yaml",
            "build:\n"
            "  cmd: make\n",
        )
        with self.assertRaises(ValueError) as cm:
            merge_recipe(recipe)
        message = str(cm.exception)
        self.assertIn("Task definitions must be under a top-level 'tasks:' key", message)
        self.assertIn("build", message)
        self.assertIn(str(recipe), message)

    def test_unknown_key_in_imported_file_names_that_file(self):
        child = self.write(
            "child.yaml",
            "wrong: {a: 1}\n"
            "tasks:\n"
            "  t:\n"
            "    cmd: true\n",
        )
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: child.yaml\n"
            "    as: sub\n",
        )
        with self.assertRaises(ValueError) as cm:
            merge_recipe(recipe)
        self.assertIn(str(child), str(cm.exception))

    def test_file_with_only_imports_is_valid(self):
        self.write("child.yaml", "tasks:\n  t:\n    cmd: true\n")
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: child.yaml\n"
            "    as: sub\n",
        )
        merged = merge_recipe(recipe)
        self.assertIn("sub.t", merged["tasks"])


class TestLocalTaskNameValidation(RawMergeTestCase):
    """Task names raise during the merge (runners/variables defer instead)."""

    def test_root_task_name_with_dots_raises(self):
        recipe = self.write(
            "tt.yaml",
            "tasks:\n"
            "  build.release:\n"
            "    cmd: make\n",
        )
        with self.assertRaises(ValueError) as cm:
            merge_recipe(recipe)
        self.assertEqual(
            str(cm.exception),
            "Task name 'build.release' must not contain dots "
            "(reserved for import namespacing)",
        )

    def test_imported_task_name_with_dots_raises(self):
        self.write(
            "child.yaml",
            "tasks:\n"
            "  a.b:\n"
            "    cmd: true\n",
        )
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: child.yaml\n"
            "    as: sub\n",
        )
        with self.assertRaises(ValueError) as cm:
            merge_recipe(recipe)
        self.assertIn("Task name 'a.b' must not contain dots", str(cm.exception))

    def test_empty_task_name_raises(self):
        recipe = self.write(
            "tt.yaml",
            "tasks:\n"
            "  '':\n"
            "    cmd: true\n",
        )
        with self.assertRaises(ValueError) as cm:
            merge_recipe(recipe)
        self.assertEqual(str(cm.exception), "Task name must not be empty")


class TestTasksSectionType(RawMergeTestCase):
    def setUp(self):
        super().setUp()
        self.importer = self.write(
            "tasktree.yaml",
            "imports: [{file: lib.yaml, as: lib}]\ntasks: {main: {cmd: echo}}\n",
        )

    def test_a_section_that_is_not_a_mapping_is_rejected_with_its_file(self):
        for tasks, type_name in (
            ("[main]", "list"),
            ("[]", "list"),
            ("main", "str"),
            ("''", "str"),
            ("5", "int"),
            ("0", "int"),
            ("false", "bool"),
        ):
            library = self.write("lib.yaml", f"tasks: {tasks}\n")
            for recipe in (library, self.importer):
                with self.subTest(tasks=tasks, recipe=recipe.name):
                    with self.assertRaisesRegex(
                        ValueError,
                        f"lib.yaml: tasks must be a mapping, not {type_name}$",
                    ):
                        merge_recipe(recipe)

    def test_an_empty_section_has_no_tasks(self):
        for tasks in ("", "{}"):
            with self.subTest(tasks=tasks):
                self.write("lib.yaml", f"tasks: {tasks}\n")
                self.assertEqual(list(merge_recipe(self.importer)["tasks"]), ["main"])


class TestTaskProvenance(RawMergeTestCase):
    def test_root_tasks_map_to_root_file(self):
        recipe = self.write(
            "tt.yaml",
            "tasks:\n"
            "  build:\n"
            "    cmd: make\n",
        )
        merged = merge_recipe_files(recipe)
        self.assertEqual(merged.task_sources, {"build": str(recipe)})

    def test_imported_tasks_map_to_their_file(self):
        child = self.write(
            "sub/child.yaml",
            "tasks:\n"
            "  compile:\n"
            "    cmd: cc\n",
        )
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: sub/child.yaml\n"
            "    as: sub\n"
            "tasks:\n"
            "  build:\n"
            "    cmd: make\n",
        )
        merged = merge_recipe_files(recipe)
        self.assertEqual(
            merged.task_sources,
            {"build": str(recipe), "sub.compile": str(child)},
        )

    def test_nested_import_tasks_map_to_leaf_file(self):
        leaf = self.write(
            "a/b/leaf.yaml",
            "tasks:\n"
            "  deep:\n"
            "    cmd: true\n",
        )
        self.write(
            "a/mid.yaml",
            "imports:\n"
            "  - file: b/leaf.yaml\n"
            "    as: inner\n",
        )
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: a/mid.yaml\n"
            "    as: outer\n",
        )
        merged = merge_recipe_files(recipe)
        self.assertEqual(merged.task_sources, {"outer.inner.deep": str(leaf)})


class TestNameErrorCollection(RawMergeTestCase):
    def test_clean_recipe_has_no_name_errors(self):
        recipe = self.write(
            "tt.yaml",
            "runners:\n"
            "  shell:\n"
            "    interpreter: bash\n"
            "variables:\n"
            "  ok: yes\n"
            "tasks:\n"
            "  t:\n"
            "    cmd: echo\n",
        )
        self.assertEqual(merge_recipe_files(recipe).name_errors, {})

    def test_root_interpreter_with_dots_gets_deferred_error(self):
        """
        Interpreters are namespaced on import like runners, so a local name
        containing a dot collides with that spelling. The merged-tree
        schema cannot catch it -- its name patterns are widened precisely
        because dots are how a namespace is written -- so this check is the
        only guard (PR #212 review asked which sections were covered;
        interpreters were recorded but never reported).
        """
        recipe = self.write(
            "tt.yaml",
            "interpreters:\n  bad.name: { cmd: bash }\n"
            "tasks:\n  t:\n    cmd: x\n",
        )

        errors = merge_recipe_files(recipe).name_errors

        self.assertIn("bad.name", errors)
        self.assertIn(
            "Interpreter name 'bad.name' must not contain dots",
            errors["bad.name"],
        )

    def test_root_runner_with_dots_gets_deferred_error(self):
        recipe = self.write(
            "tt.yaml",
            "runners:\n"
            "  bad.name:\n"
            "    interpreter: bash\n",
        )
        errors = merge_recipe_files(recipe).name_errors
        self.assertEqual(
            errors,
            {
                "bad.name": "Runner name 'bad.name' must not contain dots "
                "(reserved for import namespacing)"
            },
        )

    def test_imported_runner_error_is_keyed_by_merged_name(self):
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: build.yaml\n"
            "    as: build\n",
        )
        self.write(
            "build.yaml",
            "runners:\n"
            "  bad.name:\n"
            "    interpreter: bash\n",
        )
        errors = merge_recipe_files(recipe).name_errors
        self.assertIn("build.bad.name", errors)
        self.assertIn("'bad.name'", errors["build.bad.name"])

    def test_imported_variable_error_is_keyed_by_merged_name(self):
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: build.yaml\n"
            "    as: build\n",
        )
        self.write("build.yaml", "variables:\n  bad.var: x\n")
        errors = merge_recipe_files(recipe).name_errors
        self.assertIn("build.bad.var", errors)
        self.assertIn("'bad.var'", errors["build.bad.var"])

    def test_unimported_runner_still_gets_name_error(self):
        # Selective import drops non-pinned runners from the tree, but a
        # non-pinned task can still name one - the deferred error must
        # exist for the reachability check to find
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: build.yaml\n"
            "    as: build\n",
        )
        self.write(
            "build.yaml",
            "runners:\n"
            "  bad.name:\n"
            "    interpreter: bash\n"
            "tasks:\n"
            "  t:\n"
            "    cmd: echo\n"
            "    runner: bad.name\n",
        )
        merged = merge_recipe_files(recipe)
        self.assertNotIn("build.bad.name", merged.data.get("runners", {}))
        self.assertIn("build.bad.name", merged.name_errors)

    def test_default_keys_are_not_name_validated(self):
        recipe = self.write(
            "tt.yaml",
            "runners:\n"
            "  default: shell\n"
            "  shell:\n"
            "    interpreter: bash\n"
            "interpreters:\n"
            "  default: sh\n"
            "  sh: bash\n",
        )
        self.assertEqual(merge_recipe_files(recipe).name_errors, {})


class TestParseRecipeMirrorsMergedTree(RawMergeTestCase):
    """
    parse_recipe now builds on the merge, so this is no longer a parity
    check between two paths (its original slice-4 cutover role). It stays
    as a consistency check: the Recipe's Task objects and registries must
    faithfully reflect the merged dict - construction must not drop,
    rename or transform anything the merge already settled.
    """

    def build_fixture(self) -> Path:
        recipe = self.write(
            "tt.yaml",
            "imports:\n"
            "  - file: build.yaml\n"
            "    as: build\n"
            "    run_in: docker\n"
            "runners:\n"
            "  default: docker\n"
            "  docker:\n"
            "    interpreter: bash\n"
            "variables:\n"
            "  root_var: hello\n"
            "tasks:\n"
            "  all:\n"
            "    deps: [build.link]\n"
            "    cmd: echo {{ var.root_var }}\n",
        )
        self.write(
            "build.yaml",
            "imports:\n"
            "  - file: common.yaml\n"
            "    as: common\n"
            "runners:\n"
            "  special:\n"
            "    interpreter: bash\n"
            "variables:\n"
            "  mode: release\n"
            "tasks:\n"
            "  compile:\n"
            "    deps: [common.setup]\n"
            "    cmd: make {{ var.mode }}\n"
            "    runner: special\n"
            "    pin_runner: true\n"
            "  link:\n"
            "    deps: [compile]\n"
            "    cmd: ld\n",
        )
        self.write(
            "common.yaml",
            "variables:\n"
            "  prefix: /opt\n"
            "tasks:\n"
            "  setup:\n"
            "    cmd: mkdir -p {{ var.prefix }}\n",
        )
        return recipe

    def test_task_names_match_parse_recipe(self):
        from tasktree.parser import parse_recipe

        recipe_path = self.build_fixture()
        merged = merge_recipe(recipe_path)
        recipe = parse_recipe(recipe_path)
        self.assertEqual(set(merged["tasks"]), set(recipe.tasks))

    def test_runner_names_match_parse_recipe(self):
        from tasktree.parser import parse_recipe

        recipe_path = self.build_fixture()
        merged = merge_recipe(recipe_path)
        recipe = parse_recipe(recipe_path)
        merged_runner_names = set(merged["runners"]) - {"default"}
        self.assertEqual(merged_runner_names, set(recipe.runners))
        self.assertEqual(merged["runners"]["default"], recipe.default_runner)

    def test_variable_names_match_parse_recipe(self):
        from tasktree.parser import parse_recipe

        recipe_path = self.build_fixture()
        merged = merge_recipe(recipe_path)
        recipe = parse_recipe(recipe_path)
        self.assertEqual(set(merged["variables"]), set(recipe.raw_variables))

    def test_task_fields_match_parse_recipe(self):
        from tasktree.parser import parse_recipe

        recipe_path = self.build_fixture()
        merged = merge_recipe(recipe_path)
        recipe = parse_recipe(recipe_path)
        for name, task in recipe.tasks.items():
            merged_task = merged["tasks"][name]
            self.assertEqual(merged_task.get("deps", []), task.deps, name)
            self.assertEqual(merged_task.get("runner", ""), task.runner, name)
            self.assertEqual(
                merged_task.get("pin_runner", False), task.pin_runner, name
            )


class TestDepTaskNames(unittest.TestCase):
    """
    One rule for what a deps list mentions, so the reachability walk and the
    import rewrite cannot disagree (raised in the PR #212 review).
    """

    def test_a_bare_string_is_normalised(self):
        self.assertEqual(dep_task_names("build"), ["build"])

    def test_strings_and_parameterised_deps_both_count(self):
        self.assertEqual(
            dep_task_names(["lint", {"build": ["debug"]}]), ["lint", "build"]
        )

    def test_a_multi_key_dep_contributes_nothing(self):
        """
        More than one key is invalid, and the schema reports it precisely on
        the pruned tree ("has too many properties"), so following the keys
        would add nothing and dropping them loses nothing.
        """
        self.assertEqual(dep_task_names([{"build": ["debug"], "lint": []}]), [])

    def test_shapes_that_are_not_names_contribute_none(self):
        self.assertEqual(dep_task_names(42), [])
        self.assertEqual(dep_task_names([7, None, {3: []}]), [])


class TestMergeNamespaces(unittest.TestCase):
    """
    Test that the merge records the import tree.
    """

    def test_every_import_level_is_recorded_under_its_full_label(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "tasktree.yaml").write_text(
                "imports:\n  - file: foo.yaml\n    as: foo\n"
            )
            # Imports only, so no task name carries the 'foo' label
            (root / "foo.yaml").write_text(
                "imports:\n  - file: bar.yaml\n    as: bar\n"
            )
            (root / "bar.yaml").write_text("tasks:\n  x:\n    cmd: echo x\n")

            merged = merge_recipe_files(root / "tasktree.yaml")

            self.assertEqual(sorted(merged.namespaces), ["foo", "foo.bar"])


if __name__ == "__main__":
    unittest.main()
