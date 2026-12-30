"""E2E tests for nested task invocations."""

import json
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from . import run_tasktree_cli
from helpers.docker import is_docker_available

DOCKERFILE_FOR_NESTED_CALLS = """
FROM python:3.11-slim
WORKDIR /workspace
RUN pip install pyyaml jinja2 typer click rich colorama pathspec platformdirs jsonschema
ENV PYTHONPATH=/app/src
"""


class TestNestedInvocationsE2E(unittest.TestCase):
    """End-to-end tests for nested tt invocations via real subprocess execution."""

    def test_real_subprocess_nested_invocation(self):
        """
        Test nested invocation using real subprocess calls.
        Verifies state file contains both parent and child entries.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Create recipe with parent→child nesting
            (project_root / "tasktree.yaml").write_text("""
tasks:
  child:
    outputs: [child_output.txt]
    cmd: echo "child executed" > child_output.txt

  parent:
    outputs: [parent_output.txt]
    cmd: |
      python3 -m tasktree.cli child
      echo "parent executed" > parent_output.txt
""")

            # Execute parent task via subprocess
            result = run_tasktree_cli(["parent"], cwd=project_root)

            # Assert success
            self.assertEqual(
                result.returncode,
                0,
                f"CLI failed:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}",
            )

            # Verify both output files were created
            child_output = project_root / "child_output.txt"
            parent_output = project_root / "parent_output.txt"

            self.assertTrue(child_output.exists(), "Child output file not created")
            self.assertTrue(parent_output.exists(), "Parent output file not created")

            self.assertEqual(child_output.read_text().strip(), "child executed")
            self.assertEqual(parent_output.read_text().strip(), "parent executed")

            # Verify state file exists and has correct structure
            state_file = project_root / ".tasktree/state/tasktree.yaml.state"
            self.assertTrue(state_file.exists(), "State file not created")

            with open(state_file, "r") as f:
                state_data = json.load(f)

            # Should have 2 entries (parent and child)
            self.assertEqual(
                len(state_data),
                2,
                f"Expected 2 state entries, got {len(state_data)}",
            )

            # Verify each entry has required fields
            for cache_key, task_state in state_data.items():
                self.assertIn("last_run", task_state)
                self.assertIn("input_state", task_state)
                self.assertIsInstance(task_state["last_run"], (int, float))
                self.assertIsInstance(task_state["input_state"], dict)

    def test_nested_invocation_incrementality_e2e(self):
        """
        Test that incrementality works across nested calls in real execution.
        Second run should skip child if outputs are fresh.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            (project_root / "tasktree.yaml").write_text("""
tasks:
  child:
    outputs: [child.out]
    cmd: echo "child" > child.out

  parent:
    outputs: [parent.out]
    cmd: |
      python3 -m tasktree.cli child
      echo "parent" > parent.out
""")

            # First run - both execute
            result1 = run_tasktree_cli(["parent"], cwd=project_root)
            self.assertEqual(result1.returncode, 0)

            child_out = project_root / "child.out"
            parent_out = project_root / "parent.out"

            self.assertTrue(child_out.exists())
            self.assertTrue(parent_out.exists())

            # Record child mtime
            child_mtime_1 = child_out.stat().st_mtime

            # Second run - child should skip (fresh outputs)
            result2 = run_tasktree_cli(["parent"], cwd=project_root)
            self.assertEqual(result2.returncode, 0)

            # Child output should have been regenerated (child has no inputs, always runs)
            child_mtime_2 = child_out.stat().st_mtime
            self.assertGreater(
                child_mtime_2,
                child_mtime_1,
                "Child should run on second invocation (no inputs)",
            )

            # Verify child ran
            self.assertIn("child", result2.stdout.lower())

    def test_complex_topology_real_execution(self):
        """
        Test complex dependency topology with nested calls.
        Diamond pattern: parent calls B and C, both call D.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            (project_root / "tasktree.yaml").write_text("""
tasks:
  d:
    outputs: [d.txt]
    cmd: echo "d" > d.txt

  b:
    outputs: [b.txt]
    cmd: |
      python3 -m tasktree.cli d
      echo "b" > b.txt

  c:
    outputs: [c.txt]
    cmd: |
      python3 -m tasktree.cli d
      echo "c" > c.txt

  parent:
    outputs: [parent.txt]
    cmd: |
      python3 -m tasktree.cli b
      python3 -m tasktree.cli c
      echo "parent" > parent.txt
""")

            # Execute parent
            result = run_tasktree_cli(["parent"], cwd=project_root)

            self.assertEqual(
                result.returncode,
                0,
                f"CLI failed:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}",
            )

            # Verify all outputs created
            self.assertTrue((project_root / "d.txt").exists())
            self.assertTrue((project_root / "b.txt").exists())
            self.assertTrue((project_root / "c.txt").exists())
            self.assertTrue((project_root / "parent.txt").exists())

            # Verify state file correctness
            state_file = project_root / ".tasktree/state/tasktree.yaml.state"
            with open(state_file, "r") as f:
                state_data = json.load(f)

            # Should have 4 entries (d, b, c, parent)
            self.assertEqual(len(state_data), 4)

            # Verify execution order via timestamps
            d_time = (project_root / "d.txt").stat().st_mtime
            b_time = (project_root / "b.txt").stat().st_mtime
            c_time = (project_root / "c.txt").stat().st_mtime
            parent_time = (project_root / "parent.txt").stat().st_mtime

            # With "no inputs = always run", d runs multiple times:
            # - Once when b invokes it
            # - Again when c invokes it
            # So d.txt may have timestamp after b.txt or c.txt
            # Just verify all files exist (timing assertions no longer valid)

            # Verify parent runs last
            self.assertLessEqual(b_time, parent_time)
            self.assertLessEqual(c_time, parent_time)


@unittest.skipUnless(is_docker_available(), "Docker not available")
class TestDockerNestedInvocationsE2E(unittest.TestCase):
    """E2E tests for Phase 2: Docker support in nested invocations."""

    def test_real_docker_nested_invocation(self):
        """
        Test real Docker container with nested tt call.
        Verify state file updates work across container boundary.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Find project source directory for mounting
            test_file_dir = Path(__file__).parent.parent.parent
            src_dir = test_file_dir / "src"
            schema_dir = test_file_dir / "schema"

            # Create Dockerfile
            (project_root / "Dockerfile").write_text(DOCKERFILE_FOR_NESTED_CALLS)

            # Create recipe
            (project_root / "tasktree.yaml").write_text(f"""
runners:
  build:
    type: containerised
    engine: docker
    dockerfile: Dockerfile
    context: .
    interpreter:
      cmd: bash
    volumes:
      - ".:/workspace"
      - "{src_dir}:/app/src:ro"
      - "{schema_dir}:/app/schema:ro"

tasks:
  child:
    runner: build
    outputs: [child.txt]
    cmd: echo "docker child" > child.txt

  parent:
    runner: build
    outputs: [parent.txt]
    cmd: |
      python3 -m tasktree.cli child
      echo "docker parent" > parent.txt
""")

            # Execute parent task
            result = run_tasktree_cli(["parent"], cwd=project_root)

            self.assertEqual(
                result.returncode,
                0,
                f"CLI failed:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}",
            )

            # Verify outputs created
            child_txt = project_root / "child.txt"
            parent_txt = project_root / "parent.txt"
            self.assertTrue(child_txt.exists())
            self.assertTrue(parent_txt.exists())

            # Verify state has both entries
            state_file = project_root / ".tasktree/state/tasktree.yaml.state"
            with open(state_file, "r") as f:
                state_data = json.load(f)
            self.assertEqual(len(state_data), 2)

    def test_force_reaches_nested_calls_in_a_container(self):
        """
        Test that a nested call in a container skips a fresh task, unless the
        calling task is forced.
        """
        repo = Path(__file__).parent.parent.parent
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            (project_root / "source.txt").touch()
            (project_root / "Dockerfile").write_text(DOCKERFILE_FOR_NESTED_CALLS)
            (project_root / "tasktree.yaml").write_text(f"""
runners:
  build:
    type: containerised
    engine: docker
    dockerfile: Dockerfile
    interpreter: bash
    volumes:
      - ".:/workspace"
      - "{repo / "src"}:/app/src:ro"
      - "{repo / "schema"}:/app/schema:ro"

tasks:
  child:
    runner: build
    inputs: [source.txt]
    outputs: [child.txt]
    cmd: |
      echo child >> ran.log
      touch child.txt

  parent:
    runner: build
    cmd: python3 -m tasktree.cli child
""")

            def times_child_has_run_after(*args: str) -> int:
                result = run_tasktree_cli(list(args), cwd=project_root)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                return len((project_root / "ran.log").read_text().splitlines())

            self.assertEqual(times_child_has_run_after("parent"), 1)
            self.assertEqual(times_child_has_run_after("parent"), 1)
            self.assertEqual(times_child_has_run_after("--force", "parent"), 2)
            self.assertEqual(times_child_has_run_after("--only", "parent"), 3)

    def test_other_recipe_run_in_a_container_keeps_its_state_on_the_host(self):
        """
        Test that a nested call that runs another recipe in a container finds
        its task up to date the next time.
        """
        repo = Path(__file__).parent.parent.parent
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            (project_root / "source.txt").touch()
            (project_root / "Dockerfile").write_text(DOCKERFILE_FOR_NESTED_CALLS)
            (project_root / "tasktree.yaml").write_text(f"""
runners:
  build:
    type: containerised
    engine: docker
    dockerfile: Dockerfile
    interpreter: bash
    volumes:
      - ".:/workspace"
      - "{repo / "src"}:/app/src:ro"
      - "{repo / "schema"}:/app/schema:ro"

tasks:
  parent:
    runner: build
    cmd: python3 -m tasktree.cli --tasks sub/other.yaml child
""")
            (project_root / "sub").mkdir()
            (project_root / "sub" / "other.yaml").write_text("""
tasks:
  child:
    inputs: [source.txt]
    cmd: echo child >> ran.log
""")

            for _ in range(2):
                result = run_tasktree_cli(["parent"], cwd=project_root)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

            self.assertEqual((project_root / "ran.log").read_text(), "child\n")
            state_dir = project_root / ".tasktree" / "state"
            self.assertTrue((state_dir / "tasktree.yaml.state").exists())
            self.assertTrue((state_dir / "sub" / "other.yaml.state").exists())

    def test_state_created_by_root_in_a_container_can_be_used_on_the_host(self):
        """
        Test that a recipe first run by root in a container can then be run on
        the host. Only Linux can fail this: elsewhere Docker makes the host
        user the owner of whatever a container writes.
        """
        repo = Path(__file__).parent.parent.parent
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            (project_root / "Dockerfile").write_text(DOCKERFILE_FOR_NESTED_CALLS)
            (project_root / "tasktree.yaml").write_text(f"""
runners:
  build:
    type: containerised
    engine: docker
    dockerfile: Dockerfile
    interpreter: bash
    run_as_root: true
    volumes:
      - ".:/workspace"
      - "{repo / "src"}:/app/src:ro"
      - "{repo / "schema"}:/app/schema:ro"

tasks:
  parent:
    runner: build
    cmd: python3 -m tasktree.cli --tasks sub/other.yaml child
""")
            (project_root / "sub").mkdir()
            (project_root / "sub" / "other.yaml").write_text(
                "tasks:\n  child:\n    cmd: echo child\n"
            )

            for args in (["parent"], ["--tasks", "sub/other.yaml", "child"]):
                result = run_tasktree_cli(args, cwd=project_root)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

            state_file = project_root / ".tasktree/state/sub/other.yaml.state"
            self.assertEqual(state_file.stat().st_uid, project_root.stat().st_uid)

    def test_real_docker_different_runner_error(self):
        """
        Test that attempting to switch to different Docker runner produces clear error.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Find project source directory for mounting
            test_file_dir = Path(__file__).parent.parent.parent
            src_dir = test_file_dir / "src"
            schema_dir = test_file_dir / "schema"

            # Create two Dockerfiles
            (project_root / "Dockerfile.build").write_text(DOCKERFILE_FOR_NESTED_CALLS)

            (project_root / "Dockerfile.test").write_text(DOCKERFILE_FOR_NESTED_CALLS)

            # Create recipe
            (project_root / "tasktree.yaml").write_text(f"""
runners:
  build:
    type: containerised
    engine: docker
    dockerfile: Dockerfile.build
    context: .
    interpreter:
      cmd: bash
    volumes:
      - ".:/workspace"
      - "{src_dir}:/app/src:ro"
      - "{schema_dir}:/app/schema:ro"

  test:
    type: containerised
    engine: docker
    dockerfile: Dockerfile.test
    context: .
    interpreter:
      cmd: bash
    volumes:
      - ".:/workspace"
      - "{src_dir}:/app/src:ro"
      - "{schema_dir}:/app/schema:ro"

tasks:
  child:
    runner: test
    cmd: echo "test child"

  parent:
    runner: build
    cmd: python3 -m tasktree.cli child
""")

            # Execute parent task - should fail
            result = run_tasktree_cli(["parent"], cwd=project_root)

            self.assertNotEqual(result.returncode, 0, "Should fail when switching Docker runners")

            # Verify error message
            error_output = result.stderr + result.stdout
            self.assertIn("requires containerized runner 'test'", error_output)
            self.assertIn("currently executing inside runner 'build'", error_output)

    def test_real_docker_shell_runner_switch(self):
        """
        Test that switching from Docker runner to shell-only runner works.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Find project source directory for mounting
            test_file_dir = Path(__file__).parent.parent.parent
            src_dir = test_file_dir / "src"
            schema_dir = test_file_dir / "schema"

            # Create Dockerfile
            (project_root / "Dockerfile").write_text(DOCKERFILE_FOR_NESTED_CALLS)

            # Create recipe
            (project_root / "tasktree.yaml").write_text(f"""
runners:
  build:
    type: containerised
    engine: docker
    dockerfile: Dockerfile
    context: .
    interpreter:
      cmd: bash
    volumes:
      - ".:/workspace"
      - "{src_dir}:/app/src:ro"
      - "{schema_dir}:/app/schema:ro"

  lint:
    interpreter:
      cmd: sh
      preamble: "set -e"

tasks:
  child:
    runner: lint
    outputs: [child.txt]
    cmd: echo "shell child" > child.txt

  parent:
    runner: build
    outputs: [parent.txt]
    cmd: |
      python3 -m tasktree.cli child
      echo "docker parent" > parent.txt
""")

            # Execute parent task - should succeed
            result = run_tasktree_cli(["parent"], cwd=project_root)

            self.assertEqual(
                result.returncode,
                0,
                f"CLI failed:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}",
            )

            # Verify outputs created
            child_txt = project_root / "child.txt"
            parent_txt = project_root / "parent.txt"
            self.assertTrue(child_txt.exists())
            self.assertTrue(parent_txt.exists())


if __name__ == "__main__":
    unittest.main()
