"""Unit tests for the schema for ad hoc scripts, derived from the recipe schema."""

import copy
import unittest
from pathlib import Path
from typing import Any

import jsonschema
import yaml

from tasktree.ad_hoc import _WHY_NOT
from tasktree.recipe_schema import load_file_schema, script_schema, script_schema_text

DOCKER = "type: containerised, engine: docker"


def _is_valid(script: str) -> bool:
    validator = jsonschema.Draft7Validator(script_schema(load_file_schema()))
    return validator.is_valid(yaml.safe_load(script))


def _references(schema: Any) -> list[str]:
    if isinstance(schema, list):
        return [ref for item in schema for ref in _references(item)]
    if not isinstance(schema, dict):
        return []
    here = [schema["$ref"]] if isinstance(schema.get("$ref"), str) else []
    return here + [ref for value in schema.values() for ref in _references(value)]


class TestScriptSchema(unittest.TestCase):
    """
    Test what an editor would say about a script.
    """

    def test_is_a_valid_schema(self):
        """
        Test that deriving it leaves the recipe schema alone, too.
        """
        recipe = load_file_schema()
        before = copy.deepcopy(recipe)

        jsonschema.Draft7Validator.check_schema(script_schema(recipe))

        self.assertEqual(recipe, before)

    def test_needs_no_network(self):
        """
        Test that a copy of it works on its own, as it only refers to itself.
        """
        schema = script_schema(load_file_schema())
        references = _references(schema)

        self.assertTrue(references)
        for reference in references:
            self.assertTrue(reference.startswith("#/$defs/"), reference)
            self.assertIn(reference.removeprefix("#/$defs/"), schema["$defs"])
        # Editors resolve references against this, and may fetch it
        self.assertNotIn("$id", schema)

    def test_published_copy_is_up_to_date(self):
        """
        Test the file that editors read, which is generated.
        """
        published = Path(__file__).parents[2] / "schema" / "tasktree-script-schema.json"

        self.assertEqual(
            published.read_text(encoding="utf-8"),
            script_schema_text(),
            "Run 'tt script-schema' to regenerate it",
        )

    def test_accepts_scripts(self):
        """
        Test each form that a field can take.
        """
        for script in (
            "cmd: echo",
            "{ desc: a, cmd: echo, args: [a, { b|bee: { type: int, min: 1 } }] }",
            "{ cmd: echo, interpreter: python3 -u }",
            "{ cmd: echo, interpreter: { cmd: python3, ext: .py, preamble: a } }",
            "{ cmd: echo, runner: { interpreter: zsh } }",
            f"{{ cmd: echo, runner: {{ {DOCKER}, image: a, interpreter: {{ cmd: b }} }} }}",
            "{ cmd: echo, runner: { type: nix, flake: . } }",
        ):
            with self.subTest(script):
                self.assertTrue(_is_valid(script))

    def test_refuses_what_is_not_a_script(self):
        """
        Test names of runners and interpreters, and what only recipes have.
        """
        for script in (
            "{}",
            "tasks: { a: { cmd: echo } }",
            "{ cmd: echo, deps: [a] }",
            "{ cmd: echo, args: [{ a: { type: nonsense } }] }",
            "{ cmd: echo, runner: builder }",
            "{ cmd: echo, interpreter: { use: py } }",
            "{ cmd: echo, runner: { interpreter: { use: py } } }",
            f"{{ cmd: echo, runner: {{ {DOCKER} }} }}",
        ):
            with self.subTest(script):
                self.assertFalse(_is_valid(script))

    def test_every_other_field_has_a_reason(self):
        """
        Test that a field added to recipes or tasks is either allowed in a
        script, or that the error for it says why not.
        """
        # A recipe's own description is left out, as 'desc' is the one to use
        recipe = load_file_schema()["properties"]
        (task,) = recipe["tasks"]["patternProperties"].values()
        refused = {*recipe, *task["properties"]} - {"description"}
        refused -= set(script_schema(load_file_schema())["properties"])

        self.assertEqual(refused - set(_WHY_NOT), set())


if __name__ == "__main__":
    unittest.main()
