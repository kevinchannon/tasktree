"""
A variable whose value is itself a template means what it would mean written
where the variable is used.
"""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from typer.testing import CliRunner

from tasktree.cli import app


class TemplatedVariableTestCase(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)

    def write(self, name: str, content: str) -> None:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def run_tt(self, *arguments: str, env: dict[str, str] | None = None) -> None:
        result = CliRunner().invoke(
            app, list(arguments), env={"NO_COLOR": "1", "TT_TEST_E": "EE", **(env or {})}
        )
        self.assertEqual(result.exit_code, 0, result.output)

    def read(self, name: str) -> str:
        return (self.root / name).read_text(encoding="utf-8").strip()


class TestPlaceholdersInVariableValues(TemplatedVariableTestCase):
    def assert_command_sees(
        self, value: str, expected: str, *arguments: str, task_extra: str = ""
    ) -> None:
        self.write(
            "tasktree.yaml",
            f"variables:\n  v: '{value}'\n"
            "tasks:\n  main:\n"
            f"{task_extra}"
            "    cmd: echo got={{ var.v }}> out.txt\n",
        )
        self.run_tt("main", *arguments)
        self.assertEqual(self.read("out.txt"), f"got={expected}")

    def test_environment_variable(self):
        self.assert_command_sees("build-{{ env.TT_TEST_E }}", "build-EE")

    def test_builtin(self):
        self.assert_command_sees(
            "{{ tt.project_root }}/dist", f"{self.root}/dist"
        )

    def test_builtin_that_belongs_to_one_task(self):
        self.assert_command_sees("{{ tt.task_name }}", "main")

    def test_argument(self):
        self.assert_command_sees(
            "for-{{ arg.who }}", "for-ada", "ada", task_extra="    args: [who]\n"
        )

    def test_own_input(self):
        self.write("src.txt", "x")
        self.assert_command_sees(
            "{{ self.inputs.s }}",
            "src.txt",
            task_extra="    inputs: [{ s: src.txt }]\n",
        )

    def test_value_read_from_a_file_is_not_a_template(self):
        self.write("value.txt", "{{ env.TT_TEST_E }}")
        self.write(
            "tasktree.yaml",
            "variables:\n  v: { read: value.txt }\n"
            "tasks:\n  main:\n    cmd: echo got={{ var.v }}> out.txt\n",
        )
        self.run_tt("main")
        self.assertEqual(self.read("out.txt"), "got={{ env.TT_TEST_E }}")

    def test_dependency_output(self):
        self.write(
            "tasktree.yaml",
            "variables:\n  v: '{{ dep.build.outputs.o }}'\n"
            "tasks:\n"
            "  build:\n    outputs: [{ o: built.txt }]\n"
            "    cmd: echo b> built.txt\n"
            "  main:\n    deps: [build]\n"
            "    cmd: echo got={{ var.v }}> out.txt\n",
        )
        self.run_tt("main")
        self.assertEqual(self.read("out.txt"), "got=built.txt")

    def test_imported_variable(self):
        self.write(
            "lib.tasks",
            "variables:\n  v: '{{ env.TT_TEST_E }}'\n"
            "tasks:\n  t:\n    cmd: echo got={{ var.v }}> out.txt\n",
        )
        self.write("tasktree.yaml", "imports:\n  - { file: lib.tasks, as: lib }\n")
        self.run_tt("lib.t")
        self.assertEqual(self.read("out.txt"), "got=EE")

    def test_working_directory(self):
        self.write("EE/keep", "")
        self.write(
            "tasktree.yaml",
            "variables:\n  v: '{{ tt.project_root }}/{{ env.TT_TEST_E }}'\n"
            "tasks:\n  main:\n    working_dir: '{{ var.v }}'\n"
            "    cmd: echo here> out.txt\n",
        )
        self.run_tt("main")
        self.assertEqual(self.read("EE/out.txt"), "here")


class TestTemplatedVariableInPatterns(TemplatedVariableTestCase):
    def setUp(self):
        super().setUp()
        self.write("main.in", "x")
        self.write(
            "tasktree.yaml",
            "variables:\n"
            "  source: '{{ tt.task_name }}.in'\n"
            "  made: 'made-{{ env.TT_TEST_E }}.txt'\n"
            "tasks:\n  main:\n"
            "    inputs: ['{{ var.source }}']\n"
            "    outputs: [{ o: '{{ var.made }}' }]\n"
            "    cmd: |\n"
            "      echo ran>> runs.txt\n"
            "      echo x> {{ self.outputs.o }}\n",
        )

    def runs(self) -> int:
        return len(self.read("runs.txt").splitlines())

    def test_patterns_match_so_an_unchanged_task_is_skipped(self):
        self.run_tt("main")
        self.run_tt("main")
        self.assertEqual(self.read("made-EE.txt"), "x")
        self.assertEqual(self.runs(), 1)

    def test_changing_what_a_value_refers_to_reruns(self):
        self.run_tt("main")
        self.run_tt("main", env={"TT_TEST_E": "FF"})
        self.assertEqual(self.read("made-FF.txt"), "x")
        self.assertEqual(self.runs(), 2)


class TestOtherBracesAreData(TemplatedVariableTestCase):
    def test_braces_that_are_not_placeholders_are_left_alone(self):
        self.write(
            "tasktree.yaml",
            "variables:\n  v: '{{.Names}}'\n"
            "tasks:\n  main:\n    cmd: echo got={{ var.v }}> out.txt\n",
        )
        self.run_tt("main")
        self.assertEqual(self.read("out.txt"), "got={{.Names}}")

    def test_raw_blocks_are_left_alone(self):
        self.write(
            "tasktree.yaml",
            "variables:\n  v: '{{ env.TT_TEST_E }}'\n"
            "tasks:\n  main:\n"
            "    cmd: echo got={% raw %}{{ var.v }}{% endraw %}> out.txt\n",
        )
        self.run_tt("main")
        self.assertEqual(self.read("out.txt"), "got={{ var.v }}")


class TestAbsolutePatterns(TemplatedVariableTestCase):
    def test_an_input_under_the_project_root_is_watched(self):
        self.write("in.txt", "x")
        self.write(
            "tasktree.yaml",
            "tasks:\n  main:\n"
            "    inputs: ['{{ tt.project_root }}/in.txt']\n"
            "    outputs: ['{{ tt.project_root }}/out.txt']\n"
            "    cmd: |\n"
            "      echo ran>> runs.txt\n"
            "      echo x> out.txt\n",
        )
        self.run_tt("main")
        self.run_tt("main")
        self.assertEqual(len(self.read("runs.txt").splitlines()), 1)

        os.utime(self.root / "in.txt", (2_000_000_000, 2_000_000_000))
        self.run_tt("main")
        self.assertEqual(len(self.read("runs.txt").splitlines()), 2)


class TestADescriptionNeverStopsARun(TemplatedVariableTestCase):
    def test_a_description_that_cannot_be_rendered(self):
        for desc in ("{{ env.TT_TEST_UNSET }}", "{{ tt.nope }}", "{{.Names}}"):
            with self.subTest(desc=desc):
                self.write(
                    "tasktree.yaml",
                    f"tasks:\n  main:\n    desc: '{desc}'\n"
                    "    cmd: echo ran> out.txt\n",
                )
                self.run_tt("main")


if __name__ == "__main__":
    unittest.main()
