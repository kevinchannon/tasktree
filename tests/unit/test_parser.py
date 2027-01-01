"""
Tests for parser module.
"""

import os
import platform
import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

import yaml

from helpers.rendering import runner_field_when_used

from tasktree.parser import (
    load_recipe,
    CONTAINERISED_RUNNER_TYPE,
    DOCKER_RUNNER_ENGINE,
    NIX_RUNNER_TYPE,
    CircularImportError,
    ContainerisedRunner,
    DockerRunner,
    EvalCommands,
    HostRunner,
    NixRunner,
    Recipe,
    Runner,
    Task,
    _resolve_eval_variable,
    containerised_runner_from_config,
    find_recipe_file,
    nix_runner_from_config,
    parse_arg_spec,
    runner_from_config,
    parse_recipe,
    render_arg_spec,
    render_static_value,
    host_builtin_variables,
)
from tasktree.interpreter import Interpreter


class TestParseArgSpec(unittest.TestCase):
    """
    """

    def test_parse_simple_arg(self):
        """
        Test parsing a simple argument name.
        """
        spec = parse_arg_spec("environment")
        self.assertEqual(spec.name, "environment")
        self.assertEqual(spec.arg_type, "str")
        self.assertIsNone(spec.default)
        self.assertFalse(spec.is_exported)

    def test_parse_arg_with_default_raises_error(self):
        """
        Test that string format with default raises error.
        """
        with self.assertRaises(ValueError) as context:
            parse_arg_spec("region=eu-west-1")
        self.assertIn("Invalid argument syntax", str(context.exception))

    def test_parse_arg_with_type_raises_error(self):
        """
        Test that string format with type raises error.
        """
        with self.assertRaises(ValueError) as context:
            parse_arg_spec("port:int")
        self.assertIn("Invalid argument syntax", str(context.exception))

    def test_parse_arg_with_type_and_default_raises_error(self):
        """
        Test that string format with type and default raises error.
        """
        with self.assertRaises(ValueError) as context:
            parse_arg_spec("port:int=8080")
        self.assertIn("Invalid argument syntax", str(context.exception))

    def test_parse_exported_arg(self):
        """
        Test parsing exported argument ($ prefix).
        """
        spec = parse_arg_spec("$server")
        self.assertEqual(spec.name, "server")
        self.assertEqual(spec.arg_type, "str")
        self.assertIsNone(spec.default)
        self.assertTrue(spec.is_exported)

    def test_parse_exported_arg_with_default_raises_error(self):
        """
        Test that exported argument string format with default raises error.
        """
        with self.assertRaises(ValueError) as context:
            parse_arg_spec("$user=admin")
        self.assertIn("Invalid argument syntax", str(context.exception))

    def test_parse_exported_arg_with_type_raises_error(self):
        """
        Test that exported arguments with type annotations raise error.
        """
        with self.assertRaises(ValueError) as context:
            parse_arg_spec("$server:str")
        self.assertIn("Invalid argument syntax", str(context.exception))

    def test_parse_exported_arg_with_type_and_default_raises_error(self):
        """
        Test that exported arguments with type and default raise error.
        """
        with self.assertRaises(ValueError) as context:
            parse_arg_spec("$port:int=8080")
        self.assertIn("Invalid argument syntax", str(context.exception))

    def test_yaml_parses_dollar_prefix_as_literal(self):
        """
        Test that PyYAML correctly parses $ prefix as literal text.
        """
        yaml_text = """
args:
  - $server
  - environment
"""
        data = yaml.safe_load(yaml_text)
        self.assertEqual(data["args"][0], "$server")
        self.assertEqual(data["args"][1], "environment")


class TestShortArgNames(unittest.TestCase):
    """
    Test the short name of an argument, declared as in f|file.
    """

    def test_short_name_is_split_from_the_name(self):
        """
        Test every form that an argument can be declared in.
        """
        for declared in ("f|file", {"f|file": {"type": "path"}}):
            with self.subTest(declared):
                spec = parse_arg_spec(declared)

                self.assertEqual((spec.short_name, spec.name), ("f", "file"))
                self.assertFalse(spec.is_exported)

        for declared in ("$d|dry-run", {"$d|dry-run": {"default": "x"}}):
            with self.subTest(declared):
                spec = parse_arg_spec(declared)

                self.assertEqual((spec.short_name, spec.name), ("d", "dry_run"))
                self.assertTrue(spec.is_exported)

    def test_a_name_of_one_letter_is_its_own_short_name(self):
        """
        Test that -h is still left for help, and that a digit is not a letter.
        """
        for name, short_name in {"n": "n", "h": None, "5": None, "file": None}.items():
            with self.subTest(name):
                self.assertEqual(parse_arg_spec(name).short_name, short_name)

    def test_names_that_are_not_one_letter_and_a_longer_name(self):
        """
        Test that the error says what was written.
        """
        bad = ("|file", "f|", "fi|file", "file|f", "f|g", "5|five", "-|x-y", "f|a|b", "é|été")
        for declared in bad:
            with self.subTest(declared):
                with self.assertRaisesRegex(ValueError, re.escape(f"'{declared}'")):
                    parse_arg_spec(declared)

    def test_short_name_for_help_is_reserved(self):
        """
        Test that the error says why, as h is a letter.
        """
        with self.assertRaisesRegex(ValueError, "-h is for help"):
            parse_arg_spec("h|host")


class TestArgDescriptions(unittest.TestCase):
    """
    Test the description of an argument.
    """

    def test_description_is_kept_and_changes_nothing_else(self):
        """
        Test that the type is still worked out from the other fields.
        """
        spec = parse_arg_spec({"n|count": {"default": 3, "desc": "How many"}})

        self.assertEqual(spec.desc, "How many")
        self.assertEqual((spec.name, spec.arg_type, spec.default), ("count", "int", "3"))

    def test_exported_argument_can_have_one(self):
        """
        Test that it is not refused as a type is.
        """
        self.assertEqual(parse_arg_spec({"$host": {"desc": "Where"}}).desc, "Where")

    def test_there_is_none_by_default(self):
        """
        Test both ways of declaring an argument.
        """
        for arg in ("count", {"count": {"type": "int"}}):
            with self.subTest(arg):
                self.assertEqual(parse_arg_spec(arg).desc, "")


class TestArgNamesThatCannotBeUsed(unittest.TestCase):
    """
    Test the names that could not be typed, or used in a template.
    """

    def test_dashes_before_the_name(self):
        """
        Test that the error gives the name to declare instead.
        """
        names = {
            "--foo": "foo",
            "-x": "x",
            "$--out-dir": "$out-dir",
            "f|--file": "f|file",
            "$f|-file": "$f|file",
        }
        for declared, instead in names.items():
            for arg in (declared, {declared: {"default": "x"}}):
                with self.subTest(arg):
                    with self.assertRaises(ValueError) as raised:
                        parse_arg_spec(arg)

                    self.assertIn(f"'{declared}'", str(raised.exception))
                    self.assertIn(f"Declare it as '{instead}'", str(raised.exception))

    def test_help_is_reserved(self):
        """
        Test that the error says why, as the name looks like any other.
        """
        for declared in ("help", "$help", "x|help"):
            for arg in (declared, {declared: {"default": "x"}}):
                with self.subTest(arg):
                    with self.assertRaisesRegex(ValueError, "--help is for help"):
                        parse_arg_spec(arg)

    def test_spaces_and_punctuation(self):
        """
        Test that the error says what a name can have in it.
        """
        for declared in ("a b", "a.b", "a/b", "f|a b", "$$a", "f|$file", "a\n", "", "$", "--"):
            for arg in (declared, {declared: {"default": "x"}}):
                with self.subTest(arg):
                    with self.assertRaisesRegex(ValueError, "letters, digits, hyphens"):
                        parse_arg_spec(arg)

    def test_names_that_can_be_used(self):
        """
        Test that the rule is no stricter than it needs to be.
        """
        for declared in ("a", "out-dir", "out_dir", "_x", "a--b", "x2", "2fa", "été"):
            for arg in (declared, {declared: {"default": "x"}}):
                with self.subTest(arg):
                    self.assertEqual(parse_arg_spec(arg).name, declared.replace("-", "_"))


class TestParseArgSpecYAML(unittest.TestCase):
    """
    Tests for YAML-based argument syntax.
    """

    def test_parse_simple_string_arg(self):
        """
        Test parsing simple argument as string.
        """
        spec = parse_arg_spec("key1")
        self.assertEqual(spec.name, "key1")
        self.assertEqual(spec.arg_type, "str")
        self.assertIsNone(spec.default)
        self.assertFalse(spec.is_exported)

    def test_parse_arg_with_default_only(self):
        """
        Test argument with default value, no explicit type.
        """
        spec = parse_arg_spec({"key2": {"default": "foo"}})
        self.assertEqual(spec.name, "key2")
        self.assertEqual(spec.arg_type, "str")
        self.assertEqual(spec.default, "foo")
        self.assertFalse(spec.is_exported)

    def test_parse_arg_with_type_only(self):
        """
        Test argument with type, no default.
        """
        spec = parse_arg_spec({"port": {"type": "int"}})
        self.assertEqual(spec.name, "port")
        self.assertEqual(spec.arg_type, "int")
        self.assertIsNone(spec.default)
        self.assertFalse(spec.is_exported)

    def test_parse_arg_with_type_and_default(self):
        """
        Test argument with both type and default.
        """
        spec = parse_arg_spec({"port": {"type": "int", "default": 8080}})
        self.assertEqual(spec.name, "port")
        self.assertEqual(spec.arg_type, "int")
        self.assertEqual(spec.default, "8080")
        self.assertFalse(spec.is_exported)

    def test_parse_exported_arg_dict_syntax(self):
        """
        Test exported argument using dictionary syntax.
        """
        spec = parse_arg_spec({"$server": {"default": "localhost"}})
        self.assertEqual(spec.name, "server")
        self.assertEqual(spec.arg_type, "str")
        self.assertEqual(spec.default, "localhost")
        self.assertTrue(spec.is_exported)

    def test_infer_type_from_string_default(self):
        """
        Test type inference from string default value.
        """
        spec = parse_arg_spec({"name": {"default": "foo"}})
        self.assertEqual(spec.arg_type, "str")

    def test_infer_type_from_int_default(self):
        """
        Test type inference from int default value.
        """
        spec = parse_arg_spec({"count": {"default": 42}})
        self.assertEqual(spec.arg_type, "int")

    def test_infer_type_from_float_default(self):
        """
        Test type inference from float default value.
        """
        spec = parse_arg_spec({"pi": {"default": 3.14}})
        self.assertEqual(spec.arg_type, "float")

    def test_infer_type_from_bool_default(self):
        """
        Test type inference from bool default value.
        """
        spec = parse_arg_spec({"enabled": {"default": True}})
        self.assertEqual(spec.arg_type, "bool")

    def test_reject_unknown_type(self):
        """
        Test error on unsupported type name.
        """
        with self.assertRaises(ValueError) as cm:
            parse_arg_spec({"arg": {"type": "unknown"}})
        self.assertIn("Unknown type", str(cm.exception))
        self.assertIn("unknown", str(cm.exception))

    def test_reject_exported_arg_with_type(self):
        """
        Test that exported args with type annotations raise error.
        """
        with self.assertRaises(ValueError) as cm:
            parse_arg_spec({"$server": {"type": "int"}})
        self.assertIn("Type annotations not allowed", str(cm.exception))
        self.assertIn("$server", str(cm.exception))

    def test_parse_inline_dict_syntax(self):
        """
        Test flow mapping syntax { type: int, default: 42 }.
        """
        # YAML parses inline dicts the same as block dicts
        spec = parse_arg_spec({"key": {"type": "int", "default": 42}})
        self.assertEqual(spec.name, "key")
        self.assertEqual(spec.arg_type, "int")
        self.assertEqual(spec.default, "42")

    def test_null_default_value(self):
        """
        Test explicit default: null or default: ~.
        """
        spec = parse_arg_spec({"arg": {"default": None}})
        self.assertEqual(spec.name, "arg")
        self.assertEqual(spec.arg_type, "str")
        # None default remains as None (not converted to string)
        self.assertIsNone(spec.default)

    def test_reject_incompatible_default(self):
        """
        Test error when default doesn't match declared type.
        """
        with self.assertRaises(ValueError) as cm:
            parse_arg_spec({"port": {"type": "int", "default": "not_a_number"}})
        self.assertIn("incompatible", str(cm.exception).lower())

    def test_string_defaults_with_special_chars(self):
        """
        Test string defaults with quotes, newlines, etc.
        """
        spec = parse_arg_spec({"msg": {"default": "hello\nworld"}})
        self.assertEqual(spec.default, "hello\nworld")

    def test_empty_config_dict(self):
        """
        Test empty config dict defaults to str type with no default.
        """
        spec = parse_arg_spec({"arg": {}})
        self.assertEqual(spec.name, "arg")
        self.assertEqual(spec.arg_type, "str")
        self.assertIsNone(spec.default)
        self.assertFalse(spec.is_exported)

    def test_mixed_string_and_dict_formats(self):
        """
        Test mixing string and dict argument formats in same list.
        """
        # Parse different formats
        simple = parse_arg_spec("env")
        with_default = parse_arg_spec({"region": {"default": "us-east-1"}})
        with_type = parse_arg_spec({"port": {"type": "int", "default": 8080}})
        exported = parse_arg_spec("$server")

        # Verify simple string format
        self.assertEqual(simple.name, "env")
        self.assertEqual(simple.arg_type, "str")
        self.assertIsNone(simple.default)
        self.assertFalse(simple.is_exported)

        # Verify dict with default
        self.assertEqual(with_default.name, "region")
        self.assertEqual(with_default.arg_type, "str")
        self.assertEqual(with_default.default, "us-east-1")
        self.assertFalse(with_default.is_exported)

        # Verify dict with type and default
        self.assertEqual(with_type.name, "port")
        self.assertEqual(with_type.arg_type, "int")
        self.assertEqual(with_type.default, "8080")
        self.assertFalse(with_type.is_exported)

        # Verify exported string format
        self.assertEqual(exported.name, "server")
        self.assertEqual(exported.arg_type, "str")
        self.assertIsNone(exported.default)
        self.assertTrue(exported.is_exported)


class TestParseArgSpecChoices(unittest.TestCase):
    """
    Tests for choices validation in argument specifications.
    """

    def test_valid_choices_with_explicit_type(self):
        """
        Test choices with explicit type match.
        """
        spec = parse_arg_spec(
            {"environment": {"type": "str", "choices": ["dev", "staging", "prod"]}}
        )
        self.assertEqual(spec.name, "environment")
        self.assertEqual(spec.arg_type, "str")
        self.assertIsNone(spec.default)
        self.assertEqual(spec.choices, ["dev", "staging", "prod"])

    def test_valid_choices_with_type_inference(self):
        """
        Test type inference from choices.
        """
        spec = parse_arg_spec({"region": {"choices": ["us-east-1", "eu-west-1"]}})
        self.assertEqual(spec.name, "region")
        self.assertEqual(spec.arg_type, "str")
        self.assertEqual(spec.choices, ["us-east-1", "eu-west-1"])

    def test_int_choices_inferred(self):
        """
        Test type inference from integer choices.
        """
        spec = parse_arg_spec({"priority": {"choices": [1, 2, 3]}})
        self.assertEqual(spec.name, "priority")
        self.assertEqual(spec.arg_type, "int")
        self.assertEqual(spec.choices, [1, 2, 3])

    def test_mixed_types_in_choices_error(self):
        """
        Test that mixed types in choices produces error.
        """
        with self.assertRaises(ValueError) as cm:
            parse_arg_spec({"arg": {"choices": [1, "two", 3]}})
        self.assertIn("same type", str(cm.exception).lower())

    def test_boolean_type_with_choices_error(self):
        """
        Test that boolean type with choices produces error.
        """
        with self.assertRaises(ValueError) as cm:
            parse_arg_spec({"flag": {"type": "bool", "choices": [True, False]}})
        self.assertIn("boolean", str(cm.exception).lower())

    def test_choices_and_min_mutual_exclusivity(self):
        """
        Test that choices and min are mutually exclusive.
        """
        with self.assertRaises(ValueError) as cm:
            parse_arg_spec({"arg": {"type": "int", "choices": [1, 2, 3], "min": 1}})
        self.assertIn("mutually exclusive", str(cm.exception).lower())

    def test_choices_and_max_mutual_exclusivity(self):
        """
        Test that choices and max are mutually exclusive.
        """
        with self.assertRaises(ValueError) as cm:
            parse_arg_spec({"arg": {"type": "int", "choices": [1, 2, 3], "max": 10}})
        self.assertIn("mutually exclusive", str(cm.exception).lower())

    def test_default_in_choices_valid(self):
        """
        Test that default value in choices passes.
        """
        spec = parse_arg_spec({"env": {"choices": ["dev", "prod"], "default": "dev"}})
        self.assertEqual(spec.default, "dev")
        self.assertEqual(spec.choices, ["dev", "prod"])

    def test_default_not_in_choices_error(self):
        """
        Test that default value not in choices produces error.
        """
        with self.assertRaises(ValueError) as cm:
            parse_arg_spec({"env": {"choices": ["dev", "prod"], "default": "staging"}})
        self.assertIn("not in the choices list", str(cm.exception))

    def test_default_is_not_compared_with_choices_while_either_holds_a_template(self):
        """
        What a template stands for is not known until it is filled in, and the
        spec is parsed again after that.
        """
        for default, choices in (
            ("release", ["{{ var.tag | lower }}", "debug"]),
            ("release", ["debug", "{% if var.x %}release{% endif %}"]),
            ("{{ var.tag }}", ["release", "debug"]),
            ("{% if var.x %}release{% endif %}", ["release", "debug"]),
            ("release{# the usual one #}", ["release", "debug"]),
            ("{{ var.tag }}", ["{{ var.tag | lower }}", "debug"]),
        ):
            with self.subTest(default=default, choices=choices):
                spec = parse_arg_spec({"env": {"default": default, "choices": choices}})
                self.assertEqual(spec.default, default)
                self.assertEqual(spec.choices, choices)

    def test_a_template_in_a_number_argument_is_reported_as_the_wrong_type(self):
        for config in (
            {"default": "{{ var.n }}", "choices": [1, 2]},
            {"default": 2, "choices": ["{{ var.n }}", "{{ var.m }}"]},
        ):
            with self.subTest(config=config):
                with self.assertRaises(ValueError) as cm:
                    parse_arg_spec({"count": {"type": "int", **config}})
                self.assertIn("type 'int'", str(cm.exception))
                self.assertIn("has type 'str'", str(cm.exception))

    def test_braces_that_are_not_a_template_do_not_stop_the_comparison(self):
        """
        A shell-style ${NAME} is plain text to Tasktree.
        """
        with self.assertRaises(ValueError) as cm:
            parse_arg_spec({"env": {"default": "x", "choices": ["${NAME}", "{a}"]}})
        self.assertIn("not in the choices list", str(cm.exception))

    def test_choice_values_match_explicit_type(self):
        """
        Test that explicit type validation works with choices.
        """
        spec = parse_arg_spec({"count": {"type": "int", "choices": [1, 2, 3]}})
        self.assertEqual(spec.arg_type, "int")
        self.assertEqual(spec.choices, [1, 2, 3])

    def test_choice_values_dont_match_explicit_type_error(self):
        """
        Test that choice values not matching explicit type produces error.
        """
        with self.assertRaises(ValueError) as cm:
            parse_arg_spec({"count": {"type": "int", "choices": ["one", "two"]}})
        self.assertIn("do not match explicit type", str(cm.exception))

    def test_string_choices_with_spaces(self):
        """
        Test that string choices with spaces parse correctly.
        """
        spec = parse_arg_spec({"message": {"choices": ["hello world", "foo bar"]}})
        self.assertEqual(spec.choices, ["hello world", "foo bar"])

    def test_float_choices(self):
        """
        Test float choices.
        """
        spec = parse_arg_spec({"ratio": {"type": "float", "choices": [0.5, 1.0, 1.5]}})
        self.assertEqual(spec.arg_type, "float")
        self.assertEqual(spec.choices, [0.5, 1.0, 1.5])

    def test_choices_line_lists_the_choices_as_values_of_their_type(self):
        for config, line in (
            ({"choices": ["dev", "prod"]}, "Valid choices: 'dev', 'prod'"),
            ({"choices": [1, 2]}, "Valid choices: 1, 2"),
            ({"type": "int"}, ""),
        ):
            with self.subTest(config=config):
                self.assertEqual(parse_arg_spec({"arg": config}).choices_line(), line)

    def test_type_inference_from_choices_and_default_consistent(self):
        """
        Test that type inferred from choices and default is consistent.
        """
        spec = parse_arg_spec({"priority": {"choices": [1, 2, 3], "default": 2}})
        self.assertEqual(spec.arg_type, "int")
        self.assertEqual(spec.default, "2")
        self.assertEqual(spec.choices, [1, 2, 3])

    def test_type_inference_from_choices_and_default_inconsistent_error(self):
        """
        Test that inconsistent types from choices and default produces error.
        """
        with self.assertRaises(ValueError) as cm:
            parse_arg_spec({"arg": {"choices": [1, 2, 3], "default": "two"}})
        self.assertIn("inconsistent types", str(cm.exception).lower())


class TestParseRecipe(unittest.TestCase):
    """
    """

    def test_parse_simple_recipe(self):
        """
        Test parsing a simple recipe with one task.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  build:
    cmd: cargo build --release
""")

            recipe = parse_recipe(recipe_path)
            self.assertIn("build", recipe.tasks)
            task = recipe.tasks["build"]
            self.assertEqual(task.name, "build")
            self.assertEqual(task.cmd, "cargo build --release")

    def test_parse_task_with_all_fields(self):
        """
        Test parsing task with all fields.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  build:
    desc: Build the project
    deps: [lint]
    inputs: ["src/**/*.rs"]
    outputs: [target/release/bin]
    working_dir: subproject
    args:
      - environment
      - region: { default: eu-west-1 }
    cmd: cargo build --release
""")

            recipe = parse_recipe(recipe_path)
            task = recipe.tasks["build"]
            self.assertEqual(task.desc, "Build the project")
            self.assertEqual(task.deps, ["lint"])
            self.assertEqual(task.inputs, ["src/**/*.rs"])
            self.assertEqual(task.outputs, ["target/release/bin"])
            self.assertEqual(task.working_dir, "subproject")
            self.assertEqual(len(task.args), 2)
            self.assertEqual(task.args[0], "environment")
            self.assertIsInstance(task.args[1], dict)
            self.assertEqual(task.cmd, "cargo build --release")

    def test_parse_with_imports(self):
        """
        Test parsing recipe with imports.
        """
        with TemporaryDirectory() as tmpdir:
            # Create import file
            import_dir = Path(tmpdir) / "common"
            import_dir.mkdir()
            import_file = import_dir / "build.yaml"
            import_file.write_text("""
tasks:
  compile:
    cmd: cargo build
""")

            # Create main recipe
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
imports:
  - file: common/build.yaml
    as: build

tasks:
  test:
    deps: [build.compile]
    cmd: cargo test
""")

            recipe = parse_recipe(recipe_path)
            self.assertIn("build.compile", recipe.tasks)
            self.assertIn("test", recipe.tasks)

            compile_task = recipe.tasks["build.compile"]
            self.assertEqual(compile_task.name, "build.compile")
            self.assertEqual(compile_task.cmd, "cargo build")

            test_task = recipe.tasks["test"]
            self.assertEqual(test_task.deps, ["build.compile"])


class TestParseInterpretersSectionRecipe(unittest.TestCase):
    """Tests for the top-level 'interpreters' section in a full recipe."""

    def test_interpreters_section_is_parsed(self):
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
interpreters:
  py:
    cmd: python3
    ext: .py
tasks:
  build:
    cmd: echo hi
""")
            recipe = parse_recipe(recipe_path)
            self.assertEqual(recipe.interpreters["py"], Interpreter(cmd="python3", ext=".py"))


class TestParseTaskInterpreter(unittest.TestCase):
    """Tests for the task-level 'interpreter' name reference."""

    def test_task_interpreter_defaults_to_empty(self):
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  build:
    cmd: echo hi
""")
            recipe = parse_recipe(recipe_path)
            self.assertEqual(recipe.tasks["build"].interpreter, "")

    def test_task_interpreter_names_a_defined_interpreter(self):
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
interpreters:
  py:
    cmd: python3
tasks:
  build:
    interpreter: py
    cmd: print('hi')
""")
            recipe = parse_recipe(recipe_path)
            self.assertEqual(recipe.tasks["build"].interpreter, "py")

    def test_unknown_task_interpreter_raises(self):
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  build:
    interpreter: nonsuch
    cmd: echo hi
""")
            with self.assertRaises(ValueError) as ctx:
                parse_recipe(recipe_path)
            self.assertIn("nonsuch", str(ctx.exception))
            self.assertIn("build", str(ctx.exception))


class TestParseRunnerInterpreter(unittest.TestCase):
    """Tests for the runner-level 'interpreter' field (inline or use:)."""

    def test_runner_without_interpreter_is_none(self):
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
runners:
  host:
    working_dir: sub
tasks:
  build:
    cmd: echo hi
""")
            recipe = parse_recipe(recipe_path)
            self.assertIsNone(recipe.get_runner("host").interpreter)

    def test_runner_inline_interpreter(self):
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
runners:
  py:
    interpreter: { cmd: python3 }
tasks:
  build:
    cmd: echo hi
""")
            recipe = parse_recipe(recipe_path)
            self.assertEqual(recipe.get_runner("py").interpreter, Interpreter(cmd="python3"))

    def test_runner_use_reference(self):
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
interpreters:
  py:
    cmd: python3
    ext: .py
runners:
  pyrun:
    interpreter: { use: py }
tasks:
  build:
    cmd: echo hi
""")
            recipe = parse_recipe(recipe_path)
            self.assertEqual(
                recipe.get_runner("pyrun").interpreter, Interpreter(cmd="python3", ext=".py")
            )

    def test_runner_use_unknown_raises(self):
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
runners:
  pyrun:
    interpreter: { use: nope }
tasks:
  build:
    cmd: echo hi
""")
            with self.assertRaises(ValueError) as ctx:
                parse_recipe(recipe_path)
            self.assertIn("nope", str(ctx.exception))

    def test_docker_runner_with_interpreter_ok(self):
        with TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "Dockerfile").write_text("FROM alpine\n")
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
runners:
  builder:
    type: containerised
    engine: docker
    dockerfile: Dockerfile
    interpreter: { cmd: bash }
tasks:
  build:
    runner: builder
    cmd: echo hi
""")
            recipe = parse_recipe(recipe_path)
            self.assertEqual(
                recipe.get_runner("builder").interpreter, Interpreter(cmd="bash")
            )


class TestParseImports(unittest.TestCase):
    """
    Test parsing of recipe imports with various edge cases.
    """

    def test_multiple_imports(self):
        """
        Test importing multiple files.
        """
        with TemporaryDirectory() as tmpdir:
            # Create first import
            (Path(tmpdir) / "build.yaml").write_text("""
tasks:
  compile:
    cmd: cargo build
""")
            # Create second import
            (Path(tmpdir) / "test.yaml").write_text("""
tasks:
  unit:
    cmd: cargo test --lib
  integration:
    cmd: cargo test --test '*'
""")

            # Create main recipe
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
imports:
  - file: build.yaml
    as: build
  - file: test.yaml
    as: test

tasks:
  all:
    deps: [build.compile, test.unit, test.integration]
    cmd: echo "All done"
""")

            recipe = parse_recipe(recipe_path)
            self.assertIn("build.compile", recipe.tasks)
            self.assertIn("test.unit", recipe.tasks)
            self.assertIn("test.integration", recipe.tasks)
            self.assertIn("all", recipe.tasks)

            all_task = recipe.tasks["all"]
            self.assertEqual(
                all_task.deps, ["build.compile", "test.unit", "test.integration"]
            )

    def test_nested_imports(self):
        """
        Test that imported files can also have imports (nested imports).
        """
        with TemporaryDirectory() as tmpdir:
            # Create deepest level import
            (Path(tmpdir) / "base.yaml").write_text("""
tasks:
  setup:
    cmd: echo "base setup"
""")

            # Create middle level import that imports base
            (Path(tmpdir) / "common.yaml").write_text("""
imports:
  - file: base.yaml
    as: base

tasks:
  prepare:
    deps: [base.setup]
    cmd: echo "common prepare"
""")

            # Create main recipe that imports common
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
imports:
  - file: common.yaml
    as: common

tasks:
  build:
    deps: [common.prepare, common.base.setup]
    cmd: echo "building"
""")

            recipe = parse_recipe(recipe_path)
            self.assertIn("common.base.setup", recipe.tasks)
            self.assertIn("common.prepare", recipe.tasks)
            self.assertIn("build", recipe.tasks)

            build_task = recipe.tasks["build"]
            self.assertEqual(build_task.deps, ["common.prepare", "common.base.setup"])

    def test_deep_nested_imports(self):
        """
        Test deeply nested imports (A -> B -> C -> D).
        """
        with TemporaryDirectory() as tmpdir:
            # Level 4 (deepest)
            (Path(tmpdir) / "level4.yaml").write_text("""
tasks:
  task4:
    cmd: echo "level 4"
""")

            # Level 3
            (Path(tmpdir) / "level3.yaml").write_text("""
imports:
  - file: level4.yaml
    as: l4

tasks:
  task3:
    deps: [l4.task4]
    cmd: echo "level 3"
""")

            # Level 2
            (Path(tmpdir) / "level2.yaml").write_text("""
imports:
  - file: level3.yaml
    as: l3

tasks:
  task2:
    deps: [l3.task3]
    cmd: echo "level 2"
""")

            # Level 1 (main)
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
imports:
  - file: level2.yaml
    as: l2

tasks:
  task1:
    deps: [l2.task2]
    cmd: echo "level 1"
""")

            recipe = parse_recipe(recipe_path)
            self.assertIn("l2.l3.l4.task4", recipe.tasks)
            self.assertIn("l2.l3.task3", recipe.tasks)
            self.assertIn("l2.task2", recipe.tasks)
            self.assertIn("task1", recipe.tasks)

    def test_diamond_import_topology(self):
        """
        Test diamond import pattern: A imports B and C, both import D.
        """
        with TemporaryDirectory() as tmpdir:
            # Base file (D)
            (Path(tmpdir) / "base.yaml").write_text("""
tasks:
  setup:
    cmd: echo "base setup"
""")

            # Left branch (B)
            (Path(tmpdir) / "left.yaml").write_text("""
imports:
  - file: base.yaml
    as: base

tasks:
  left-task:
    deps: [base.setup]
    cmd: echo "left"
""")

            # Right branch (C)
            (Path(tmpdir) / "right.yaml").write_text("""
imports:
  - file: base.yaml
    as: base

tasks:
  right-task:
    deps: [base.setup]
    cmd: echo "right"
""")

            # Main file (A)
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
imports:
  - file: left.yaml
    as: left
  - file: right.yaml
    as: right

tasks:
  main:
    deps: [left.left-task, right.right-task]
    cmd: echo "main"
""")

            recipe = parse_recipe(recipe_path)
            # Both paths to base.setup should exist
            self.assertIn("left.base.setup", recipe.tasks)
            self.assertIn("right.base.setup", recipe.tasks)
            self.assertIn("left.left-task", recipe.tasks)
            self.assertIn("right.right-task", recipe.tasks)
            self.assertIn("main", recipe.tasks)

    def test_import_file_not_found(self):
        """
        Test that importing a non-existent file raises an error.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
imports:
  - file: nonexistent.yaml
    as: missing

tasks:
  task:
    cmd: echo "test"
""")

            with self.assertRaises(FileNotFoundError):
                parse_recipe(recipe_path)

    def test_import_with_relative_paths(self):
        """
        Test importing files from subdirectories.
        """
        with TemporaryDirectory() as tmpdir:
            # Create nested directory structure
            subdir = Path(tmpdir) / "tasks" / "build"
            subdir.mkdir(parents=True)

            (subdir / "compile.yaml").write_text("""
tasks:
  rust:
    cmd: cargo build
  python:
    cmd: python -m build
""")

            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
imports:
  - file: tasks/build/compile.yaml
    as: compile

tasks:
  all:
    deps: [compile.rust, compile.python]
    cmd: echo "done"
""")

            recipe = parse_recipe(recipe_path)
            self.assertIn("compile.rust", recipe.tasks)
            self.assertIn("compile.python", recipe.tasks)

    def test_import_preserves_task_properties(self):
        """
        Test that imported tasks preserve all their properties.
        """
        with TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "import.yaml").write_text("""
tasks:
  build:
    desc: Build the project
    inputs: ["src/**/*.rs"]
    outputs: [target/release/bin]
    working_dir: subproject
    args:
      - environment
      - region: { default: eu-west-1 }
    cmd: cargo build --release
""")

            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
imports:
  - file: import.yaml
    as: imported
""")

            recipe = parse_recipe(recipe_path)
            task = recipe.tasks["imported.build"]

            self.assertEqual(task.desc, "Build the project")
            self.assertEqual(task.inputs, ["src/**/*.rs"])
            self.assertEqual(task.outputs, ["target/release/bin"])
            self.assertEqual(task.working_dir, "subproject")
            self.assertEqual(
                task.args, ["environment", {"region": {"default": "eu-west-1"}}]
            )
            self.assertEqual(task.cmd, "cargo build --release")

    def test_cross_import_dependencies(self):
        """
        Test tasks in one import depending on tasks from another import.
        """
        with TemporaryDirectory() as tmpdir:
            # First import defines build
            (Path(tmpdir) / "build.yaml").write_text("""
tasks:
  compile:
    cmd: cargo build
""")

            # Second import depends on first import
            (Path(tmpdir) / "test.yaml").write_text("""
tasks:
  run-tests:
    deps: [build.compile]
    cmd: cargo test
""")

            # Main recipe imports both
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
imports:
  - file: build.yaml
    as: build
  - file: test.yaml
    as: test
""")

            recipe = parse_recipe(recipe_path)

            # The dependency should be rewritten to use the full namespace
            test_task = recipe.tasks["test.run-tests"]
            # Note: This tests current behavior - the dep might stay as "build.compile"
            # or might need namespace resolution
            self.assertEqual(test_task.deps, ["build.compile"])

    def test_empty_import_file(self):
        """
        Test importing a file with no tasks.
        """
        with TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "empty.yaml").write_text("")

            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
imports:
  - file: empty.yaml
    as: empty

tasks:
  task:
    cmd: echo "test"
""")

            recipe = parse_recipe(recipe_path)
            # Should not crash, just have no tasks from the import
            self.assertIn("task", recipe.tasks)
            # No tasks should be prefixed with "empty."
            empty_tasks = [name for name in recipe.tasks if name.startswith("empty.")]
            self.assertEqual(len(empty_tasks), 0)

    def test_import_file_with_only_whitespace(self):
        """
        Test importing a file that only contains whitespace/comments.
        """
        with TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "whitespace.yaml").write_text("""
# This file only has comments


# And whitespace
""")

            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
imports:
  - file: whitespace.yaml
    as: ws

tasks:
  task:
    cmd: echo "test"
""")

            recipe = parse_recipe(recipe_path)
            self.assertIn("task", recipe.tasks)

    def test_circular_import_self_reference(self):
        """
        Test that a file importing itself raises CircularImportError.
        """
        with TemporaryDirectory() as tmpdir:
            # Create a file that imports itself
            (Path(tmpdir) / "self.yaml").write_text("""
imports:
  - file: self.yaml
    as: myself

tasks:
  task:
    cmd: echo "test"
""")

            recipe_path = Path(tmpdir) / "self.yaml"
            with self.assertRaises(CircularImportError) as cm:
                parse_recipe(recipe_path)

            # Check error message shows the circular chain
            self.assertIn("Circular import detected", str(cm.exception))
            self.assertIn("self.yaml", str(cm.exception))

    def test_circular_import_two_files(self):
        """
        Test that A→B→A circular import is detected.
        """
        with TemporaryDirectory() as tmpdir:
            # A imports B
            (Path(tmpdir) / "a.yaml").write_text("""
imports:
  - file: b.yaml
    as: b

tasks:
  task-a:
    cmd: echo "a"
""")

            # B imports A (creates cycle)
            (Path(tmpdir) / "b.yaml").write_text("""
imports:
  - file: a.yaml
    as: a

tasks:
  task-b:
    cmd: echo "b"
""")

            recipe_path = Path(tmpdir) / "a.yaml"
            with self.assertRaises(CircularImportError) as cm:
                parse_recipe(recipe_path)

            error_msg = str(cm.exception)
            self.assertIn("Circular import detected", error_msg)
            # Should show the chain: a.yaml → b.yaml → a.yaml
            self.assertIn("a.yaml", error_msg)
            self.assertIn("b.yaml", error_msg)

    def test_circular_import_three_files(self):
        """
        Test that A→B→C→A circular import is detected.
        """
        with TemporaryDirectory() as tmpdir:
            # A imports B
            (Path(tmpdir) / "a.yaml").write_text("""
imports:
  - file: b.yaml
    as: b

tasks:
  task-a:
    cmd: echo "a"
""")

            # B imports C
            (Path(tmpdir) / "b.yaml").write_text("""
imports:
  - file: c.yaml
    as: c

tasks:
  task-b:
    cmd: echo "b"
""")

            # C imports A (creates cycle)
            (Path(tmpdir) / "c.yaml").write_text("""
imports:
  - file: a.yaml
    as: a

tasks:
  task-c:
    cmd: echo "c"
""")

            recipe_path = Path(tmpdir) / "a.yaml"
            with self.assertRaises(CircularImportError) as cm:
                parse_recipe(recipe_path)

            error_msg = str(cm.exception)
            self.assertIn("Circular import detected", error_msg)
            # Should show all three files in the chain
            self.assertIn("a.yaml", error_msg)
            self.assertIn("b.yaml", error_msg)
            self.assertIn("c.yaml", error_msg)

    def test_import_path_resolution_file_relative(self):
        """
        Test imports are resolved relative to importing file, not project root.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            # Create directory structure
            common_dir = project_root / "common"
            shared_dir = project_root / "shared"
            common_dir.mkdir()
            shared_dir.mkdir()

            # shared/utils.yaml
            (shared_dir / "utils.yaml").write_text("""
tasks:
  utility:
    cmd: echo "utility task"
""")

            # common/base.yaml imports ../shared/utils.yaml (relative to common/)
            (common_dir / "base.yaml").write_text("""
imports:
  - file: ../shared/utils.yaml
    as: utils

tasks:
  base-task:
    deps: [utils.utility]
    cmd: echo "base"
""")

            # Main recipe imports common/base.yaml
            recipe_path = project_root / "tasktree.yaml"
            recipe_path.write_text("""
imports:
  - file: common/base.yaml
    as: common

tasks:
  main:
    deps: [common.base-task]
    cmd: echo "main"
""")

            recipe = parse_recipe(recipe_path)

            # Should have all tasks with proper namespacing
            self.assertIn("common.utils.utility", recipe.tasks)
            self.assertIn("common.base-task", recipe.tasks)
            self.assertIn("main", recipe.tasks)

            # Verify dependency chain
            main_task = recipe.tasks["main"]
            self.assertEqual(main_task.deps, ["common.base-task"])

            base_task = recipe.tasks["common.base-task"]
            self.assertEqual(base_task.deps, ["common.utils.utility"])

    def test_nested_import_file_not_found(self):
        """
        Test clear error when nested import file doesn't exist.
        """
        with TemporaryDirectory() as tmpdir:
            # common.yaml tries to import a file that doesn't exist
            (Path(tmpdir) / "common.yaml").write_text("""
imports:
  - file: nonexistent.yaml
    as: missing

tasks:
  task:
    cmd: echo "test"
""")

            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
imports:
  - file: common.yaml
    as: common
""")

            with self.assertRaises(FileNotFoundError) as cm:
                parse_recipe(recipe_path)

            self.assertIn("Import file not found", str(cm.exception))

    def test_parameterized_deps_in_namespaced_import(self):
        """
        Test that parameterized dependencies in namespaced imports are correctly rewritten.

        This test was added alongside fixing a bug at line 1952 where `task_name` was checked
        instead of `t_name`. While the bug was benign (task_name can never contain dots due to
        validation at line 1911), this test ensures the dependency rewriting logic is correct
        for parameterized dependencies in nested imports.

        This test verifies that when deploy.yaml imports base.yaml locally and references
        a task from that import with parameters, the dependency is correctly rewritten with
        both namespace prefixes.
        """
        with TemporaryDirectory() as tmpdir:
            # Create base file with a task that has args
            base_path = Path(tmpdir) / "base.yaml"
            base_path.write_text("""
tasks:
  build:
    args:
      - target: { type: str, default: debug }
    cmd: cargo build --{{ arg.target }}
""")

            # Create deploy file that imports base and depends on it with args
            deploy_path = Path(tmpdir) / "deploy.yaml"
            deploy_path.write_text("""
imports:
  - file: base.yaml
    as: base

tasks:
  deploy-app:
    deps:
      - base.build(target=release)
    cmd: rsync -av target/release/ server:/app/
""")

            # Main recipe imports deploy (which in turn imports base)
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
imports:
  - file: deploy.yaml
    as: deploy
""")

            recipe = parse_recipe(recipe_path)

            # The parameterized dependency should be rewritten with both namespaces
            deploy_task = recipe.tasks["deploy.deploy-app"]

            # The dependency should be rewritten as "deploy.base.build(target=release)"
            # This is a string (not dict) because parameterized deps stay as strings until graph resolution
            self.assertEqual(len(deploy_task.deps), 1)
            dep = deploy_task.deps[0]

            # Should be prefixed with the deploy namespace since "base" is a local import within deploy.yaml
            self.assertEqual(dep, "deploy.base.build(target=release)")

    def test_import_extracts_runners_with_namespace(self):
        """Test that runners from imported files are namespaced."""
        with TemporaryDirectory() as tmpdir:
            # Create imported file with a runner and a pinned task using it
            # Only pinned task runners are imported (Step 3.1)
            (Path(tmpdir) / "build.yaml").write_text(
                "runners:\n"
                "  shell:\n"
                "    interpreter:\n      cmd: bash\n"
                "tasks:\n"
                "  compile:\n"
                "    cmd: gcc main.c\n"
                "    runner: shell\n"
                "    pin_runner: true\n"
            )

            # Create main recipe that imports the file
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text(
                "imports:\n"
                "  - file: build.yaml\n"
                "    as: build\n"
                "tasks:\n"
                "  all:\n"
                "    deps: [build.compile]\n"
                "    cmd: echo done\n"
            )

            recipe = parse_recipe(recipe_path)

            # Runner should be namespaced as build.shell
            self.assertIn("build.shell", recipe.runners)
            self.assertEqual(recipe.runners["build.shell"].name, "build.shell")
            self.assertEqual(recipe.runners["build.shell"].interpreter.cmd, "bash")

    def test_import_rewrites_runner_with_namespace(self):
        """Test that runner in imported tasks is rewritten with namespace prefix."""
        with TemporaryDirectory() as tmpdir:
            # Create imported file with a runner and a task using it
            (Path(tmpdir) / "build.yaml").write_text(
                "runners:\n"
                "  shell:\n"
                "    interpreter:\n      cmd: bash\n"
                "tasks:\n"
                "  compile:\n"
                "    runner: shell\n"
                "    pin_runner: true\n"
                "    cmd: gcc main.c\n"
            )

            # Create main recipe that imports the file
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text(
                "imports:\n"
                "  - file: build.yaml\n"
                "    as: build\n"
                "tasks:\n"
                "  all:\n"
                "    deps: [build.compile]\n"
                "    cmd: echo done\n"
            )

            recipe = parse_recipe(recipe_path)

            # Task's runner should be rewritten to build.shell
            task = recipe.tasks["build.compile"]
            self.assertEqual(task.runner, "build.shell")

    def test_import_extracts_variables_with_namespace(self):
        """Test that variables from imported files are namespaced."""
        with TemporaryDirectory() as tmpdir:
            # Create imported file with a variable
            (Path(tmpdir) / "build.yaml").write_text(
                "variables:\n"
                "  compiler: gcc\n"
                "tasks:\n"
                "  compile:\n"
                "    cmd: echo hello\n"
            )

            # Create main recipe that imports the file
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text(
                "imports:\n"
                "  - file: build.yaml\n"
                "    as: build\n"
                "tasks:\n"
                "  all:\n"
                "    deps: [build.compile]\n"
                "    cmd: echo done\n"
            )

            recipe = parse_recipe(recipe_path)

            # Variable should be namespaced as build.compiler
            self.assertIn("build.compiler", recipe.raw_variables)
            self.assertEqual(recipe.raw_variables["build.compiler"], "gcc")

    def test_import_rewrites_variable_references_in_variable_values(self):
        """Test that {{ var.* }} references within variable values are rewritten."""
        with TemporaryDirectory() as tmpdir:
            # Create imported file with chained variables
            (Path(tmpdir) / "build.yaml").write_text(
                "variables:\n"
                "  base: /usr/local\n"
                '  path: "{{ var.base }}/bin"\n'
                "tasks:\n"
                "  compile:\n"
                "    cmd: echo hello\n"
            )

            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text(
                "imports:\n"
                "  - file: build.yaml\n"
                "    as: build\n"
                "tasks:\n"
                "  all:\n"
                "    deps: [build.compile]\n"
                "    cmd: echo done\n"
            )

            recipe = parse_recipe(recipe_path)

            # Chained reference should be rewritten
            self.assertIn("build.path", recipe.raw_variables)
            self.assertIn("var.build.base", recipe.raw_variables["build.path"])

    def test_import_rewrites_variable_references_in_task_fields(self):
        """Test that {{ var.* }} references in imported task fields are rewritten and resolved."""
        with TemporaryDirectory() as tmpdir:
            # Create imported file with a task using variable references
            (Path(tmpdir) / "build.yaml").write_text(
                "variables:\n"
                "  compiler: gcc\n"
                "  src_dir: src\n"
                "tasks:\n"
                "  compile:\n"
                "    cmd: echo {{ var.compiler }}\n"
                "    desc: Build with {{ var.compiler }}\n"
                "    working_dir: '{{ var.src_dir }}'\n"
                "    inputs:\n"
                "      - '{{ var.src_dir }}/*.c'\n"
                "    outputs:\n"
                "      - '{{ var.src_dir }}/out.o'\n"
            )

            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text(
                "imports:\n"
                "  - file: build.yaml\n"
                "    as: build\n"
                "tasks:\n"
                "  all:\n"
                "    deps: [build.compile]\n"
                "    cmd: echo done\n"
            )

            recipe = parse_recipe(recipe_path)

            # Variables are rewritten to namespaced names. A description is
            # resolved here, since --list prints it with nothing running;
            # the command, working directory and patterns keep their
            # templates and are rendered at the point each is used (slice
            # 10d), so what the rewrite guarantees is the name they carry.
            task = recipe.tasks["build.compile"]
            self.assertEqual(task.desc, "Build with gcc")
            self.assertEqual(task.cmd, "echo {{ var.build.compiler }}")
            self.assertEqual(task.working_dir, "{{ var.build.src_dir }}")
            self.assertEqual(task.inputs[0], "{{ var.build.src_dir }}/*.c")
            self.assertEqual(task.outputs[0], "{{ var.build.src_dir }}/out.o")
            self.assertEqual(recipe.evaluated_variables["build.compiler"], "gcc")
            self.assertEqual(recipe.evaluated_variables["build.src_dir"], "src")

    def test_import_rewrites_variable_references_in_runner_fields(self):
        """Test that {{ var.* }} references in imported runner fields are rewritten and resolved."""
        with TemporaryDirectory() as tmpdir:
            # Create imported file with a runner using variable references
            (Path(tmpdir) / "build.yaml").write_text(
                "variables:\n"
                "  setup_cmd: set -e\n"
                "runners:\n"
                "  shell:\n"
                "    interpreter:\n"
                "      cmd: bash\n"
                "      preamble: '{{ var.setup_cmd }}'\n"
                "tasks:\n"
                "  compile:\n"
                "    runner: shell\n"
                "    pin_runner: true\n"
                "    cmd: echo hello\n"
            )

            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text(
                "imports:\n"
                "  - file: build.yaml\n"
                "    as: build\n"
                "tasks:\n"
                "  all:\n"
                "    deps: [build.compile]\n"
                "    cmd: echo done\n"
            )

            recipe = parse_recipe(recipe_path)

            # The variable reference was rewritten to build.setup_cmd and resolved
            runner = recipe.runners["build.shell"]
            self.assertEqual(
                runner_field_when_used(recipe, runner.interpreter.preamble), "set -e"
            )

    def test_only_pinned_runner_imported(self):
        """Test that only runners from pinned tasks are imported."""
        with TemporaryDirectory() as tmpdir:
            # Create imported file with 2 runners
            # Only runner_a is used by a pinned task
            (Path(tmpdir) / "build.yaml").write_text(
                "runners:\n"
                "  runner_a:\n"
                "    interpreter:\n      cmd: sh\n"
                "  runner_b:\n"
                "    interpreter:\n      cmd: bash\n"
                "tasks:\n"
                "  task1:\n"
                "    runner: runner_a\n"
                "    pin_runner: true\n"
                "    cmd: echo task1\n"
                "  task2:\n"
                "    cmd: echo task2\n"
            )

            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text(
                "imports:\n"
                "  - file: build.yaml\n"
                "    as: build\n"
                "tasks:\n"
                "  all:\n"
                "    deps: [build.task1]\n"
                "    cmd: echo done\n"
            )

            recipe = parse_recipe(recipe_path)

            # runner_a should be imported (used by pinned task)
            self.assertIn("build.runner_a", recipe.runners)

            # runner_b should NOT be imported (not used by pinned task)
            self.assertNotIn("build.runner_b", recipe.runners)

    def test_nested_import_runner_namespacing(self):
        """Test that runners are correctly namespaced through multiple import levels."""
        with TemporaryDirectory() as tmpdir:
            # Create deepest file with a runner
            (Path(tmpdir) / "common.yaml").write_text(
                "runners:\n"
                "  shell:\n"
                "    interpreter:\n      cmd: sh\n"
                "tasks:\n"
                "  util:\n"
                "    cmd: echo common\n"
                "    runner: shell\n"
                "    pin_runner: true\n"
            )

            # Create middle file that imports common
            (Path(tmpdir) / "build.yaml").write_text(
                "imports:\n"
                "  - file: common.yaml\n"
                "    as: common\n"
                "tasks:\n"
                "  compile:\n"
                "    deps: [common.util]\n"
                "    cmd: gcc main.c\n"
            )

            # Create root file that imports build
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text(
                "imports:\n"
                "  - file: build.yaml\n"
                "    as: build\n"
                "tasks:\n"
                "  all:\n"
                "    deps: [build.compile]\n"
                "    cmd: echo done\n"
            )

            recipe = parse_recipe(recipe_path)

            # Runner should be namespaced with full chain: build.common.shell
            self.assertIn("build.common.shell", recipe.runners)
            self.assertEqual(recipe.runners["build.common.shell"].name, "build.common.shell")

            # Task should reference the fully namespaced runner
            task = recipe.tasks["build.common.util"]
            self.assertEqual(task.runner, "build.common.shell")

    def test_pinned_task_without_runner_field(self):
        """Test that pinned task without runner field doesn't cause errors."""
        with TemporaryDirectory() as tmpdir:
            # Create imported file with pinned task but no runner
            (Path(tmpdir) / "build.yaml").write_text(
                "runners:\n"
                "  shell:\n"
                "    interpreter:\n      cmd: bash\n"
                "tasks:\n"
                "  task1:\n"
                "    cmd: echo test\n"
                "    pin_runner: true\n"  # Pinned but no run_in
            )

            # Create main recipe
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text(
                "imports:\n"
                "  - file: build.yaml\n"
                "    as: build\n"
                "tasks:\n"
                "  all:\n"
                "    deps: [build.task1]\n"
                "    cmd: echo done\n"
            )

            # Should parse without errors
            recipe = parse_recipe(recipe_path)

            # Task should exist and have no runner
            self.assertIn("build.task1", recipe.tasks)
            self.assertEqual(recipe.tasks["build.task1"].runner, "")

            # No runners should be imported since task has no runner
            self.assertEqual(len([k for k in recipe.runners.keys() if k.startswith("build.")]), 0)


class TestParseMultilineCommands(unittest.TestCase):
    """
    Test parsing of different YAML multi-line command formats.
    """

    def test_parse_single_line_command(self):
        """
        Test parsing a single-line command (cmd: <string>).
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  build:
    cmd: echo "single line"
""")

            recipe = parse_recipe(recipe_path)
            task = recipe.tasks["build"]
            self.assertEqual(task.cmd, 'echo "single line"')

    def test_parse_literal_block_scalar(self):
        """
        Test parsing literal block scalar (cmd: |) which preserves newlines.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  build:
    cmd: |
      echo "line 1"
      echo "line 2"
      echo "line 3"
""")

            recipe = parse_recipe(recipe_path)
            task = recipe.tasks["build"]
            # Literal block scalar preserves newlines
            expected = 'echo "line 1"\necho "line 2"\necho "line 3"\n'
            self.assertEqual(task.cmd, expected)

    def test_parse_folded_block_scalar(self):
        """
        Test parsing folded block scalar (cmd: >) which folds newlines into spaces.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  build:
    cmd: >
      echo "this is a very long command"
      "that spans multiple lines"
      "but becomes a single line"
""")

            recipe = parse_recipe(recipe_path)
            task = recipe.tasks["build"]
            # Folded block scalar converts newlines to spaces
            expected = 'echo "this is a very long command" "that spans multiple lines" "but becomes a single line"\n'
            self.assertEqual(task.cmd, expected)

    def test_parse_literal_block_with_shell_commands(self):
        """
        Test parsing literal block with actual shell commands.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  clean:
    cmd: |
      rm -rf dist/
      rm -rf build/
      find . -name __pycache__ -exec rm -rf {} +
""")

            recipe = parse_recipe(recipe_path)
            task = recipe.tasks["clean"]
            # Should preserve each command on its own line
            self.assertIn("rm -rf dist/", task.cmd)
            self.assertIn("rm -rf build/", task.cmd)
            self.assertIn("find . -name __pycache__", task.cmd)
            # Verify newlines are preserved
            lines = task.cmd.strip().split("\n")
            self.assertEqual(len(lines), 3)

    def test_parse_literal_block_with_variables(self):
        """
        Test parsing literal block that uses shell variables.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  deploy:
    cmd: |
      VERSION=$(cat version.txt)
      echo "Deploying version $VERSION"
""")

            recipe = parse_recipe(recipe_path)
            task = recipe.tasks["deploy"]
            # Should preserve the multi-line shell script
            self.assertIn("VERSION=$(cat version.txt)", task.cmd)
            self.assertIn('echo "Deploying version $VERSION"', task.cmd)

    def test_parse_literal_block_strip_final_newlines(self):
        """
        Test that literal block scalar (|-) strips final newlines.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  build:
    cmd: |-
      echo "line 1"
      echo "line 2"
""")

            recipe = parse_recipe(recipe_path)
            task = recipe.tasks["build"]
            # |- strips the final newline
            expected = 'echo "line 1"\necho "line 2"'
            self.assertEqual(task.cmd, expected)


class TestParserErrors(unittest.TestCase):
    """
    Tests for parser error conditions.
    """

    def test_parse_invalid_yaml_syntax(self):
        """
        Test yaml.YAMLError is raised for invalid YAML.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            # Create a file with invalid YAML syntax
            recipe_path.write_text("""
tasks:
  build:
    cmd: echo "test"
    deps: [invalid
""")

            with self.assertRaises(yaml.YAMLError):
                parse_recipe(recipe_path)

    def test_parse_task_not_dictionary(self):
        """
        Test ValueError when task is not a dict.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            # Task defined as a string instead of a dictionary
            recipe_path.write_text("""
tasks:
  build: echo "this should be a dict"
""")

            with self.assertRaises(ValueError) as cm:
                parse_recipe(recipe_path)
            self.assertIn("tasks.build", str(cm.exception))
            self.assertIn("not of type 'object'", str(cm.exception))

    def test_parse_task_missing_cmd(self):
        """
        Test ValueError when task has no 'cmd' field.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            # Task defined without required 'cmd' field
            recipe_path.write_text("""
tasks:
  build:
    desc: Build task
    outputs: [output.txt]
""")

            with self.assertRaises(ValueError) as cm:
                parse_recipe(recipe_path)
            self.assertIn("tasks.build", str(cm.exception))
            self.assertIn("cmd", str(cm.exception))

    def test_task_name_cannot_contain_dots(self):
        """
        Test ValueError when task name contains dots.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  build.release:
    cmd: echo "build release"
""")

            with self.assertRaises(ValueError) as cm:
                parse_recipe(recipe_path)
            self.assertIn("must not contain dots", str(cm.exception))
            self.assertIn("build.release", str(cm.exception))


class TestFindRecipeFile(unittest.TestCase):
    """
    Tests for find_recipe_file() function.
    """

    def test_find_recipe_file_current_dir_tasktree(self):
        """
        Test finds tasktree.yaml in current directory.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir).resolve()
            recipe_path = project_root / "tasktree.yaml"
            recipe_path.write_text("tasks:\n  build:\n    cmd: echo test")

            result = find_recipe_file(project_root)
            self.assertEqual(result, recipe_path)

    def test_find_recipe_file_current_dir_tt(self):
        """
        Test finds tt.yaml in current directory.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir).resolve()
            recipe_path = project_root / "tt.yaml"
            recipe_path.write_text("tasks:\n  build:\n    cmd: echo test")

            result = find_recipe_file(project_root)
            self.assertEqual(result, recipe_path)

    def test_find_recipe_file_parent_directory(self):
        """
        Test searches parent directories.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir).resolve()
            recipe_path = project_root / "tasktree.yaml"
            recipe_path.write_text("tasks:\n  build:\n    cmd: echo test")

            # Create subdirectory
            subdir = project_root / "src" / "nested"
            subdir.mkdir(parents=True)

            # Search from subdirectory should find parent recipe
            result = find_recipe_file(subdir)
            self.assertEqual(result, recipe_path)

    def test_find_recipe_file_not_found(self):
        """
        Test returns None when no recipe at root.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)

            result = find_recipe_file(project_root)
            self.assertIsNone(result)

    def test_find_recipe_file_multiple_files_raises_error(self):
        """
        Test raises error when multiple recipe files found.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir).resolve()
            tasktree_path = project_root / "tasktree.yaml"
            tt_path = project_root / "tt.yaml"

            # Create both files
            tasktree_path.write_text("tasks:\n  build:\n    cmd: echo from tasktree")
            tt_path.write_text("tasks:\n  build:\n    cmd: echo from tt")

            # Should raise ValueError with helpful message
            with self.assertRaises(ValueError) as cm:
                find_recipe_file(project_root)

            error_msg = str(cm.exception)
            self.assertIn("Multiple recipe files found", error_msg)
            self.assertIn("tasktree.yaml", error_msg)
            self.assertIn("tt.yaml", error_msg)
            self.assertIn("--tasks", error_msg)

    def test_find_recipe_file_yml_extension(self):
        """
        Test finds tasktree.yml (with .yml extension).
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir).resolve()
            recipe_path = project_root / "tasktree.yml"
            recipe_path.write_text("tasks:\n  build:\n    cmd: echo test")

            result = find_recipe_file(project_root)
            self.assertEqual(result, recipe_path)

    def test_find_recipe_file_tasks_extension(self):
        """
        Test finds *.tasks files.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir).resolve()
            recipe_path = project_root / "build.tasks"
            recipe_path.write_text("tasks:\n  build:\n    cmd: echo test")

            result = find_recipe_file(project_root)
            self.assertEqual(result, recipe_path)

    def test_find_recipe_file_multiple_tasks_files_raises_error(self):
        """
        Test raises error when multiple *.tasks files found.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir).resolve()
            build_tasks = project_root / "build.tasks"
            test_tasks = project_root / "test.tasks"

            build_tasks.write_text("tasks:\n  build:\n    cmd: echo build")
            test_tasks.write_text("tasks:\n  test:\n    cmd: echo test")

            # Should raise ValueError
            with self.assertRaises(ValueError) as cm:
                find_recipe_file(project_root)

            error_msg = str(cm.exception)
            self.assertIn("Multiple recipe files found", error_msg)
            self.assertIn("--tasks", error_msg)

    def test_find_recipe_file_prefers_standard_over_tasks(self):
        """
        Test that standard recipe files are preferred over *.tasks files.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir).resolve()
            standard_file = project_root / "tasktree.yaml"
            tasks_file = project_root / "build.tasks"

            # Create both files
            standard_file.write_text("tasks:\n  main:\n    cmd: echo from standard")
            tasks_file.write_text("tasks:\n  build:\n    cmd: echo from tasks")

            # Should prefer standard file
            result = find_recipe_file(project_root)
            self.assertEqual(result, standard_file)

    def test_find_recipe_file_uses_tasks_when_no_standard(self):
        """
        Test that *.tasks files are used when no standard files exist.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir).resolve()
            tasks_file = project_root / "build.tasks"

            # Create only *.tasks file
            tasks_file.write_text("tasks:\n  build:\n    cmd: echo test")

            # Should find and use the *.tasks file
            result = find_recipe_file(project_root)
            self.assertEqual(result, tasks_file)

    def test_find_recipe_file_standard_precedence_order(self):
        """
        Test that tasktree.yaml is preferred over tt.yaml.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir).resolve()
            tasktree_file = project_root / "tasktree.yaml"
            tt_file = project_root / "tt.yaml"

            # Create both standard files
            tasktree_file.write_text("tasks:\n  from_tasktree:\n    cmd: echo tasktree")
            tt_file.write_text("tasks:\n  from_tt:\n    cmd: echo tt")

            # Both exist, so should raise error about multiple files
            with self.assertRaises(ValueError) as cm:
                find_recipe_file(project_root)

            error_msg = str(cm.exception)
            self.assertIn("Multiple recipe files found", error_msg)

    def test_find_recipe_file_no_error_with_standard_and_tasks(self):
        """
        Test no error when both standard file and *.tasks file exist.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir).resolve()
            standard_file = project_root / "tasktree.yaml"
            tasks_file1 = project_root / "build.tasks"
            tasks_file2 = project_root / "deploy.tasks"

            # Create standard file and multiple *.tasks files
            standard_file.write_text("tasks:\n  main:\n    cmd: echo main")
            tasks_file1.write_text("tasks:\n  build:\n    cmd: echo build")
            tasks_file2.write_text("tasks:\n  deploy:\n    cmd: echo deploy")

            # Should use standard file without error (*.tasks files are imports)
            result = find_recipe_file(project_root)
            self.assertEqual(result, standard_file)


class TestEnvironmentParsing(unittest.TestCase):
    """
    Test parsing of environments section.
    """

    def test_parse_environments_section(self):
        """
        Test parsing environments from YAML.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            recipe_path = project_root / "tasktree.yaml"

            recipe_path.write_text("""
runners:
  default: bash-strict
  bash-strict:
    interpreter:
      cmd: bash
      preamble: set -euo pipefail

  python:
    interpreter:
      cmd: python3

tasks:
  test:
    cmd: echo test
""")

            recipe = parse_recipe(recipe_path)

            # Check environments were parsed
            self.assertEqual(len(recipe.runners), 2)
            self.assertIn("bash-strict", recipe.runners)
            self.assertIn("python", recipe.runners)

            # Check default environment
            self.assertEqual(recipe.default_runner, "bash-strict")

            # Check bash-strict environment
            bash_env = recipe.runners["bash-strict"]
            self.assertEqual(bash_env.name, "bash-strict")
            self.assertEqual(bash_env.interpreter.cmd, "bash")
            self.assertIn("set -euo pipefail", bash_env.interpreter.preamble)

            # Check python environment
            py_env = recipe.runners["python"]
            self.assertEqual(py_env.name, "python")
            self.assertEqual(py_env.interpreter.cmd, "python3")

    def test_parse_recipe_without_environments(self):
        """
        Test parsing recipe without environments section.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            recipe_path = project_root / "tasktree.yaml"

            recipe_path.write_text("""
tasks:
  test:
    cmd: echo test
""")

            recipe = parse_recipe(recipe_path)

            # Should have no environments
            self.assertEqual(len(recipe.runners), 0)
            self.assertEqual(recipe.default_runner, "")

    def test_environment_without_interpreter_is_allowed(self):
        """
        A runner with neither interpreter nor dockerfile is valid; it uses the
        session default interpreter at execution time.
        """
        with TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            recipe_path = project_root / "tasktree.yaml"

            recipe_path.write_text("""
runners:
  bare-env: {}

tasks:
  test:
    cmd: echo test
""")

            recipe = parse_recipe(recipe_path)
            self.assertIsNone(recipe.get_runner("bare-env").interpreter)


class TestTaskPruning(unittest.TestCase):
    """
    parse_recipe(prune_unreachable=True) prunes to the invoked task's
    reachable set before Task construction.
    """

    RECIPE = """
tasks:
  top:
    deps: [mid]
    cmd: echo top
  mid:
    cmd: echo mid
  stray:
    cmd: echo stray
"""

    def parse(self, **kwargs):
        recipe_path = self.root / "tasktree.yaml"
        recipe_path.write_text(self.RECIPE)
        return parse_recipe(recipe_path, **kwargs)

    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_pruning_keeps_only_reachable_tasks(self):
        recipe = self.parse(root_task="top", prune_unreachable=True)
        self.assertEqual(set(recipe.tasks), {"top", "mid"})

    def test_defined_task_names_still_cover_pruned_tasks(self):
        recipe = self.parse(root_task="top", prune_unreachable=True)
        self.assertEqual(
            recipe.defined_task_names, frozenset({"top", "mid", "stray"})
        )

    def test_missing_root_task_skips_pruning(self):
        recipe = self.parse(root_task="no-such-task", prune_unreachable=True)
        self.assertEqual(set(recipe.tasks), {"top", "mid", "stray"})

    def test_root_task_without_flag_does_not_prune(self):
        recipe = self.parse(root_task="top")
        self.assertEqual(set(recipe.tasks), {"top", "mid", "stray"})


class TestTasksFieldValidation(unittest.TestCase):
    """
    Tests for validating that tasks must be under 'tasks:' key.
    """

    def test_missing_tasks_key_with_task_definitions(self):
        """
        Test that root-level task definitions raise an error.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
build:
  cmd: cargo build

test:
  cmd: cargo test
""")

            with self.assertRaises(ValueError) as cm:
                parse_recipe(recipe_path)

            error_msg = str(cm.exception)
            self.assertIn(
                "Task definitions must be under a top-level 'tasks:' key", error_msg
            )
            self.assertIn("build", error_msg)
            self.assertIn("test", error_msg)
            self.assertIn("Did you mean:", error_msg)

    def test_invalid_top_level_keys(self):
        """
        Test that unknown top-level keys raise an error.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
custom_section:
  foo: bar

another_unknown:
  baz: qux

tasks:
  build:
    cmd: echo build
""")

            with self.assertRaises(ValueError) as cm:
                parse_recipe(recipe_path)

            error_msg = str(cm.exception)
            self.assertIn("Unknown top-level keys", error_msg)
            self.assertIn("custom_section", error_msg)
            self.assertIn("another_unknown", error_msg)
            self.assertIn("Valid top-level keys are", error_msg)

    def test_empty_file_is_valid(self):
        """
        Test that an empty YAML file is valid (no tasks defined).
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("")

            recipe = parse_recipe(recipe_path)

            self.assertEqual(len(recipe.tasks), 0)

    def test_only_import_no_tasks(self):
        """
        Test that a file with only imports is valid.
        """
        with TemporaryDirectory() as tmpdir:
            # Create a base file with tasks
            base_path = Path(tmpdir) / "base.yaml"
            base_path.write_text("""
tasks:
  setup:
    cmd: echo setup
""")

            # Create main file with only import
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
imports:
  - file: base.yaml
    as: base
""")

            recipe = parse_recipe(recipe_path)

            # Should have the imported task
            self.assertIn("base.setup", recipe.tasks)

    def test_only_environments_no_tasks(self):
        """
        Test that a file with only environments is valid.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
runners:
  bash-strict:
    interpreter:
      cmd: bash
""")

            recipe = parse_recipe(recipe_path)

            self.assertEqual(len(recipe.tasks), 0)
            self.assertIn("bash-strict", recipe.runners)

    def test_task_named_tasks_is_allowed(self):
        """
        Test that a task named 'tasks' is allowed under tasks: key.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  tasks:
    desc: A task named tasks
    cmd: echo "I am a task named tasks"

  build:
    cmd: cargo build
""")

            recipe = parse_recipe(recipe_path)

            self.assertIn("tasks", recipe.tasks)
            self.assertIn("build", recipe.tasks)
            self.assertEqual(recipe.tasks["tasks"].desc, "A task named tasks")

    def test_empty_tasks_section_is_valid(self):
        """
        Test that tasks: {} or tasks: with no value is valid.
        """
        with TemporaryDirectory() as tmpdir:
            # Test with empty dict
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks: {}
""")

            recipe = parse_recipe(recipe_path)
            self.assertEqual(len(recipe.tasks), 0)

            # Test with null value
            recipe_path.write_text("""
tasks:
""")

            recipe = parse_recipe(recipe_path)
            self.assertEqual(len(recipe.tasks), 0)


class TestArgsValidation(unittest.TestCase):
    """
    Tests for validating task args must be a list, not a dict.
    """

    def test_args_dict_syntax_raises_error(self):
        """
        Test that dictionary syntax for args raises a helpful error.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  foo:
    args:
      x: {}
      y: { type: int, default: 10 }
    cmd: echo x = {{ arg.x }}, y = {{ arg.y }}
""")

            with self.assertRaises(ValueError) as cm:
                parse_recipe(recipe_path)

            error_msg = str(cm.exception)
            self.assertIn("tasks.foo.args", error_msg)
            self.assertIn("not of type 'array'", error_msg)
            self.assertIn("Arguments are a list", error_msg)
            # Shows the list form, using the first key as the example
            self.assertIn("- x:", error_msg)

    def test_args_list_syntax_is_valid(self):
        """
        Test that list syntax for args works correctly.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  foo:
    args:
      - x
      - y: { type: int, default: 10 }
    cmd: echo x = {{ arg.x }}, y = {{ arg.y }}
""")

            # Should parse without error
            recipe = parse_recipe(recipe_path)

            # Verify the task was parsed correctly
            self.assertIn("foo", recipe.tasks)
            task = recipe.tasks["foo"]
            self.assertEqual(len(task.args), 2)

    def test_args_empty_dict_raises_error(self):
        """
        Test that even an empty dict for args raises an error.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  foo:
    args: {}
    cmd: echo hello
""")

            with self.assertRaises(ValueError) as cm:
                parse_recipe(recipe_path)

            error_msg = str(cm.exception)
            self.assertIn("tasks.foo.args", error_msg)
            self.assertIn("Arguments are a list", error_msg)


class TestVariablesParsing(unittest.TestCase):
    """
    Test parsing of variables section with environment variable support.
    """

    def test_parse_env_variable_basic(self):
        """
        Test basic environment variable reference.
        """
        with TemporaryDirectory() as tmpdir:
            # Set environment variable
            os.environ["TEST_VAR"] = "test_value"
            try:
                recipe_path = Path(tmpdir) / "tasktree.yaml"
                recipe_path.write_text("""
variables:
  my_var: { env: TEST_VAR }

tasks:
  test:
    cmd: echo "{{ var.my_var }}"
""")

                recipe = parse_recipe(recipe_path)

                # Check variable was resolved
                self.assertEqual(recipe.variables["my_var"], "test_value")
            finally:
                del os.environ["TEST_VAR"]

    def test_parse_env_variable_not_set(self):
        """
        Test error when environment variable is not set.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
variables:
  my_var: { env: UNDEFINED_ENV_VAR }

tasks:
  test:
    cmd: echo test
""")

            with self.assertRaises(ValueError) as cm:
                parse_recipe(recipe_path)

            error_msg = str(cm.exception)
            self.assertIn("UNDEFINED_ENV_VAR", error_msg)
            self.assertIn("not set", error_msg)
            self.assertIn("Hint:", error_msg)

    def test_parse_env_variable_in_variable_expansion(self):
        """
        Test env variable used in other variable definitions.
        """
        with TemporaryDirectory() as tmpdir:
            os.environ["BASE_URL"] = "https://api.example.com"
            try:
                recipe_path = Path(tmpdir) / "tasktree.yaml"
                recipe_path.write_text("""
variables:
  base: { env: BASE_URL }
  users: "{{ var.base }}/users"
  posts: "{{ var.base }}/posts"

tasks:
  test:
    cmd: echo test
""")

                recipe = parse_recipe(recipe_path)

                self.assertEqual(recipe.variables["base"], "https://api.example.com")
                self.assertEqual(
                    recipe.variables["users"], "https://api.example.com/users"
                )
                self.assertEqual(
                    recipe.variables["posts"], "https://api.example.com/posts"
                )
            finally:
                del os.environ["BASE_URL"]

    def test_parse_env_variable_always_string(self):
        """
        Test env variable values are always strings.
        """
        with TemporaryDirectory() as tmpdir:
            os.environ["PORT"] = "8080"
            try:
                recipe_path = Path(tmpdir) / "tasktree.yaml"
                recipe_path.write_text("""
variables:
  port: { env: PORT }

tasks:
  test:
    cmd: echo "{{ var.port }}"
""")

                recipe = parse_recipe(recipe_path)

                # Should be string "8080", not int 8080
                self.assertEqual(recipe.variables["port"], "8080")
                self.assertIsInstance(recipe.variables["port"], str)
            finally:
                del os.environ["PORT"]

    def test_parse_env_variable_invalid_syntax_extra_keys(self):
        """
        Test error for { env: VAR, other: value } syntax.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
variables:
  my_var: { env: TEST_VAR, foo: "bar" }

tasks:
  test:
    cmd: echo test
""")

            with self.assertRaises(ValueError) as cm:
                parse_recipe(recipe_path)

            error_msg = str(cm.exception)
            self.assertIn("variables.my_var", error_msg)
            self.assertIn("foo", error_msg)

    def test_parse_env_variable_invalid_name_empty(self):
        """
        Test error for { env: } with empty value.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
variables:
  my_var: { env: }

tasks:
  test:
    cmd: echo test
""")

            with self.assertRaises(ValueError) as cm:
                parse_recipe(recipe_path)

            error_msg = str(cm.exception)
            self.assertIn("variables.my_var.env", error_msg)

    def test_parse_env_variable_invalid_name_format(self):
        """
        Test error for invalid env var name format.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
variables:
  my_var: { env: "INVALID NAME" }

tasks:
  test:
    cmd: echo test
""")

            with self.assertRaises(ValueError) as cm:
                parse_recipe(recipe_path)

            error_msg = str(cm.exception)
            self.assertIn("variables.my_var.env", error_msg)
            self.assertIn("INVALID NAME", error_msg)

    def test_parse_multiple_env_variables(self):
        """
        Test multiple environment variables in same recipe.
        """
        with TemporaryDirectory() as tmpdir:
            os.environ["API_KEY"] = "secret123"
            os.environ["DB_HOST"] = "localhost"
            try:
                recipe_path = Path(tmpdir) / "tasktree.yaml"
                recipe_path.write_text("""
variables:
  api_key: { env: API_KEY }
  db_host: { env: DB_HOST }
  connection: "{{ var.db_host }}:5432"

tasks:
  test:
    cmd: echo test
""")

                recipe = parse_recipe(recipe_path)

                self.assertEqual(recipe.variables["api_key"], "secret123")
                self.assertEqual(recipe.variables["db_host"], "localhost")
                self.assertEqual(recipe.variables["connection"], "localhost:5432")
            finally:
                del os.environ["API_KEY"]
                del os.environ["DB_HOST"]

    def test_parse_mixed_regular_and_env_variables(self):
        """
        Test mixing regular variables and env variables.
        """
        with TemporaryDirectory() as tmpdir:
            os.environ["REGION"] = "us-west-2"
            try:
                recipe_path = Path(tmpdir) / "tasktree.yaml"
                recipe_path.write_text("""
variables:
  app_name: "myapp"
  version: 1.0
  region: { env: REGION }
  deploy_target: "{{ var.app_name }}-{{ var.version }}-{{ var.region }}"

tasks:
  test:
    cmd: echo test
""")

                recipe = parse_recipe(recipe_path)

                self.assertEqual(recipe.variables["app_name"], "myapp")
                self.assertEqual(recipe.variables["version"], "1.0")
                self.assertEqual(recipe.variables["region"], "us-west-2")
                self.assertEqual(
                    recipe.variables["deploy_target"], "myapp-1.0-us-west-2"
                )
            finally:
                del os.environ["REGION"]


class TestVariableNameValidation(unittest.TestCase):
    """
    Test validation of variable names - dots are reserved for namespacing.
    """

    def test_variable_name_without_dots_allowed(self):
        """
        Test that variable names with valid characters are allowed.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
variables:
  my_var: "value1"
  VERSION: "value2"
  build-123: "value3"

tasks:
  test:
    cmd: echo test
""")

            recipe = parse_recipe(recipe_path)
            self.assertIn("my_var", recipe.variables)
            self.assertIn("VERSION", recipe.variables)
            self.assertIn("build-123", recipe.variables)

    def test_variable_name_with_unicode_allowed(self):
        """
        Test that variable names with Unicode characters (including emojis) are allowed.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
variables:
  🙏🤷💩: "emoji value"
  café: "accented value"
  変数: "japanese value"

tasks:
  test:
    cmd: echo test
""", encoding="utf-8")

            recipe = parse_recipe(recipe_path)
            self.assertIn("🙏🤷💩", recipe.variables)
            self.assertIn("café", recipe.variables)
            self.assertIn("変数", recipe.variables)


class TestRunnerNameValidation(unittest.TestCase):
    """
    Test validation of runner names - dots are reserved for namespacing.
    """

    def test_runner_name_without_dots_allowed(self):
        """
        Test that runner names with valid characters are allowed.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
runners:
  my-env:
    interpreter:
      cmd: bash
  docker_python:
    interpreter:
      cmd: sh
  ENV123:
    interpreter:
      cmd: zsh

tasks:
  test:
    cmd: echo test
""")

            recipe = parse_recipe(recipe_path)
            self.assertIn("my-env", recipe.runners)
            self.assertIn("docker_python", recipe.runners)
            self.assertIn("ENV123", recipe.runners)

    def test_runner_name_with_unicode_allowed(self):
        """
        Test that runner names with Unicode characters (including emojis) are allowed.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
runners:
  🚀:
    interpreter:
      cmd: bash
  環境:
    interpreter:
      cmd: sh

tasks:
  test:
    cmd: echo test
""", encoding="utf-8")

            recipe = parse_recipe(recipe_path)
            self.assertIn("🚀", recipe.runners)
            self.assertIn("環境", recipe.runners)

    def test_runner_name_with_dots_not_rejected_when_unused(self):
        """
        Dotted runner names are collected as errors but don't raise at parse time.
        Dots are reserved for namespacing imported runners.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
runners:
  bad.runner:
    interpreter:
      cmd: bash
  good_runner:
    interpreter:
      cmd: sh

tasks:
  test:
    runner: good_runner
    cmd: echo test
""")

            # Should NOT raise — bad.runner is unreachable from "test"
            recipe = parse_recipe(recipe_path, root_task="test")
            self.assertIn("bad.runner", recipe.runners)
            self.assertIn("good_runner", recipe.runners)

    def test_variable_name_with_dots_not_rejected_when_unused(self):
        """Dotted variable names are collected as errors but don't raise at parse time."""
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
variables:
  bad.var: hello
  good_var: world

tasks:
  test:
    cmd: echo {{ var.good_var }}
""")

            # Should NOT raise — bad.var is unreachable from "test"
            recipe = parse_recipe(recipe_path, root_task="test")
            self.assertIn("bad.var", recipe.raw_variables)
            self.assertIn("good_var", recipe.raw_variables)

    def test_variable_name_with_dots_rejected_when_reachable(self):
        """Dotted variable names raise ValueError when reachable from root task."""
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
variables:
  bad.var: hello

tasks:
  test:
    cmd: echo {{ var.bad.var }}
""")

            with self.assertRaises(ValueError) as cm:
                parse_recipe(recipe_path, root_task="test")
            self.assertIn("must not contain dots", str(cm.exception))
            self.assertIn("bad.var", str(cm.exception))

    def test_runner_name_with_dots_rejected_when_reachable(self):
        """Dotted runner names raise ValueError when used by a reachable task."""
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
runners:
  bad.runner:
    interpreter:
      cmd: bash

tasks:
  test:
    runner: bad.runner
    cmd: echo test
""")

            with self.assertRaises(ValueError) as cm:
                parse_recipe(recipe_path, root_task="test")
            self.assertIn("must not contain dots", str(cm.exception))
            self.assertIn("bad.runner", str(cm.exception))

    def test_empty_variable_name_error_collected(self):
        """Empty variable names are collected as name errors at parse time."""
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
variables:
  "": hello
  good_var: world

tasks:
  test:
    cmd: echo {{ var.good_var }}
""")

            # Empty name is unreferenceable so never reachable,
            # but the error should be recorded in _name_errors
            recipe = parse_recipe(recipe_path, root_task="test")
            self.assertIn("", recipe._name_errors)
            self.assertIn("must not be empty", recipe._name_errors[""])

    def test_nonexistent_runner_rejected_when_reachable(self):
        """Task with non-existent runner raises ValueError when reachable from root task."""
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
runners:
  my-runner:
    interpreter:
      cmd: bash

tasks:
  test:
    runner: nonexistent-runner
    cmd: echo hello
""")

            with self.assertRaises(ValueError) as cm:
                parse_recipe(recipe_path, root_task="test")
            self.assertIn("runner", str(cm.exception))
            self.assertIn("nonexistent-runner", str(cm.exception))
            self.assertIn("test", str(cm.exception))

    def test_nonexistent_runner_not_rejected_when_unreachable(self):
        """Task with non-existent runner is allowed when unreachable from root task."""
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
runners:
  my-runner:
    interpreter:
      cmd: bash

tasks:
  unreachable:
    runner: nonexistent-runner
    cmd: echo hello

  reachable:
    cmd: echo world
""")

            # Should succeed - unreachable task's invalid runner is not validated
            recipe = parse_recipe(recipe_path, root_task="reachable")
            self.assertIsNotNone(recipe.get_task("unreachable"))


class TestFileReadVariables(unittest.TestCase):
    """
    Test parsing of variables section with file read support.
    """

    def test_file_read_basic(self):
        """
        Test basic file reading.
        """
        with TemporaryDirectory() as tmpdir:
            # Create data file
            data_file = Path(tmpdir) / "api-key.txt"
            data_file.write_text("secret123\n")

            # Create recipe
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
variables:
  api_key: { read: api-key.txt }

tasks:
  test:
    cmd: echo test
""")

            recipe = parse_recipe(recipe_path)

            # Verify trailing newline was stripped
            self.assertEqual(recipe.variables["api_key"], "secret123")

    def test_file_read_trailing_newline_stripped(self):
        """
        Test trailing newline is stripped.
        """
        with TemporaryDirectory() as tmpdir:
            data_file = Path(tmpdir) / "version.txt"
            data_file.write_text("1.2.3\n")

            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
variables:
  version: { read: version.txt }

tasks:
  test:
    cmd: echo test
""")

            recipe = parse_recipe(recipe_path)
            self.assertEqual(recipe.variables["version"], "1.2.3")

    def test_file_read_empty_file(self):
        """
        Test empty file returns empty string.
        """
        with TemporaryDirectory() as tmpdir:
            data_file = Path(tmpdir) / "empty.txt"
            data_file.write_text("")

            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
variables:
  empty: { read: empty.txt }

tasks:
  test:
    cmd: echo test
""")

            recipe = parse_recipe(recipe_path)
            self.assertEqual(recipe.variables["empty"], "")

    def test_file_read_only_newline(self):
        """
        Test file with only newline returns empty string.
        """
        with TemporaryDirectory() as tmpdir:
            data_file = Path(tmpdir) / "newline.txt"
            data_file.write_text("\n")

            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
variables:
  newline: { read: newline.txt }

tasks:
  test:
    cmd: echo test
""")

            recipe = parse_recipe(recipe_path)
            self.assertEqual(recipe.variables["newline"], "")

    def test_file_read_preserve_internal_newlines(self):
        """
        Test multi-line content preserved.
        """
        with TemporaryDirectory() as tmpdir:
            data_file = Path(tmpdir) / "multiline.txt"
            data_file.write_text("line1\nline2\nline3\n")

            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
variables:
  multiline: { read: multiline.txt }

tasks:
  test:
    cmd: echo test
""")

            recipe = parse_recipe(recipe_path)
            # Only final newline stripped
            self.assertEqual(recipe.variables["multiline"], "line1\nline2\nline3")

    def test_file_read_preserve_leading_trailing_spaces(self):
        """
        Test whitespace preserved except final newline.
        """
        with TemporaryDirectory() as tmpdir:
            data_file = Path(tmpdir) / "spaces.txt"
            data_file.write_text("  value with spaces  \n")

            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
variables:
  spaces: { read: spaces.txt }

tasks:
  test:
    cmd: echo test
""")

            recipe = parse_recipe(recipe_path)
            self.assertEqual(recipe.variables["spaces"], "  value with spaces  ")

    def test_file_read_relative_path(self):
        """
        Test relative path resolves from recipe file.
        """
        with TemporaryDirectory() as tmpdir:
            data_file = Path(tmpdir) / "data.txt"
            data_file.write_text("content")

            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
variables:
  data: { read: data.txt }

tasks:
  test:
    cmd: echo test
""")

            recipe = parse_recipe(recipe_path)
            self.assertEqual(recipe.variables["data"], "content")

    def test_file_read_nested_relative_path(self):
        """
        Test nested relative path like secrets/api-key.txt.
        """
        with TemporaryDirectory() as tmpdir:
            secrets_dir = Path(tmpdir) / "secrets"
            secrets_dir.mkdir()

            data_file = secrets_dir / "api-key.txt"
            data_file.write_text("secret-key")

            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
variables:
  api_key: { read: secrets/api-key.txt }

tasks:
  test:
    cmd: echo test
""")

            recipe = parse_recipe(recipe_path)
            self.assertEqual(recipe.variables["api_key"], "secret-key")

    def test_file_read_absolute_path(self):
        """
        Test absolute paths work.
        """
        with TemporaryDirectory() as tmpdir:
            data_file = Path(tmpdir) / "absolute.txt"
            data_file.write_text("absolute-content")

            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text(f"""
variables:
  data: {{ read: {data_file} }}

tasks:
  test:
    cmd: echo test
""")

            recipe = parse_recipe(recipe_path)
            self.assertEqual(recipe.variables["data"], "absolute-content")

    def test_file_read_tilde_expansion(self):
        """
        Test tilde expands to home directory.
        """

        home = Path.home()

        with TemporaryDirectory() as tmpdir:
            # Create a temp file in home directory
            test_file = home / ".test-tasktree-file-read.txt"
            try:
                test_file.write_text("home-content")

                recipe_path = Path(tmpdir) / "tasktree.yaml"
                recipe_path.write_text("""
variables:
  data: { read: ~/.test-tasktree-file-read.txt }

tasks:
  test:
    cmd: echo test
""")

                recipe = parse_recipe(recipe_path)
                self.assertEqual(recipe.variables["data"], "home-content")

            finally:
                if test_file.exists():
                    test_file.unlink()

    def test_file_read_file_not_found(self):
        """
        Test error when file doesn't exist.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
variables:
  missing: { read: nonexistent.txt }

tasks:
  test:
    cmd: echo test
""")

            with self.assertRaises(ValueError) as ctx:
                parse_recipe(recipe_path)

            self.assertIn("Failed to read file", str(ctx.exception))
            self.assertIn("nonexistent.txt", str(ctx.exception))
            self.assertIn("File not found", str(ctx.exception))

    def test_file_read_invalid_utf8(self):
        """
        Test error for binary file.
        """
        with TemporaryDirectory() as tmpdir:
            # Create binary file
            data_file = Path(tmpdir) / "binary.dat"
            data_file.write_bytes(b"\x80\x81\x82\x83")

            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
variables:
  binary: { read: binary.dat }

tasks:
  test:
    cmd: echo test
""")

            with self.assertRaises(ValueError) as ctx:
                parse_recipe(recipe_path)

            self.assertIn("invalid UTF-8", str(ctx.exception))
            self.assertIn("text files", str(ctx.exception))

    def test_file_read_in_variable_expansion(self):
        """
        Test file content used in other variables.
        """
        with TemporaryDirectory() as tmpdir:
            data_file = Path(tmpdir) / "base.txt"
            data_file.write_text("https://api.example.com")

            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
variables:
  base_url: { read: base.txt }
  users_endpoint: "{{ var.base_url }}/users"

tasks:
  test:
    cmd: echo test
""")

            recipe = parse_recipe(recipe_path)
            self.assertEqual(recipe.variables["base_url"], "https://api.example.com")
            self.assertEqual(
                recipe.variables["users_endpoint"], "https://api.example.com/users"
            )

    def test_file_read_invalid_syntax_extra_keys(self):
        """
        Test error for extra keys in file read reference.
        """
        with TemporaryDirectory() as tmpdir:
            data_file = Path(tmpdir) / "data.txt"
            data_file.write_text("content")

            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
variables:
  data: { read: data.txt, default: "foo" }

tasks:
  test:
    cmd: echo test
""")

            with self.assertRaises(ValueError) as ctx:
                parse_recipe(recipe_path)

            self.assertIn("variables.data", str(ctx.exception))
            self.assertIn("not valid here", str(ctx.exception).lower())

    def test_file_read_invalid_syntax_empty_path(self):
        """
        Test error for empty filepath.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
variables:
  data: { read: }

tasks:
  test:
    cmd: echo test
""")

            with self.assertRaises(ValueError) as ctx:
                parse_recipe(recipe_path)

            self.assertIn("variables.data", str(ctx.exception))
            self.assertIn("not of type 'string'", str(ctx.exception))

    def test_file_read_mixed_with_env_and_regular(self):
        """
        Test all three variable types together.
        """
        # Set environment variable for test
        os.environ["TEST_ENV_VAR"] = "env-value"

        try:
            with TemporaryDirectory() as tmpdir:
                data_file = Path(tmpdir) / "file-value.txt"
                data_file.write_text("file-value")

                recipe_path = Path(tmpdir) / "tasktree.yaml"
                recipe_path.write_text("""
variables:
  regular: "regular-value"
  from_env: { env: TEST_ENV_VAR }
  from_file: { read: file-value.txt }

tasks:
  test:
    cmd: echo test
""")

                recipe = parse_recipe(recipe_path)
                self.assertEqual(recipe.variables["regular"], "regular-value")
                self.assertEqual(recipe.variables["from_env"], "env-value")
                self.assertEqual(recipe.variables["from_file"], "file-value")

        finally:
            del os.environ["TEST_ENV_VAR"]


class TestEvalVariables(unittest.TestCase):
    """
    Tests for { eval: command } variable references.
    """

    def test_eval_basic_command(self):
        """
        Test basic command evaluation.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
variables:
  greeting: { eval: "echo hello" }

tasks:
  test:
    cmd: echo "{{ var.greeting }}"
""")

            recipe = parse_recipe(recipe_path)
            self.assertEqual(recipe.variables["greeting"], "hello")

    def test_eval_strips_trailing_newline(self):
        """
        Test that trailing newline is stripped from command output.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            # echo produces output with trailing newline
            recipe_path.write_text("""
variables:
  output: { eval: "echo test" }

tasks:
  test:
    cmd: echo done
""")

            recipe = parse_recipe(recipe_path)
            # Should strip the trailing newline
            self.assertEqual(recipe.variables["output"], "test")

    def test_eval_preserves_internal_newlines(self):
        """
        Test that internal newlines are preserved.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            if platform.system() == "Windows":
                # Windows cmd uses echo. for blank lines
                cmd = "echo line1 && echo. && echo line2"
            else:
                cmd = "echo -e 'line1\\nline2'"
            recipe_path.write_text(f"""
variables:
  lines: {{ eval: "{cmd}" }}

tasks:
  test:
    cmd: echo done
""")

            recipe = parse_recipe(recipe_path)
            # Should have internal newline but not trailing one
            self.assertIn("\n", recipe.variables["lines"])

    def test_eval_empty_output(self):
        """
        Test command with empty output.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            if platform.system() == "Windows":
                cmd = "cmd /c exit 0"
            else:
                cmd = "true"
            recipe_path.write_text(f"""
variables:
  empty: {{ eval: "{cmd}" }}

tasks:
  test:
    cmd: echo done
""")

            recipe = parse_recipe(recipe_path)
            self.assertEqual(recipe.variables["empty"], "")

    def test_eval_command_failure(self):
        """
        Test that non-zero exit code raises error.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            if platform.system() == "Windows":
                cmd = "cmd /c exit 1"
            else:
                cmd = "false"
            recipe_path.write_text(f"""
variables:
  bad: {{ eval: "{cmd}" }}

tasks:
  test:
    cmd: echo done
""")

            with self.assertRaises(ValueError) as cm:
                parse_recipe(recipe_path)
            error_msg = str(cm.exception)
            self.assertIn("Command failed", error_msg)
            self.assertIn("bad", error_msg)
            self.assertIn("Exit code:", error_msg)

    def test_eval_nonexistent_command(self):
        """
        Test that nonexistent command produces helpful error.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
variables:
  bad: { eval: "nonexistent-command-xyz" }

tasks:
  test:
    cmd: echo done
""")

            with self.assertRaises(ValueError) as cm:
                parse_recipe(recipe_path)
            error_msg = str(cm.exception)
            self.assertIn("Command failed", error_msg)
            self.assertIn("bad", error_msg)

    def test_eval_working_directory(self):
        """
        Test that command runs from recipe file directory.
        """
        with TemporaryDirectory() as tmpdir:
            # Create a marker file
            marker_file = Path(tmpdir) / "marker.txt"
            marker_file.write_text("found")

            recipe_path = Path(tmpdir) / "tasktree.yaml"
            if platform.system() == "Windows":
                cmd = "type marker.txt"
            else:
                cmd = "cat marker.txt"
            recipe_path.write_text(f"""
variables:
  marker: {{ eval: "{cmd}" }}

tasks:
  test:
    cmd: echo done
""")

            recipe = parse_recipe(recipe_path)
            self.assertEqual(recipe.variables["marker"], "found")

    def test_eval_with_variable_substitution(self):
        """
        Test eval output can use variable substitution.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
variables:
  prefix: "hello"
  suffix: { eval: "echo world" }
  combined: "{{ var.prefix }}-{{ var.suffix }}"

tasks:
  test:
    cmd: echo done
""")

            recipe = parse_recipe(recipe_path)
            self.assertEqual(recipe.variables["suffix"], "world")
            self.assertEqual(recipe.variables["combined"], "hello-world")

    def test_eval_in_variable_substitution(self):
        """
        Test that eval output itself can contain variable references.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            # Use echo without single quotes to avoid platform differences:
            # On POSIX, echo 'text' strips the quotes; on Windows cmd.exe, they are literal.
            recipe_path.write_text("""
variables:
  base: "test"
  # Command outputs a string with variable reference
  template: { eval: "echo {{ var.base }}-value" }

tasks:
  test:
    cmd: echo done
""")

            recipe = parse_recipe(recipe_path)
            # The output should have the variable substituted
            self.assertEqual(recipe.variables["template"], "test-value")

    def test_eval_validation_missing_command(self):
        """
        Test validation error when eval has no command.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
variables:
  bad: { eval: }

tasks:
  test:
    cmd: echo done
""")

            with self.assertRaises(ValueError) as cm:
                parse_recipe(recipe_path)
            error_msg = str(cm.exception)
            self.assertIn("variables.bad", error_msg)
            self.assertIn("bad", error_msg)

    def test_eval_validation_extra_keys(self):
        """
        Test validation error when eval has extra keys.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
variables:
  bad: { eval: "echo test", timeout: 5 }

tasks:
  test:
    cmd: echo done
""")

            with self.assertRaises(ValueError) as cm:
                parse_recipe(recipe_path)
            error_msg = str(cm.exception)
            self.assertIn("variables.bad", error_msg)
            self.assertIn("not valid here", error_msg)
            self.assertIn("timeout", error_msg)

    def test_eval_validation_non_string_command(self):
        """
        Test validation error when command is not a string.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
variables:
  bad: { eval: 123 }

tasks:
  test:
    cmd: echo done
""")

            with self.assertRaises(ValueError) as cm:
                parse_recipe(recipe_path)
            error_msg = str(cm.exception)
            self.assertIn("variables.bad", error_msg)
            self.assertIn("not of type 'string'", error_msg)

    def test_eval_uses_default_runner(self):
        """
        Test that eval uses default environment if specified.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            # Use a platform-appropriate interpreter to test default_runner is respected
            if platform.system() == "Windows":
                runner_name = "cmd-env"
                interp_yaml = "      cmd: cmd.exe /c\n      ext: .bat"
            else:
                runner_name = "bash-env"
                interp_yaml = "      cmd: bash"
            recipe_path.write_text(f"""
runners:
  default: {runner_name}
  {runner_name}:
    interpreter:
{interp_yaml}

variables:
  result: {{ eval: "echo test" }}

tasks:
  test:
    cmd: echo done
""")

            recipe = parse_recipe(recipe_path)
            self.assertEqual(recipe.variables["result"], "test")

    def test_eval_with_pipes_and_redirection(self):
        """
        Test that commands with pipes work correctly.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            if platform.system() == "Windows":
                # Windows cmd.exe: no space before | to avoid trailing space in echo output
                cmd = "echo test|findstr test"
            else:
                cmd = "echo test | grep test"
            recipe_path.write_text(f"""
variables:
  filtered: {{ eval: "{cmd}" }}

tasks:
  test:
    cmd: echo done
""")

            recipe = parse_recipe(recipe_path)
            self.assertEqual(recipe.variables["filtered"], "test")

    def test_eval_mixed_with_other_variable_types(self):
        """
        Test eval works alongside env and read variables.
        """
        with TemporaryDirectory() as tmpdir:
            # Setup environment variable
            os.environ["TEST_EVAL_VAR"] = "env-value"

            # Create file to read
            test_file = Path(tmpdir) / "test.txt"
            test_file.write_text("file-value\n")

            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
variables:
  from_env: { env: TEST_EVAL_VAR }
  from_file: { read: "test.txt" }
  from_eval: { eval: "echo eval-value" }
  combined: "{{ var.from_env }}-{{ var.from_file }}-{{ var.from_eval }}"

tasks:
  test:
    cmd: echo done
""")

            try:
                recipe = parse_recipe(recipe_path)
                self.assertEqual(recipe.variables["from_env"], "env-value")
                self.assertEqual(recipe.variables["from_file"], "file-value")
                self.assertEqual(recipe.variables["from_eval"], "eval-value")
                self.assertEqual(
                    recipe.variables["combined"], "env-value-file-value-eval-value"
                )
            finally:
                del os.environ["TEST_EVAL_VAR"]

    def test_eval_uses_script_file_execution(self):
        """
        Test that _resolve_eval_variable writes command to a temp script file
        and invokes shell_cmd + [script_path] via subprocess.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("tasks:\n  t:\n    cmd: echo done\n")
            command = "echo hello"
            recipe_data = {}

            created_script_paths = []

            original_run = __import__("subprocess").run

            def capturing_run(cmd, **kwargs):
                if cmd and len(cmd) > 1:
                    script_path = cmd[-1]
                    if os.path.exists(script_path):
                        created_script_paths.append(script_path)
                        content = open(script_path).read()
                        assert command in content, f"Command not in script: {content!r}"
                mock_result = MagicMock()
                mock_result.returncode = 0
                mock_result.stdout = "hello\n"
                mock_result.stderr = ""
                return mock_result

            shell_cmd_used = []

            def capturing_run_full(cmd, **kwargs):
                shell_cmd_used.append(list(cmd))
                return capturing_run(cmd, **kwargs)

            with patch("tasktree.parser.subprocess.run", side_effect=capturing_run_full):
                result = _resolve_eval_variable(
                    "my_var", command, recipe_path, recipe_data
                )

            self.assertEqual(result, "hello")
            self.assertEqual(len(shell_cmd_used), 1)
            invocation = shell_cmd_used[0]
            # Last element is the script path, everything before is the shell cmd
            self.assertGreaterEqual(len(invocation), 2)
            script_path_used = invocation[-1]
            # Verify the script file no longer exists (was cleaned up)
            self.assertFalse(os.path.exists(script_path_used), "Temp script was not deleted")


class TestEvalCommands(unittest.TestCase):
    """
    Test that the command of each 'eval:' variable runs at most once.
    """

    def setUp(self):
        """
        Replace what runs a command.
        """
        running = patch("tasktree.parser._resolve_eval_variable")
        self.run_command = running.start()
        self.addCleanup(running.stop)
        self.commands = EvalCommands()

    def _output(self, name: str, command: str = "echo") -> str:
        return self.commands.output(name, command, Path("tasktree.yaml"), {})

    def test_output_is_remembered(self):
        """
        Test one with no output too, as that could look like nothing remembered.
        """
        for name, output in (("tag", "v1"), ("empty", "")):
            with self.subTest(name):
                self.run_command.reset_mock()
                self.run_command.return_value = output

                self.assertEqual([self._output(name), self._output(name)], [output] * 2)
                self.run_command.assert_called_once_with(
                    name, "echo", Path("tasktree.yaml"), {}
                )

    def test_failure_is_remembered(self):
        """
        Test that the error is given again, without running the command.
        """
        self.run_command.side_effect = ValueError("it failed")

        for _ in range(2):
            with self.assertRaisesRegex(ValueError, "it failed"):
                self._output("tag")
        self.run_command.assert_called_once()

    def test_each_variable_has_its_own_output(self):
        """
        Test two with the same command.
        """
        self.run_command.side_effect = ["first", "second"]

        self.assertEqual(self._output("one"), "first")
        self.assertEqual(self._output("two"), "second")
        self.assertEqual(self._output("one"), "first")


class TestArgMinMax(unittest.TestCase):
    """
    Tests for min/max range constraints on arguments.
    """

    def test_parse_int_with_min_and_max(self):
        """
        Test integer argument with both min and max constraints.
        """
        spec = parse_arg_spec({"replicas": {"type": "int", "min": 1, "max": 100}})
        self.assertEqual(spec.name, "replicas")
        self.assertEqual(spec.arg_type, "int")
        self.assertIsNone(spec.default)
        self.assertFalse(spec.is_exported)
        self.assertEqual(spec.min_val, 1)
        self.assertEqual(spec.max_val, 100)

    def test_parse_float_with_min_and_max(self):
        """
        Test float argument with both min and max constraints.
        """
        spec = parse_arg_spec({"timeout": {"type": "float", "min": 0.5, "max": 30.0}})
        self.assertEqual(spec.name, "timeout")
        self.assertEqual(spec.arg_type, "float")
        self.assertIsNone(spec.default)
        self.assertFalse(spec.is_exported)
        self.assertEqual(spec.min_val, 0.5)
        self.assertEqual(spec.max_val, 30.0)

    def test_parse_int_with_min_only(self):
        """
        Test integer argument with only min constraint.
        """
        spec = parse_arg_spec({"port": {"type": "int", "min": 1024}})
        self.assertEqual(spec.name, "port")
        self.assertEqual(spec.arg_type, "int")
        self.assertEqual(spec.min_val, 1024)
        self.assertIsNone(spec.max_val)

    def test_parse_float_with_max_only(self):
        """
        Test float argument with only max constraint.
        """
        spec = parse_arg_spec({"percentage": {"type": "float", "max": 100.0}})
        self.assertEqual(spec.name, "percentage")
        self.assertEqual(spec.arg_type, "float")
        self.assertIsNone(spec.min_val)
        self.assertEqual(spec.max_val, 100.0)

    def test_parse_int_with_min_max_and_default(self):
        """
        Test integer argument with min, max, and default value.
        """
        spec = parse_arg_spec(
            {"workers": {"type": "int", "min": 1, "max": 16, "default": 4}}
        )
        self.assertEqual(spec.name, "workers")
        self.assertEqual(spec.arg_type, "int")
        self.assertEqual(spec.default, "4")
        self.assertEqual(spec.min_val, 1)
        self.assertEqual(spec.max_val, 16)

    def test_min_max_only_on_numeric_types_int(self):
        """
        Test that min/max on string type raises error.
        """
        with self.assertRaises(ValueError) as cm:
            parse_arg_spec({"name": {"type": "str", "min": 1, "max": 10}})
        self.assertIn(
            "min/max constraints are only supported for 'int' and 'float'",
            str(cm.exception),
        )

    def test_min_max_only_on_numeric_types_bool(self):
        """
        Test that min/max on bool type raises error.
        """
        with self.assertRaises(ValueError) as cm:
            parse_arg_spec({"flag": {"type": "bool", "min": 0, "max": 1}})
        self.assertIn(
            "min/max constraints are only supported for 'int' and 'float'",
            str(cm.exception),
        )

    def test_min_max_only_on_numeric_types_path(self):
        """
        Test that min/max on path type raises error.
        """
        with self.assertRaises(ValueError) as cm:
            parse_arg_spec({"file": {"type": "path", "min": 1}})
        self.assertIn(
            "min/max constraints are only supported for 'int' and 'float'",
            str(cm.exception),
        )

    def test_min_greater_than_max_raises_error(self):
        """
        Test that min > max raises error.
        """
        with self.assertRaises(ValueError) as cm:
            parse_arg_spec({"value": {"type": "int", "min": 100, "max": 1}})
        self.assertIn(
            "min (100) must be less than or equal to max (1)", str(cm.exception)
        )

    def test_min_equals_max_allowed(self):
        """
        Test that min == max is allowed (edge case).
        """
        spec = parse_arg_spec({"fixed": {"type": "int", "min": 42, "max": 42}})
        self.assertEqual(spec.min_val, 42)
        self.assertEqual(spec.max_val, 42)

    def test_default_less_than_min_raises_error(self):
        """
        Test that default < min raises error.
        """
        with self.assertRaises(ValueError) as cm:
            parse_arg_spec({"value": {"type": "int", "min": 10, "default": 5}})
        self.assertIn("Default value", str(cm.exception))
        self.assertIn("less than min", str(cm.exception))

    def test_default_greater_than_max_raises_error(self):
        """
        Test that default > max raises error.
        """
        with self.assertRaises(ValueError) as cm:
            parse_arg_spec({"value": {"type": "int", "max": 10, "default": 15}})
        self.assertIn("Default value", str(cm.exception))
        self.assertIn("greater than max", str(cm.exception))

    def test_default_within_range(self):
        """
        Test that default within range is accepted.
        """
        spec = parse_arg_spec(
            {"value": {"type": "int", "min": 1, "max": 100, "default": 50}}
        )
        self.assertEqual(spec.default, "50")

    def test_default_equals_min(self):
        """
        Test that default == min is accepted.
        """
        spec = parse_arg_spec(
            {"value": {"type": "int", "min": 10, "max": 100, "default": 10}}
        )
        self.assertEqual(spec.default, "10")

    def test_default_equals_max(self):
        """
        Test that default == max is accepted.
        """
        spec = parse_arg_spec(
            {"value": {"type": "int", "min": 10, "max": 100, "default": 100}}
        )
        self.assertEqual(spec.default, "100")

    def test_float_range_with_precision(self):
        """
        Test float arguments with precision.
        """
        spec = parse_arg_spec(
            {"ratio": {"type": "float", "min": 0.001, "max": 0.999, "default": 0.5}}
        )
        self.assertEqual(spec.min_val, 0.001)
        self.assertEqual(spec.max_val, 0.999)
        self.assertEqual(spec.default, "0.5")

    def test_negative_int_range(self):
        """
        Test integer range with negative values.
        """
        spec = parse_arg_spec({"temperature": {"type": "int", "min": -100, "max": 100}})
        self.assertEqual(spec.min_val, -100)
        self.assertEqual(spec.max_val, 100)

    def test_negative_float_range(self):
        """
        Test float range with negative values.
        """
        spec = parse_arg_spec({"offset": {"type": "float", "min": -1.0, "max": 1.0}})
        self.assertEqual(spec.min_val, -1.0)
        self.assertEqual(spec.max_val, 1.0)

    def test_string_format_args_have_no_min_max(self):
        """
        Test that string format args return None for min/max.
        """
        spec = parse_arg_spec("count")
        self.assertIsNone(spec.min_val)
        self.assertIsNone(spec.max_val)

    def test_inferred_type_with_min_max(self):
        """
        Test that min/max works with inferred int type from default.
        """
        spec = parse_arg_spec({"count": {"default": 5, "min": 1, "max": 10}})
        self.assertEqual(spec.arg_type, "int")
        self.assertEqual(spec.default, "5")
        self.assertEqual(spec.min_val, 1)
        self.assertEqual(spec.max_val, 10)

    def test_inferred_float_type_with_min_max(self):
        """
        Test that min/max works with inferred float type from default.
        """
        spec = parse_arg_spec({"ratio": {"default": 0.5, "min": 0.0, "max": 1.0}})
        self.assertEqual(spec.arg_type, "float")
        self.assertEqual(spec.default, "0.5")
        self.assertEqual(spec.min_val, 0.0)
        self.assertEqual(spec.max_val, 1.0)


class TestArgTypeInference(unittest.TestCase):
    """
    Tests for type inference from min, max, and default values (Issue #26).
    """

    def test_infer_int_from_min_only(self):
        """
        Test type inference from min value alone.
        """
        spec = parse_arg_spec({"count": {"min": 1}})
        self.assertEqual(spec.arg_type, "int")
        self.assertEqual(spec.min_val, 1)
        self.assertIsNone(spec.max_val)
        self.assertIsNone(spec.default)

    def test_infer_int_from_max_only(self):
        """
        Test type inference from max value alone.
        """
        spec = parse_arg_spec({"count": {"max": 100}})
        self.assertEqual(spec.arg_type, "int")
        self.assertIsNone(spec.min_val)
        self.assertEqual(spec.max_val, 100)
        self.assertIsNone(spec.default)

    def test_infer_float_from_min_only(self):
        """
        Test type inference from float min value.
        """
        spec = parse_arg_spec({"ratio": {"min": 0.5}})
        self.assertEqual(spec.arg_type, "float")
        self.assertEqual(spec.min_val, 0.5)

    def test_infer_float_from_max_only(self):
        """
        Test type inference from float max value.
        """
        spec = parse_arg_spec({"ratio": {"max": 1.0}})
        self.assertEqual(spec.arg_type, "float")
        self.assertEqual(spec.max_val, 1.0)

    def test_infer_from_min_and_max_consistent_int(self):
        """
        Test type inference when both min and max are int.
        """
        spec = parse_arg_spec({"port": {"min": 1024, "max": 65535}})
        self.assertEqual(spec.arg_type, "int")
        self.assertEqual(spec.min_val, 1024)
        self.assertEqual(spec.max_val, 65535)

    def test_infer_from_min_and_max_consistent_float(self):
        """
        Test type inference when both min and max are float.
        """
        spec = parse_arg_spec({"percentage": {"min": 0.0, "max": 100.0}})
        self.assertEqual(spec.arg_type, "float")
        self.assertEqual(spec.min_val, 0.0)
        self.assertEqual(spec.max_val, 100.0)

    def test_infer_from_all_three_consistent(self):
        """
        Test type inference when default, min, and max are all present and consistent.
        """
        spec = parse_arg_spec({"workers": {"default": 4, "min": 1, "max": 16}})
        self.assertEqual(spec.arg_type, "int")
        self.assertEqual(spec.default, "4")
        self.assertEqual(spec.min_val, 1)
        self.assertEqual(spec.max_val, 16)

    def test_error_on_inconsistent_min_max_types(self):
        """
        Test error when min is int but max is float.
        """
        with self.assertRaises(ValueError) as cm:
            parse_arg_spec({"bad": {"min": 1, "max": 10.0}})
        error_msg = str(cm.exception)
        self.assertIn("inconsistent types", error_msg)
        self.assertIn("min=int", error_msg)
        self.assertIn("max=float", error_msg)

    def test_error_on_inconsistent_default_min_types(self):
        """
        Test error when default is str but min is int.
        """
        with self.assertRaises(ValueError) as cm:
            parse_arg_spec({"bad": {"default": "hello", "min": 1}})
        error_msg = str(cm.exception)
        self.assertIn("inconsistent types", error_msg)
        self.assertIn("default=str", error_msg)
        self.assertIn("min=int", error_msg)

    def test_error_on_inconsistent_default_max_types(self):
        """
        Test error when default is int but max is float.
        """
        with self.assertRaises(ValueError) as cm:
            parse_arg_spec({"bad": {"default": 5, "max": 10.0}})
        error_msg = str(cm.exception)
        self.assertIn("inconsistent types", error_msg)
        self.assertIn("default=int", error_msg)
        self.assertIn("max=float", error_msg)

    def test_error_on_all_three_inconsistent(self):
        """
        Test error when default, min, and max have different types.
        """
        with self.assertRaises(ValueError) as cm:
            parse_arg_spec({"bad": {"default": "text", "min": 1, "max": 10.0}})
        error_msg = str(cm.exception)
        self.assertIn("inconsistent types", error_msg)

    def test_explicit_type_with_matching_default(self):
        """
        Test that explicit type with matching default value works.
        """
        spec = parse_arg_spec({"count": {"type": "int", "default": 42}})
        self.assertEqual(spec.arg_type, "int")
        self.assertEqual(spec.default, "42")

    def test_explicit_type_with_matching_min_max(self):
        """
        Test that explicit type with matching min/max works.
        """
        spec = parse_arg_spec({"count": {"type": "int", "min": 1, "max": 100}})
        self.assertEqual(spec.arg_type, "int")
        self.assertEqual(spec.min_val, 1)
        self.assertEqual(spec.max_val, 100)

    def test_error_explicit_type_mismatch_default(self):
        """
        Test error when explicit type doesn't match default type.
        """
        with self.assertRaises(ValueError) as cm:
            parse_arg_spec({"bad": {"type": "int", "default": "text"}})
        error_msg = str(cm.exception)
        self.assertIn("incompatible with type 'int'", error_msg)
        self.assertIn("default has type 'str'", error_msg)

    def test_error_explicit_type_mismatch_min(self):
        """
        Test error when explicit type doesn't match min type.
        """
        with self.assertRaises(ValueError) as cm:
            parse_arg_spec({"bad": {"type": "int", "min": 1.5}})
        error_msg = str(cm.exception)
        self.assertIn("explicit type 'int'", error_msg)
        self.assertIn("min value has type 'float'", error_msg)

    def test_error_explicit_type_mismatch_max(self):
        """
        Test error when explicit type doesn't match max type.
        """
        with self.assertRaises(ValueError) as cm:
            parse_arg_spec({"bad": {"type": "int", "max": 10.0}})
        error_msg = str(cm.exception)
        self.assertIn("explicit type 'int'", error_msg)
        self.assertIn("max value has type 'float'", error_msg)

    def test_error_explicit_type_mismatch_all_values(self):
        """
        Test error when explicit type doesn't match any of default/min/max.
        """
        with self.assertRaises(ValueError) as cm:
            parse_arg_spec({"bad": {"type": "str", "default": 5, "min": 1, "max": 10}})
        error_msg = str(cm.exception)
        # This will fail on default check first (before min/max)
        self.assertIn("incompatible with type 'str'", error_msg)
        self.assertIn("default has type 'int'", error_msg)

    def test_infer_bool_from_default_no_min_max(self):
        """
        Test that bool can be inferred from default (but bool doesn't support min/max).
        """
        spec = parse_arg_spec({"enabled": {"default": True}})
        self.assertEqual(spec.arg_type, "bool")
        self.assertEqual(spec.default, "True")

    def test_infer_str_from_default_no_min_max(self):
        """
        Test that str can be inferred from default.
        """
        spec = parse_arg_spec({"name": {"default": "test"}})
        self.assertEqual(spec.arg_type, "str")
        self.assertEqual(spec.default, "test")

    def test_negative_values_in_inference(self):
        """
        Test type inference with negative min/max values.
        """
        spec = parse_arg_spec(
            {"temperature": {"min": -100, "max": 100, "default": -20}}
        )
        self.assertEqual(spec.arg_type, "int")
        self.assertEqual(spec.min_val, -100)
        self.assertEqual(spec.max_val, 100)
        self.assertEqual(spec.default, "-20")

    def test_precedence_all_same_type(self):
        """
        Test that when all values are same type, any can be used for inference.
        """
        # This should work regardless of which value is checked first
        spec = parse_arg_spec({"value": {"max": 100, "min": 1, "default": 50}})
        self.assertEqual(spec.arg_type, "int")

    def test_float_inference_with_integer_default(self):
        """
        Test that float min/max with integer default causes error.
        """
        # Integer 5 has type 'int', float 1.0 has type 'float'
        with self.assertRaises(ValueError) as cm:
            parse_arg_spec({"bad": {"min": 1.0, "max": 10.0, "default": 5}})
        error_msg = str(cm.exception)
        self.assertIn("inconsistent types", error_msg)

    def test_inferred_type_default_less_than_min(self):
        """
        Test that default < min raises error with inferred type.
        """
        with self.assertRaises(ValueError) as cm:
            parse_arg_spec({"count": {"min": 10, "max": 100, "default": 5}})
        error_msg = str(cm.exception)
        self.assertIn("Default value", error_msg)
        self.assertIn("less than min", error_msg)

    def test_inferred_type_default_greater_than_max(self):
        """
        Test that default > max raises error with inferred type.
        """
        with self.assertRaises(ValueError) as cm:
            parse_arg_spec({"count": {"min": 1, "max": 10, "default": 15}})
        error_msg = str(cm.exception)
        self.assertIn("Default value", error_msg)
        self.assertIn("greater than max", error_msg)


def _parse_task_recipe(task_body: str):
    """Parse a one-task recipe, for checks the schema owns at recipe level."""
    with TemporaryDirectory() as tmpdir:
        recipe_path = Path(tmpdir) / "tasktree.yaml"
        recipe_path.write_text("tasks:\n  build:\n    cmd: make\n" + task_body)
        return parse_recipe(recipe_path)


class TestOverrideRunnerVariables(unittest.TestCase):
    """
    A runner named only by --runner is still part of the run, so the
    variables its definition references have to be evaluated. Nothing else
    mentions it, so task-and-default reachability alone would miss it.
    """

    RECIPE = (
        "variables:\n  where: /srv\n"
        "runners:\n"
        "  spare:\n"
        "    interpreter:\n      cmd: bash\n"
        '    working_dir: "{{ var.where }}"\n'
        "tasks:\n  build:\n    cmd: echo hi\n"
    )

    def parse(self, **kwargs):
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text(self.RECIPE)
            return parse_recipe(recipe_path, root_task="build", **kwargs)

    def test_variable_used_only_by_the_override_runner_is_evaluated(self):
        recipe = self.parse(prune_unreachable=True, keep_runners=("spare",))
        self.assertEqual(recipe.evaluated_variables.get("where"), "/srv")

    def test_override_runner_fields_are_resolved(self):
        recipe = self.parse(prune_unreachable=True, keep_runners=("spare",))
        working_dir = recipe.runners["spare"].working_dir
        self.assertEqual(runner_field_when_used(recipe, working_dir), "/srv")

    def test_unreferenced_runner_without_the_override_is_left_alone(self):
        """Without the override nothing selects it, so nothing is evaluated."""
        recipe = self.parse()
        self.assertEqual(recipe.evaluated_variables, {})


class TestNamedOutputs(unittest.TestCase):
    """
    Tests for named output functionality.
    """

    def test_parse_named_output(self):
        """
        Test parsing a task with named outputs.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  build:
    outputs:
      - bundle: "dist/app.js"
      - sourcemap: "dist/app.js.map"
    cmd: webpack build
""")

            recipe = parse_recipe(recipe_path)
            task = recipe.tasks["build"]
            self.assertEqual(len(task.outputs), 2)
            self.assertIn({"bundle": "dist/app.js"}, task.outputs)
            self.assertIn({"sourcemap": "dist/app.js.map"}, task.outputs)

            # Check internal maps
            self.assertEqual(task._output_map["bundle"], "dist/app.js")
            self.assertEqual(task._output_map["sourcemap"], "dist/app.js.map")
            self.assertEqual(len(task._anonymous_outputs), 0)

    def test_parse_mixed_outputs(self):
        """
        Test parsing task with both named and anonymous outputs.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  compile:
    outputs:
      - binary: "build/app"
      - "build/app.debug"
      - symbols: "build/app.sym"
    cmd: gcc -o build/app src/*.c
""")

            recipe = parse_recipe(recipe_path)
            task = recipe.tasks["compile"]
            self.assertEqual(len(task.outputs), 3)

            # Check named outputs
            self.assertEqual(task._output_map["binary"], "build/app")
            self.assertEqual(task._output_map["symbols"], "build/app.sym")

            # Check anonymous outputs
            self.assertEqual(len(task._anonymous_outputs), 1)
            self.assertIn("build/app.debug", task._anonymous_outputs)

    def test_parse_anonymous_outputs_only(self):
        """
        Test that existing anonymous-only outputs still work.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  build:
    outputs: ["dist/bundle.js", "dist/bundle.css"]
    cmd: build.sh
""")

            recipe = parse_recipe(recipe_path)
            task = recipe.tasks["build"]
            self.assertEqual(len(task.outputs), 2)
            self.assertEqual(task.outputs, ["dist/bundle.js", "dist/bundle.css"])

            # All should be anonymous
            self.assertEqual(len(task._output_map), 0)
            self.assertEqual(len(task._anonymous_outputs), 2)

    def test_named_output_invalid_identifier(self):
        """
        Test that invalid identifier names raise error.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  build:
    outputs:
      - invalid-name: "dist/app.js"
    cmd: build.sh
""")

            with self.assertRaises(ValueError) as cm:
                parse_recipe(recipe_path)
            error_msg = str(cm.exception)
            self.assertIn("invalid-name", error_msg)
            self.assertIn("valid identifier", error_msg)

    def test_named_output_starts_with_number(self):
        """
        Test that output names starting with numbers raise error.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  build:
    outputs:
      - 1output: "dist/app.js"
    cmd: build.sh
""")

            with self.assertRaises(ValueError) as cm:
                parse_recipe(recipe_path)
            error_msg = str(cm.exception)
            self.assertIn("1output", error_msg)
            self.assertIn("valid identifier", error_msg)

    def test_named_output_duplicate_names(self):
        """
        Test that duplicate output names raise error.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  build:
    outputs:
      - bundle: "dist/app.js"
      - bundle: "dist/app.min.js"
    cmd: build.sh
""")

            with self.assertRaises(ValueError) as cm:
                parse_recipe(recipe_path)
            error_msg = str(cm.exception)
            self.assertIn("Duplicate", error_msg)
            self.assertIn("bundle", error_msg)

    def test_named_output_multiple_keys(self):
        """A named output names one path; the schema rejects a second."""
        with self.assertRaises(ValueError) as cm:
            _parse_task_recipe("    outputs:\n      - {key1: path1, key2: path2}\n")
        self.assertIn("tasks.build.outputs[0]", str(cm.exception))

    def test_named_output_non_string_path(self):
        with self.assertRaises(ValueError) as cm:
            _parse_task_recipe("    outputs:\n      - {bundle: 123}\n")
        self.assertIn("not of type 'string'", str(cm.exception))

    def test_output_invalid_type(self):
        with self.assertRaises(ValueError) as cm:
            _parse_task_recipe("    outputs: [123]\n")
        self.assertIn("tasks.build.outputs[0]", str(cm.exception))

    def test_named_output_valid_identifiers(self):
        """
        Test various valid identifier names.
        """
        valid_names = [
            "output",
            "output_1",
            "OUTPUT",
            "_private",
            "camelCase",
            "snake_case",
        ]
        for name in valid_names:
            with TemporaryDirectory() as tmpdir:
                recipe_path = Path(tmpdir) / "tasktree.yaml"
                recipe_path.write_text(f"""
tasks:
  build:
    outputs:
      - {name}: "dist/app.js"
    cmd: build.sh
""")
                recipe = parse_recipe(recipe_path)
                task = recipe.tasks["build"]
                self.assertIn(name, task._output_map)

    def test_empty_outputs_list(self):
        """
        Test that empty outputs list works correctly.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  build:
    outputs: []
    cmd: build.sh
""")

            recipe = parse_recipe(recipe_path)
            task = recipe.tasks["build"]
            self.assertEqual(len(task.outputs), 0)
            self.assertEqual(len(task._output_map), 0)
            self.assertEqual(len(task._anonymous_outputs), 0)


class TestNamedInputs(unittest.TestCase):
    """
    Tests for named input functionality.
    """

    def test_parse_named_input(self):
        """
        Test parsing a task with named inputs.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  build:
    inputs:
      - src: "src/app.js"
      - config: "config/app.json"
    cmd: build.sh
""")

            recipe = parse_recipe(recipe_path)
            task = recipe.tasks["build"]
            self.assertEqual(len(task.inputs), 2)
            self.assertIn({"src": "src/app.js"}, task.inputs)
            self.assertIn({"config": "config/app.json"}, task.inputs)

            # Check internal maps
            self.assertEqual(task._input_map["src"], "src/app.js")
            self.assertEqual(task._input_map["config"], "config/app.json")
            self.assertEqual(len(task._anonymous_inputs), 0)

    def test_parse_mixed_inputs(self):
        """
        Test parsing task with both named and anonymous inputs.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  compile:
    inputs:
      - src: "src/main.c"
      - headers: "include/**/*.h"
      - "vendor/lib.a"
    cmd: gcc
""")

            recipe = parse_recipe(recipe_path)
            task = recipe.tasks["compile"]
            self.assertEqual(len(task.inputs), 3)

            # Check named inputs
            self.assertEqual(task._input_map["src"], "src/main.c")
            self.assertEqual(task._input_map["headers"], "include/**/*.h")

            # Check anonymous inputs
            self.assertEqual(len(task._anonymous_inputs), 1)
            self.assertIn("vendor/lib.a", task._anonymous_inputs)

    def test_parse_anonymous_inputs(self):
        """
        Test parsing task with only anonymous inputs.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  build:
    inputs:
      - "src/**/*.js"
      - "config/*.json"
    cmd: build.sh
""")

            recipe = parse_recipe(recipe_path)
            task = recipe.tasks["build"]
            self.assertEqual(len(task.inputs), 2)
            self.assertEqual(task.inputs, ["src/**/*.js", "config/*.json"])

            # All should be anonymous
            self.assertEqual(len(task._input_map), 0)
            self.assertEqual(len(task._anonymous_inputs), 2)

    def test_named_input_invalid_identifier(self):
        """
        Test that invalid identifier names raise error.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  build:
    inputs:
      - invalid-name: "src/app.js"
    cmd: build.sh
""")
            with self.assertRaises(ValueError) as cm:
                parse_recipe(recipe_path)
            error_msg = str(cm.exception)
            self.assertIn("invalid-name", error_msg)
            self.assertIn("valid identifier", error_msg)

    def test_named_input_starts_with_number(self):
        """
        Test that input names starting with numbers raise error.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  build:
    inputs:
      - 1input: "src/app.js"
    cmd: build.sh
""")
            with self.assertRaises(ValueError) as cm:
                parse_recipe(recipe_path)
            error_msg = str(cm.exception)
            self.assertIn("1input", error_msg)
            self.assertIn("valid identifier", error_msg)

    def test_named_input_duplicate_names(self):
        """
        Test that duplicate input names raise error.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  build:
    inputs:
      - src: "src/app.js"
      - src: "src/main.js"
    cmd: build.sh
""")
            with self.assertRaises(ValueError) as cm:
                parse_recipe(recipe_path)
            error_msg = str(cm.exception)
            self.assertIn("Duplicate", error_msg)
            self.assertIn("src", error_msg)

    def test_named_input_multiple_keys(self):
        """A named input names one path; the schema rejects a second."""
        with self.assertRaises(ValueError) as cm:
            _parse_task_recipe("    inputs:\n      - {key1: path1, key2: path2}\n")
        self.assertIn("tasks.build.inputs[0]", str(cm.exception))

    def test_named_input_non_string_path(self):
        with self.assertRaises(ValueError) as cm:
            _parse_task_recipe("    inputs:\n      - {src: 123}\n")
        self.assertIn("not of type 'string'", str(cm.exception))

    def test_invalid_input_type(self):
        with self.assertRaises(ValueError) as cm:
            _parse_task_recipe("    inputs: [123]\n")
        self.assertIn("tasks.build.inputs[0]", str(cm.exception))

    def test_named_input_valid_identifiers(self):
        """
        Test various valid identifier names.
        """
        valid_names = [
            "input",
            "input_1",
            "INPUT",
            "_private",
            "camelCase",
            "snake_case",
        ]
        for name in valid_names:
            with TemporaryDirectory() as tmpdir:
                recipe_path = Path(tmpdir) / "tasktree.yaml"
                recipe_path.write_text(f"""
tasks:
  build:
    inputs:
      - {name}: "src/file.txt"
    cmd: build.sh
""")
                recipe = parse_recipe(recipe_path)
                task = recipe.tasks["build"]
                self.assertIn(name, task._input_map)

    def test_empty_inputs_list(self):
        """
        Test that empty inputs list works correctly.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  build:
    inputs: []
    cmd: build.sh
""")

            recipe = parse_recipe(recipe_path)
            task = recipe.tasks["build"]
            self.assertEqual(len(task.inputs), 0)
            self.assertEqual(len(task._input_map), 0)
            self.assertEqual(len(task._anonymous_inputs), 0)


class TestIndexedInputsOutputs(unittest.TestCase):
    """
    Tests for indexed input/output lists used for positional access.
    """

    def test_indexed_outputs_maintain_yaml_order(self):
        """
        Test that _indexed_outputs maintains YAML declaration order.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  build:
    outputs:
      - "first.txt"
      - bundle: "second.js"
      - "third.css"
      - map: "fourth.map"
    cmd: build.sh
""")

            recipe = parse_recipe(recipe_path)
            task = recipe.tasks["build"]

            # Check YAML order is preserved
            self.assertEqual(len(task._indexed_outputs), 4)
            self.assertEqual(task._indexed_outputs[0], "first.txt")
            self.assertEqual(task._indexed_outputs[1], "second.js")
            self.assertEqual(task._indexed_outputs[2], "third.css")
            self.assertEqual(task._indexed_outputs[3], "fourth.map")

    def test_indexed_inputs_maintain_yaml_order(self):
        """
        Test that _indexed_inputs maintains YAML declaration order.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  build:
    inputs:
      - src: "src/app.js"
      - "config.json"
      - headers: "include/*.h"
      - "*.txt"
    cmd: build.sh
""")

            recipe = parse_recipe(recipe_path)
            task = recipe.tasks["build"]

            # Check YAML order is preserved
            self.assertEqual(len(task._indexed_inputs), 4)
            self.assertEqual(task._indexed_inputs[0], "src/app.js")
            self.assertEqual(task._indexed_inputs[1], "config.json")
            self.assertEqual(task._indexed_inputs[2], "include/*.h")
            self.assertEqual(task._indexed_inputs[3], "*.txt")

    def test_indexed_outputs_named_only(self):
        """
        Test indexed list with only named outputs.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  build:
    outputs:
      - bundle: "dist/app.js"
      - sourcemap: "dist/app.js.map"
    cmd: build.sh
""")

            recipe = parse_recipe(recipe_path)
            task = recipe.tasks["build"]

            self.assertEqual(len(task._indexed_outputs), 2)
            self.assertEqual(task._indexed_outputs[0], "dist/app.js")
            self.assertEqual(task._indexed_outputs[1], "dist/app.js.map")

    def test_indexed_inputs_anonymous_only(self):
        """
        Test indexed list with only anonymous inputs.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  build:
    inputs: ["src/*.js", "config.json", "package.json"]
    cmd: build.sh
""")

            recipe = parse_recipe(recipe_path)
            task = recipe.tasks["build"]

            self.assertEqual(len(task._indexed_inputs), 3)
            self.assertEqual(task._indexed_inputs[0], "src/*.js")
            self.assertEqual(task._indexed_inputs[1], "config.json")
            self.assertEqual(task._indexed_inputs[2], "package.json")

    def test_indexed_lists_empty_when_no_inputs_outputs(self):
        """
        Test that indexed lists are empty when no inputs/outputs defined.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  build:
    cmd: echo "no inputs or outputs"
""")

            recipe = parse_recipe(recipe_path)
            task = recipe.tasks["build"]

            self.assertEqual(len(task._indexed_inputs), 0)
            self.assertEqual(len(task._indexed_outputs), 0)


class TestPinRunner(unittest.TestCase):
    """
    Tests for pin_runner field in Task.
    """

    def test_pin_runner_defaults_to_false(self):
        """
        Test that pin_runner field defaults to False.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  build:
    cmd: echo "test"
""")

            recipe = parse_recipe(recipe_path)
            task = recipe.tasks["build"]

            self.assertFalse(task.pin_runner)

    def test_pin_runner_can_be_set_to_true(self):
        """
        Test that pin_runner field can be set to True in YAML.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  build:
    cmd: echo "test"
    pin_runner: true
""")

            recipe = parse_recipe(recipe_path)
            task = recipe.tasks["build"]

            self.assertTrue(task.pin_runner)



class TestImportWithRunIn(unittest.TestCase):
    """
    Tests for run_in field in import specifications.
    """

    def test_import_with_run_in_field_parses_successfully(self):
        """
        Test that import specification with run_in field parses without error.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            imported_path = Path(tmpdir) / "imported.yaml"

            # Create imported file
            imported_path.write_text("""
tasks:
  build:
    cmd: echo "imported"
""")

            # Create root file with import that has run_in
            recipe_path.write_text("""
runners:
  docker:
    interpreter:
      cmd: bash

imports:
  - file: imported.yaml
    as: imported
    run_in: docker

tasks:
  main:
    cmd: echo "main"
""")

            # Should parse without error
            recipe = parse_recipe(recipe_path)

            # Verify imported task exists
            self.assertIn("imported.build", recipe.tasks)



class TestBlanketRunnerThreading(unittest.TestCase):
    """
    Tests for blanket_runner parameter threading through recursive _parse_file calls.
    """

    def test_blanket_runner_threaded_through_multi_level_imports(self):
        """
        Test that blanket_runner is correctly threaded through nested imports.
        """
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            level1_path = Path(tmpdir) / "level1.yaml"
            level2_path = Path(tmpdir) / "level2.yaml"

            # Create level 2 (deepest)
            level2_path.write_text("""
tasks:
  deep_task:
    cmd: echo "deep"
""")

            # Create level 1 (imports level 2 with different runner)
            level1_path.write_text("""
runners:
  level1_runner:
    interpreter:
      cmd: bash

imports:
  - file: level2.yaml
    as: level2
    run_in: level1_runner

tasks:
  mid_task:
    cmd: echo "mid"
""")

            # Create root (imports level 1 with runner)
            recipe_path.write_text("""
runners:
  root_runner:
    interpreter:
      cmd: bash
  level1_runner:
    interpreter:
      cmd: bash

imports:
  - file: level1.yaml
    as: level1
    run_in: root_runner

tasks:
  root_task:
    cmd: echo "root"
""")

            # Should parse without error - blanket_runner is threaded correctly
            recipe = parse_recipe(recipe_path)

            # Verify all tasks exist with proper namespacing
            self.assertIn("root_task", recipe.tasks)
            self.assertIn("level1.mid_task", recipe.tasks)
            self.assertIn("level1.level2.deep_task", recipe.tasks)


class TestDockerRunnerDefaultContext(unittest.TestCase):
    """
    Tests that the Dockerfile's directory is used as the default context.
    """

    def test_context_defaults_to_dockerfile_directory(self):
        """
        When no context is specified, the context should default to the
        directory containing the Dockerfile.
        """
        with TemporaryDirectory() as tmpdir:
            docker_dir = Path(tmpdir) / "docker"
            docker_dir.mkdir()
            dockerfile_path = docker_dir / "Dockerfile"
            dockerfile_path.write_text("FROM scratch\n")

            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
runners:
  my_runner:
    type: containerised
    engine: docker
    dockerfile: docker/Dockerfile

tasks:
  test:
    cmd: echo hello
""")

            recipe = parse_recipe(recipe_path)
            runner = recipe.runners["my_runner"].with_paths_filled_in(str)
            self.assertEqual(runner.context, "docker")


class TestRunnerHierarchy(unittest.TestCase):
    """
    Tests for the concrete Runner subclasses.
    """

    def test_host_runner_is_a_runner(self):
        runner = HostRunner(name="shell")
        self.assertIsInstance(runner, Runner)

    def test_base_runner_is_abstract(self):
        with self.assertRaises(TypeError):
            Runner(name="nope")

    def test_containerised_runner_is_abstract(self):
        with self.assertRaises(TypeError):
            ContainerisedRunner(name="nope")

    def test_host_runner_is_not_containerised(self):
        runner = HostRunner(name="shell")
        self.assertNotIsInstance(runner, ContainerisedRunner)

    def test_docker_runner_is_containerised(self):
        runner = DockerRunner(name="builder", dockerfile="Dockerfile")
        self.assertIsInstance(runner, ContainerisedRunner)

    def test_docker_runner_keeps_docker_fields(self):
        runner = DockerRunner(name="builder", dockerfile="Dockerfile", context=".")
        self.assertEqual(runner.dockerfile, "Dockerfile")
        self.assertEqual(runner.context, ".")

    def test_nix_runner_is_a_runner(self):
        runner = NixRunner(name="nix", flake=".")
        self.assertIsInstance(runner, Runner)

    def test_nix_runner_is_not_containerised(self):
        runner = NixRunner(name="nix", flake=".")
        self.assertNotIsInstance(runner, ContainerisedRunner)

    def test_nix_runner_keeps_nix_fields(self):
        runner = NixRunner(name="nix", flake="path:./sub", devshell="ci")
        self.assertEqual(runner.flake, "path:./sub")
        self.assertEqual(runner.devshell, "ci")

    def test_nix_runner_devshell_defaults_to_default(self):
        runner = NixRunner(name="nix", flake=".")
        self.assertEqual(runner.devshell, "default")

    def test_nix_runner_hash_fields(self):
        runner = NixRunner(
            name="nix", flake=".", devshell="ci", narhashes=("sha256-b", "sha256-a")
        )
        self.assertEqual(
            runner.hash_fields(),
            {
                "flake": ".",
                "devshell": "ci",
                "narhashes": ["sha256-a", "sha256-b"],
            },
        )


class TestRunnerFromConfig(unittest.TestCase):
    """
    Tests for the runner_from_config / containerised_runner_from_config factory
    functions that select the concrete subclass from a runner definition dict.
    """

    def test_no_fields_builds_host_runner(self):
        runner = runner_from_config("shell", {})
        self.assertIsInstance(runner, HostRunner)

    def test_docker_config_builds_docker_runner(self):
        runner = runner_from_config(
            "builder",
            {
                "type": CONTAINERISED_RUNNER_TYPE,
                "engine": DOCKER_RUNNER_ENGINE,
                "dockerfile": "Dockerfile",
                "context": ".",
            },
        )
        self.assertIsInstance(runner, DockerRunner)
        self.assertEqual(runner.dockerfile, "Dockerfile")
        self.assertEqual(runner.context, ".")

    def test_containerised_factory_builds_docker_runner(self):
        runner = containerised_runner_from_config(
            "builder",
            {"engine": DOCKER_RUNNER_ENGINE, "dockerfile": "Dockerfile"},
        )
        self.assertIsInstance(runner, DockerRunner)

    def test_nix_config_builds_nix_runner(self):
        runner = runner_from_config("nix", {"type": NIX_RUNNER_TYPE, "flake": "."})
        self.assertIsInstance(runner, NixRunner)
        self.assertEqual(runner.flake, ".")
        self.assertEqual(runner.devshell, "default")

    def test_nix_config_with_devshell(self):
        runner = runner_from_config(
            "nix", {"type": NIX_RUNNER_TYPE, "flake": "./sub", "devshell": "ci"}
        )
        self.assertEqual(runner.devshell, "ci")

    def test_nix_path_prefix_flakeref_accepted(self):
        runner = runner_from_config(
            "nix", {"type": NIX_RUNNER_TYPE, "flake": "path:./sub"}
        )
        self.assertEqual(runner.flake, "path:./sub")

    def test_nix_github_flakeref_rejected_as_remote(self):
        with self.assertRaises(ValueError) as ctx:
            runner_from_config(
                "nix", {"type": NIX_RUNNER_TYPE, "flake": "github:owner/repo"}
            )
        self.assertIn("not yet supported", str(ctx.exception))

    def test_nix_git_flakeref_rejected_as_remote(self):
        with self.assertRaises(ValueError) as ctx:
            runner_from_config(
                "nix",
                {"type": NIX_RUNNER_TYPE, "flake": "git+https://example.com/repo"},
            )
        self.assertIn("not yet supported", str(ctx.exception))

    def test_nix_registry_flakeref_rejected_as_remote(self):
        with self.assertRaises(ValueError) as ctx:
            runner_from_config("nix", {"type": NIX_RUNNER_TYPE, "flake": "nixpkgs"})
        self.assertIn("not yet supported", str(ctx.exception))

    def test_nix_factory_builds_nix_runner(self):
        runner = nix_runner_from_config("nix", {"flake": "."})
        self.assertIsInstance(runner, NixRunner)

class TestNixRunnerRecipeParsing(unittest.TestCase):
    """
    Tests for parsing 'type: nix' runners from a recipe file, including the
    on-disk flake path validation.
    """

    def test_parse_recipe_with_nix_runner(self):
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
runners:
  nix:
    type: nix
    flake: .

tasks:
  build:
    runner: nix
    cmd: cargo build
""")

            recipe = parse_recipe(recipe_path)
            runner = recipe.runners["nix"]
            self.assertIsInstance(runner, NixRunner)
            self.assertEqual(runner.flake, ".")

    def test_parse_recipe_nix_flake_dir_missing_rejected(self):
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
runners:
  nix:
    type: nix
    flake: ./no-such-dir

tasks:
  build:
    runner: nix
    cmd: cargo build
""")

            with self.assertRaises(ValueError) as ctx:
                parse_recipe(recipe_path)
            self.assertIn("flake directory not found", str(ctx.exception))


class TestRunnerTypeAndEngine(unittest.TestCase):
    """
    Tests for the runner 'type'/'engine' classification fields.
    """

    def test_docker_runner_parses_as_docker_runner(self):
        with TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "Dockerfile").write_text("FROM alpine\n")
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
runners:
  builder:
    type: containerised
    engine: docker
    dockerfile: Dockerfile
tasks:
  build:
    runner: builder
    cmd: echo hi
""")
            recipe = parse_recipe(recipe_path)
            runner = recipe.get_runner("builder")
            self.assertIsInstance(runner, DockerRunner)

    def test_host_runner_parses_as_host_runner(self):
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
runners:
  shell:
    interpreter: bash
tasks:
  build:
    runner: shell
    cmd: echo hi
""")
            recipe = parse_recipe(recipe_path)
            runner = recipe.get_runner("shell")
            self.assertIsInstance(runner, HostRunner)

    def test_dockerfile_without_type_and_engine_rejected(self):
        with TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "Dockerfile").write_text("FROM alpine\n")
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
runners:
  builder:
    dockerfile: Dockerfile
tasks:
  build:
    runner: builder
    cmd: echo hi
""")
            with self.assertRaises(ValueError) as ctx:
                parse_recipe(recipe_path)
            self.assertIn("type", str(ctx.exception))
            self.assertIn("engine", str(ctx.exception))

    def test_type_and_engine_without_dockerfile_rejected(self):
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
runners:
  builder:
    type: containerised
    engine: docker
tasks:
  build:
    runner: builder
    cmd: echo hi
""")
            with self.assertRaises(ValueError) as ctx:
                parse_recipe(recipe_path)
            self.assertIn("dockerfile", str(ctx.exception))

    def test_invalid_runner_type_rejected(self):
        with TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "Dockerfile").write_text("FROM alpine\n")
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
runners:
  builder:
    type: virtualised
    engine: docker
    dockerfile: Dockerfile
tasks:
  build:
    runner: builder
    cmd: echo hi
""")
            with self.assertRaises(ValueError) as ctx:
                parse_recipe(recipe_path)
            self.assertIn("runners.builder.type", str(ctx.exception))

    def test_invalid_runner_engine_rejected(self):
        with TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "Dockerfile").write_text("FROM alpine\n")
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
runners:
  builder:
    type: containerised
    engine: podman
    dockerfile: Dockerfile
tasks:
  build:
    runner: builder
    cmd: echo hi
""")
            with self.assertRaises(ValueError) as ctx:
                parse_recipe(recipe_path)
            self.assertIn("runners.builder.engine", str(ctx.exception))


class TestInlineTaskRunner(unittest.TestCase):
    """
    Tests for inline runner definitions in a task's 'runner' field.
    """

    def test_task_with_inline_host_runner(self):
        """Test that a task can define a host runner inline."""
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  build:
    runner:
      interpreter:
        cmd: bash
    cmd: echo hi
""")
            recipe = parse_recipe(recipe_path)

            task = recipe.tasks["build"]
            self.assertTrue(task.runner)
            runner = recipe.runners[task.runner]
            self.assertIsInstance(runner, HostRunner)
            self.assertEqual(runner.interpreter.cmd, "bash")

    def test_task_with_inline_docker_runner(self):
        """Test that a task can define a containerised runner inline."""
        with TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "Dockerfile").write_text("FROM alpine\n")
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  build:
    runner:
      type: containerised
      engine: docker
      dockerfile: Dockerfile
    cmd: echo hi
""")
            recipe = parse_recipe(recipe_path)

            runner = recipe.runners[recipe.tasks["build"].runner]
            self.assertIsInstance(runner, DockerRunner)
            self.assertEqual(runner.dockerfile, "Dockerfile")
            self.assertEqual(runner.with_paths_filled_in(str).context, ".")

    def test_inline_runner_with_interpreter_reference(self):
        """Test that an inline runner can reference a named interpreter."""
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
interpreters:
  py:
    cmd: python3
    ext: .py
tasks:
  build:
    runner:
      interpreter: { use: py }
    cmd: print("hi")
""")
            recipe = parse_recipe(recipe_path)

            runner = recipe.runners[recipe.tasks["build"].runner]
            self.assertEqual(runner.interpreter.cmd, "python3")
            self.assertEqual(runner.interpreter.ext, ".py")

    def test_inline_runner_with_container_fields_but_no_type_fails(self):
        """Test that container fields without 'type' are rejected inline too."""
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  build:
    runner:
      volumes:
        - /src:/dst
    cmd: echo hi
""")
            with self.assertRaises(ValueError) as ctx:
                parse_recipe(recipe_path)
            self.assertIn("containerised", str(ctx.exception))

    def test_task_runner_of_invalid_type_fails(self):
        """Test that a non-string, non-dict runner value is rejected."""
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  build:
    runner: 42
    cmd: echo hi
""")
            with self.assertRaises(ValueError) as ctx:
                parse_recipe(recipe_path)
            self.assertIn("tasks.build.runner", str(ctx.exception))

    def test_blanket_runner_does_not_override_inline_runner(self):
        """Test that an import-level blanket runner leaves inline-runner tasks alone."""
        with TemporaryDirectory() as tmpdir:
            imported_path = Path(tmpdir) / "build.yaml"
            imported_path.write_text("""
tasks:
  compile:
    runner:
      interpreter:
        cmd: zsh
    cmd: echo compile
""")
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
runners:
  docker:
    interpreter:
      cmd: bash

imports:
  - file: build.yaml
    as: build
    run_in: docker

tasks:
  main:
    cmd: echo main
""")
            recipe = parse_recipe(recipe_path)

            task = recipe.tasks["build.compile"]
            runner = recipe.runners[task.runner]
            self.assertEqual(runner.interpreter.cmd, "zsh")


class TestInlineTaskInterpreter(unittest.TestCase):
    """
    Tests for inline interpreter definitions in a task's 'interpreter' field.
    """

    def test_task_with_inline_interpreter(self):
        """Test that a task can define its interpreter inline."""
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  build:
    interpreter:
      cmd: python3
      ext: .py
    cmd: print("hi")
""")
            recipe = parse_recipe(recipe_path)

            task = recipe.tasks["build"]
            self.assertTrue(task.interpreter)
            interpreter = recipe.interpreters[task.interpreter]
            self.assertEqual(interpreter.cmd, "python3")
            self.assertEqual(interpreter.ext, ".py")

    def test_task_with_interpreter_use_reference(self):
        """Test that a task's interpreter can be a {use: name} reference."""
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
interpreters:
  py:
    cmd: python3
tasks:
  build:
    interpreter: { use: py }
    cmd: print("hi")
""")
            recipe = parse_recipe(recipe_path)

            interpreter = recipe.interpreters[recipe.tasks["build"].interpreter]
            self.assertEqual(interpreter.cmd, "python3")

    def test_task_interpreter_name_reference_still_works(self):
        """Test that a plain string still names an interpreter from the section."""
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
interpreters:
  py:
    cmd: python3
tasks:
  build:
    interpreter: py
    cmd: print("hi")
""")
            recipe = parse_recipe(recipe_path)

            self.assertEqual(recipe.tasks["build"].interpreter, "py")

    def test_task_inline_interpreter_missing_cmd_fails(self):
        """Test that an inline interpreter without 'cmd' is rejected."""
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  build:
    interpreter:
      ext: .py
    cmd: print("hi")
""")
            with self.assertRaises(ValueError):
                parse_recipe(recipe_path)

    def test_task_interpreter_of_invalid_type_fails(self):
        """Test that a non-string, non-dict interpreter value is rejected."""
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
tasks:
  build:
    interpreter: 42
    cmd: echo hi
""")
            with self.assertRaises(ValueError) as ctx:
                parse_recipe(recipe_path)
            self.assertIn("tasks.build.interpreter", str(ctx.exception))


class TestDefaultInterpreter(unittest.TestCase):
    """
    Tests for the 'interpreters: default:' declaration.
    """

    def test_recipe_default_interpreter_populated(self):
        """Test that interpreters.default is parsed into Recipe.default_interpreter."""
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
interpreters:
  default: py
  py:
    cmd: python3
tasks:
  build:
    cmd: print("hi")
""")
            recipe = parse_recipe(recipe_path)

            self.assertEqual(recipe.default_interpreter, "py")
            self.assertNotIn("default", recipe.interpreters)

    def test_recipe_without_default_interpreter(self):
        """Test that Recipe.default_interpreter is empty when not declared."""
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
interpreters:
  py:
    cmd: python3
tasks:
  build:
    cmd: echo hi
""")
            recipe = parse_recipe(recipe_path)

            self.assertEqual(recipe.default_interpreter, "")

    def test_unknown_default_interpreter_fails_at_parse_time(self):
        """Test that interpreters.default must name a defined interpreter."""
        with TemporaryDirectory() as tmpdir:
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
interpreters:
  default: nope
  py:
    cmd: python3
tasks:
  build:
    cmd: echo hi
""")
            with self.assertRaises(ValueError) as ctx:
                parse_recipe(recipe_path)
            self.assertIn("nope", str(ctx.exception))

    def test_imported_file_default_interpreter_is_inert(self):
        """Test that an imported file's interpreters.default is ignored (root-file only)."""
        with TemporaryDirectory() as tmpdir:
            imported_path = Path(tmpdir) / "build.yaml"
            imported_path.write_text("""
interpreters:
  default: zsh-i
  zsh-i:
    cmd: zsh
tasks:
  compile:
    cmd: echo compile
""")
            recipe_path = Path(tmpdir) / "tasktree.yaml"
            recipe_path.write_text("""
imports:
  - file: build.yaml
    as: build
tasks:
  main:
    cmd: echo main
""")
            recipe = parse_recipe(recipe_path)

            self.assertEqual(recipe.default_interpreter, "")


class TestRunnerTemplateRefsCheck(unittest.TestCase):
    """Direct tests of the per-task-reference restriction for runner defs."""

    def test_accepts_allowed_namespaces(self):
        from tasktree.parser import check_runner_template_refs

        config = {
            "volumes": ["{{ tt.project_root }}:/workspace"],
            "env_vars": {"HOME_DIR": "{{ tt.user_home }}", "MODE": "{{ env.MODE }}"},
            "working_dir": "{{ var.build_dir }}",
        }
        check_runner_template_refs(config, "Runner 'docker'")  # Must not raise

    def test_rejects_arg_reference(self):
        from tasktree.parser import check_runner_template_refs

        config = {"volumes": ["{{ arg.mount }}:/data"]}
        with self.assertRaises(ValueError) as ctx:
            check_runner_template_refs(config, "Runner 'docker'")
        self.assertIn("Runner 'docker'", str(ctx.exception))
        self.assertIn("arg.mount", str(ctx.exception))
        self.assertIn("shared across tasks", str(ctx.exception))

    def test_rejects_dep_and_self_references(self):
        from tasktree.parser import check_runner_template_refs

        config = {
            "dockerfile": "{{ dep.build.outputs.dockerfile }}",
            "context": "{{ self.inputs.ctx }}",
        }
        with self.assertRaises(ValueError) as ctx:
            check_runner_template_refs(config, "Runner 'docker'")
        self.assertIn("dep.build.outputs.dockerfile", str(ctx.exception))
        self.assertIn("self.inputs.ctx", str(ctx.exception))

    def test_rejects_per_task_tt_builtins(self):
        from tasktree.parser import check_runner_template_refs

        for name in ("task_name", "working_dir", "timestamp", "timestamp_unix"):
            config = {"env_vars": {"X": f"{{{{ tt.{name} }}}}"}}
            with self.assertRaises(ValueError, msg=f"tt.{name} not rejected") as ctx:
                check_runner_template_refs(config, "Runner 'docker'")
            self.assertIn(f"tt.{name}", str(ctx.exception))

    def test_error_lists_allowed_alternatives(self):
        from tasktree.parser import check_runner_template_refs

        with self.assertRaises(ValueError) as ctx:
            check_runner_template_refs({"ports": ["{{ arg.port }}:80"]}, "Runner 'r'")
        message = str(ctx.exception)
        for allowed in ("var.*", "env.*", "tt.project_root", "tt.recipe_dir",
                        "tt.user_home", "tt.user_name"):
            self.assertIn(allowed, message)


class TestRenderStaticFields(unittest.TestCase):
    """
    Descriptions and argument specs cannot depend on the invocation, so
    they are rendered early and once (schema pipeline slice 10c) rather
    than at the point of use the way patterns are.
    """

    def test_renders_a_filter_in_a_default(self):
        spec = {"name": {"default": "{{ var.tag | lower }}"}}

        self.assertEqual(
            render_arg_spec(spec, {"tag": "RELEASE"}),
            {"name": {"default": "release"}},
        )

    def test_renders_each_choice(self):
        spec = {"name": {"choices": ["{{ var.tag | lower }}", "debug"]}}

        self.assertEqual(
            render_arg_spec(spec, {"tag": "RELEASE"}),
            {"name": {"choices": ["release", "debug"]}},
        )

    def test_a_choice_that_needs_a_running_task_is_reported(self):
        templates = {"indirect": "{{ self.inputs.src }}"}
        for template, named in (
            ("{{ arg.other }}", "arg.other"),
            ("{{ self.inputs.src }}", "self.inputs.src"),
            ("{{ dep.build.outputs.app }}", "dep.build.outputs.app"),
            ("{{ var.indirect }}", "self.inputs.src"),
        ):
            with self.subTest(template=template):
                with self.assertRaisesRegex(
                    ValueError, f"Task 'build', argument 'mode': {named} cannot be used"
                ):
                    render_arg_spec(
                        {"mode": {"choices": ["other", template]}},
                        {},
                        {},
                        "Task 'build'",
                        templates,
                    )

    def test_leaves_values_that_are_not_strings(self):
        spec = {"replicas": {"type": "int", "min": 1, "max": 100}}

        self.assertEqual(render_arg_spec(spec, {}), spec)

    def test_a_default_that_needs_a_running_task_is_reported_when_it_is_used(self):
        for named in ("arg.other", "self.inputs.src", "dep.build.outputs.app"):
            with self.subTest(named=named):
                default = "{{ %s }}" % named
                spec = parse_arg_spec(
                    render_arg_spec({"mode": {"default": default}}, {}, {}, "Task 'build'")
                )
                self.assertEqual(spec.default, default)
                with self.assertRaisesRegex(
                    ValueError, f"argument 'mode': Task 'build': {named} cannot be used"
                ):
                    spec.usable_default()

    def test_renders_a_host_builtin(self):
        """
        tt.* names that describe the host and the project need neither a
        task nor a run, so they resolve here like any other namespace.
        """
        builtins = host_builtin_variables(Path("/projects/app"), Path("/projects/app/tasktree.yaml"))
        spec = {"where": {"default": "{{ tt.project_root }}/out"}}

        rendered = render_arg_spec(spec, {}, builtins, "Task 'build'")

        self.assertEqual(
            rendered["where"]["default"],
            f"{builtins['project_root']}/out",
        )

    def test_renders_the_task_name(self):
        """
        A description or argument spec belongs to one known task, unlike a
        runner definition, so tt.task_name is available to it.
        """
        self.assertEqual(
            render_static_value(
                "Builds {{ tt.task_name }}", {}, {"task_name": "build"}, "Task 'build'"
            ),
            "Builds build",
        )

    def test_a_builtin_that_needs_a_run_is_reported(self):
        """
        Passing it through would mean handing the shell a literal
        {{ tt.working_dir }} and calling that success.
        """
        spec = {"where": {"default": "{{ tt.working_dir }}"}}

        rendered = parse_arg_spec(render_arg_spec(spec, {}, {}, "Task 'build'"))
        with self.assertRaises(ValueError) as cm:
            rendered.usable_default()

        message = str(cm.exception)
        self.assertIn("tt.working_dir", message)
        self.assertIn("Task 'build'", message)
        self.assertIn("tt.project_root", message)  # names what IS allowed

    def test_a_volatile_builtin_is_reported(self):
        """
        tt.timestamp is deliberately not available: an argument default that
        changed on every run would change the task's arguments, and so
        re-run it every time.
        """
        with self.assertRaises(ValueError) as cm:
            render_static_value("{{ tt.timestamp }}", {}, {}, "Task 'build'")

        self.assertIn("tt.timestamp", str(cm.exception))

    @unittest.skipIf(
        platform.system() == "Windows", "os.getuid/getgid do not exist on Windows"
    )
    def test_renders_the_host_user_ids(self):
        builtins = host_builtin_variables(Path.cwd(), Path.cwd() / "tasktree.yaml")

        self.assertEqual(
            render_static_value("{{ tt.uid }}:{{ tt.gid }}", {}, builtins),
            f"{builtins['uid']}:{builtins['gid']}",
        )

    def test_renders_an_environment_reference(self):
        spec = {"name": {"default": "{{ env.TT_TAG }}"}}

        with patch.dict(os.environ, {"TT_TAG": "from-env"}):
            self.assertEqual(
                render_arg_spec(spec, {}), {"name": {"default": "from-env"}}
            )

    def test_renders_a_description(self):
        self.assertEqual(
            render_static_value("Builds {{ var.product | upper }}", {"product": "tt"}),
            "Builds TT",
        )


class TestLoadRecipe(unittest.TestCase):
    """
    Test naming a recipe's tasks and imports without parsing it fully.
    """

    def names_for(self, files: dict[str, str]):
        with TemporaryDirectory() as tmpdir:
            for name, content in files.items():
                (Path(tmpdir) / name).write_text(content)
            loaded = load_recipe(MagicMock(), str(Path(tmpdir) / "tasktree.yaml"))
            return loaded.task_names(), loaded.labels()

    def test_names_tasks_and_labels_at_every_level(self):
        names = self.names_for(
            {
                "tasktree.yaml": "imports:\n  - file: foo.yaml\n    as: foo\n",
                "foo.yaml": "imports:\n  - file: bar.yaml\n    as: bar\n",
                "bar.yaml": "tasks:\n  x:\n    cmd: echo x\n",
            }
        )

        self.assertEqual(names, ({"foo.bar.x"}, {"foo", "foo.bar"}))

    def test_empty_recipe_names_nothing(self):
        self.assertEqual(self.names_for({"tasktree.yaml": ""}), (set(), set()))


if __name__ == "__main__":
    unittest.main()
