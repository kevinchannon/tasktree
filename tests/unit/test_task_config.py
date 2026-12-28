"""
Unit tests for the per-task config object builder.
"""

import unittest

from tasktree.rendering import render
from tasktree.task_config import (
    build_dependency_arg_config,
    build_runner_config,
    build_task_config,
)


class TestBuildTaskConfigNamespaces(unittest.TestCase):
    """The config object exposes each namespace under its key."""

    def test_var_namespace(self):
        config = build_task_config(variables={"target": "prod"})
        self.assertEqual(config["var"]["target"], "prod")

    def test_arg_namespace(self):
        config = build_task_config(args={"mode": "debug"})
        self.assertEqual(config["arg"]["mode"], "debug")

    def test_tt_namespace(self):
        config = build_task_config(builtins={"project_root": "/proj"})
        self.assertEqual(config["tt"]["project_root"], "/proj")

    def test_env_namespace_from_explicit_mapping(self):
        config = build_task_config(env={"USER": "alice"})
        self.assertEqual(config["env"]["USER"], "alice")

    def test_env_defaults_to_os_environ_snapshot(self):
        config = build_task_config()
        # PATH is reliably present in the test environment
        self.assertIn("PATH", config["env"])

    def test_unset_env_var_raises_actionable_error(self):
        config = build_task_config(env={})
        with self.assertRaises(ValueError) as ctx:
            render("{{ env.NOPE_XYZ }}", config)
        message = str(ctx.exception)
        self.assertIn("NOPE_XYZ", message)
        self.assertIn("not set", message)

    def test_all_namespaces_present_even_when_empty(self):
        config = build_task_config()
        for key in ("var", "arg", "env", "tt"):
            self.assertIn(key, config)


class TestBuildTaskConfigRendersEndToEnd(unittest.TestCase):
    """The assembled config renders correctly via the renderer."""

    def test_renders_across_namespaces(self):
        config = build_task_config(
            variables={"name": "app"},
            args={"v": "1.0"},
            builtins={"task_name": "build"},
            env={"USER": "alice"},
        )
        result = render(
            "{{ tt.task_name }}:{{ var.name }}:{{ arg.v }}:{{ env.USER }}", config
        )
        self.assertEqual(result, "build:app:1.0:alice")


class TestDepNamespace(unittest.TestCase):
    """The dep namespace exposes dependency outputs and errors helpfully."""

    def test_dep_namespace_present_when_empty(self):
        config = build_task_config()
        self.assertIn("dep", config)

    def test_renders_dependency_output(self):
        config = build_task_config(
            dep_outputs={"build": {"bundle": "dist/app.js"}}
        )
        result = render("deploy {{ dep.build.outputs.bundle }}", config)
        self.assertEqual(result, "deploy dist/app.js")

    def test_unknown_dependency_raises_actionable_error(self):
        config = build_task_config(dep_outputs={"build": {"bundle": "x"}})
        with self.assertRaises(ValueError) as ctx:
            render("{{ dep.missing.outputs.bundle }}", config)
        message = str(ctx.exception)
        self.assertIn("missing", message)
        self.assertIn("not a dependency", message)

    def test_unknown_output_raises_actionable_error(self):
        config = build_task_config(dep_outputs={"build": {"bundle": "x"}})
        with self.assertRaises(ValueError) as ctx:
            render("{{ dep.build.outputs.nope }}", config)
        message = str(ctx.exception)
        self.assertIn("nope", message)
        self.assertIn("bundle", message)  # lists available outputs

    def test_namespaced_dependency_renders(self):
        config = build_task_config(
            dep_outputs={"build.compile": {"bundle": "dist/app.js"}}
        )
        result = render("{{ dep.build.compile.outputs.bundle }}", config)
        self.assertEqual(result, "dist/app.js")

    def test_multiple_dependencies(self):
        config = build_task_config(
            dep_outputs={
                "build": {"bundle": "dist/app.js"},
                "assets": {"css": "dist/app.css"},
            }
        )
        result = render(
            "{{ dep.build.outputs.bundle }} {{ dep.assets.outputs.css }}", config
        )
        self.assertEqual(result, "dist/app.js dist/app.css")


class TestSelfNamespace(unittest.TestCase):
    """The self namespace exposes the task's own inputs/outputs."""

    def test_self_namespace_present_when_empty(self):
        config = build_task_config()
        self.assertIn("self", config)
        self.assertIn("inputs", config["self"])
        self.assertIn("outputs", config["self"])

    def test_named_input_renders(self):
        config = build_task_config(inputs_named={"src": "main.c"})
        self.assertEqual(render("{{ self.inputs.src }}", config), "main.c")

    def test_named_output_renders(self):
        config = build_task_config(outputs_named={"bin": "out/app"})
        self.assertEqual(render("{{ self.outputs.bin }}", config), "out/app")

    def test_positional_input_renders(self):
        config = build_task_config(inputs_indexed=["a.txt", "b.txt"])
        self.assertEqual(render("{{ self.inputs.0 }}", config), "a.txt")
        self.assertEqual(render("{{ self.inputs.1 }}", config), "b.txt")

    def test_named_and_positional_in_one_template(self):
        config = build_task_config(
            task_name="copy",
            inputs_named={"src": "*.txt"},
            inputs_indexed=["*.txt"],
            outputs_indexed=["out/result.txt"],
        )
        result = render(
            "cp {{ self.inputs.src }} {{ self.outputs.0 }}", config
        )
        self.assertEqual(result, "cp *.txt out/result.txt")

    def test_missing_named_input_raises_actionable_error(self):
        config = build_task_config(
            task_name="build", inputs_named={"src": "main.c"}
        )
        with self.assertRaises(ValueError) as ctx:
            render("{{ self.inputs.nope }}", config)
        message = str(ctx.exception)
        self.assertIn("build", message)
        self.assertIn("nope", message)
        self.assertIn("src", message)  # lists available

    def test_positional_index_out_of_bounds_raises_error(self):
        config = build_task_config(task_name="build", inputs_indexed=["a.txt"])
        with self.assertRaises(ValueError) as ctx:
            render("{{ self.inputs.5 }}", config)
        self.assertIn("indices 0-0", str(ctx.exception))

    def test_positional_index_with_no_inputs_raises_error(self):
        config = build_task_config(task_name="build")
        with self.assertRaises(ValueError) as ctx:
            render("{{ self.inputs.0 }}", config)
        self.assertIn("no inputs defined", str(ctx.exception))


class TestExportedArgs(unittest.TestCase):
    """Exported arguments are not available for template substitution."""

    def test_regular_arg_still_renders(self):
        config = build_task_config(args={"mode": "debug"}, exported_args={"token"})
        self.assertEqual(render("{{ arg.mode }}", config), "debug")

    def test_referencing_exported_arg_raises_actionable_error(self):
        config = build_task_config(args={}, exported_args={"token"})
        with self.assertRaises(ValueError) as ctx:
            render("{{ arg.token }}", config)
        message = str(ctx.exception)
        self.assertIn("token", message)
        self.assertIn("exported", message)


class TestMissingArguments(unittest.TestCase):
    """Jinja decides whether a missing argument matters; the message is ours."""

    def _render(self, text: str, **args) -> str:
        config = build_task_config(args=args, exported_args={"token"})
        return render(text, config, "main")

    def test_the_arguments_that_exist_are_listed(self):
        for text in ("{{ arg.typo }}", "{{ arg.typo | upper }}", "{{ arg.typo.x }}"):
            with self.subTest(text=text):
                with self.assertRaises(ValueError) as ctx:
                    self._render(text, b=1, a=2)
                self.assertEqual(
                    str(ctx.exception),
                    "Undefined variable in task 'main': "
                    "Argument 'typo' is not defined. Available: a, b",
                )

    def test_a_task_without_arguments_says_so(self):
        with self.assertRaisesRegex(ValueError, r"Available: \(none\)$"):
            self._render("{{ arg.typo }}")

    def test_a_template_can_allow_for_a_missing_argument(self):
        for text, expected in (
            ("{{ arg.x | default('y') }}", "y"),
            ("{% if arg.x is defined %}yes{% else %}no{% endif %}", "no"),
            ("{% if false %}{{ arg.x }}{% endif %}done", "done"),
        ):
            with self.subTest(text=text):
                self.assertEqual(self._render(text), expected)

    def test_default_does_not_hide_that_an_argument_is_exported(self):
        with self.assertRaisesRegex(ValueError, "exported"):
            self._render("{{ arg.token | default('y') }}")


class TestNamesLikePythonMethods(unittest.TestCase):
    """A name is looked up as a name, even if ``dict`` has a method called that."""

    METHODS = [name for name in dir(dict) if not name.startswith("_")]

    def test_every_namespace_finds_its_own_names(self):
        values = {name: f"my {name}" for name in self.METHODS}
        config = build_task_config(
            variables=values | {f"lib.{name}": f"lib {name}" for name in values},
            args=values,
            env=values,
            builtins=values,
            dep_outputs={name: values for name in values},
            inputs_named=values,
            outputs_named=values,
        )
        for name in self.METHODS:
            for reference, expected in (
                (f"var.{name}", f"my {name}"),
                (f"var.lib.{name}", f"lib {name}"),
                (f"arg.{name}", f"my {name}"),
                (f"env.{name}", f"my {name}"),
                (f"tt.{name}", f"my {name}"),
                (f"dep.{name}.outputs.{name}", f"my {name}"),
                (f"self.inputs.{name}", f"my {name}"),
                (f"self.outputs.{name}", f"my {name}"),
            ):
                with self.subTest(reference=reference):
                    text = f"{{{{ {reference} }}}}"
                    self.assertEqual(render(text, config), expected)

    def test_one_that_does_not_exist_is_missing_like_any_other(self):
        config = build_task_config()
        for namespace in ("var", "arg", "env", "tt"):
            with self.subTest(namespace=namespace):
                with self.assertRaisesRegex(ValueError, "'items' is not (defined|set)"):
                    render(f"{{{{ {namespace}.items }}}}", config)
        self.assertEqual(render("{{ arg.items | default('y') }}", config), "y")

    def test_a_task_has_only_inputs_and_outputs(self):
        config = build_task_config(dep_outputs={"build": {"app": "a.out"}})
        for name in ("items", "typo"):
            for task, available in (
                ("self", "self.inputs, self.outputs"),
                ("dep.build", "dep.build.outputs"),
            ):
                with self.subTest(reference=f"{task}.{name}"):
                    with self.assertRaisesRegex(
                        ValueError,
                        f"'{task}.{name}' is not defined. Available: {available}$",
                    ):
                        render(f"{{{{ {task}.{name} }}}}", config)

    def test_methods_of_a_value_can_still_be_used(self):
        config = build_task_config(args={"name": "ab"}, variables={"lib.name": "cd"})
        text = "{{ arg.name.upper() }}{{ var.lib.name.upper() }}"
        self.assertEqual(render(text, config), "ABCD")


class TestVariablesFromImports(unittest.TestCase):
    """Imported variables keep the dotted name that merging gives them."""

    def _render(self, text: str, **variables: str) -> str:
        names = {name.replace("__", "."): v for name, v in variables.items()}
        return render(text, build_task_config(variables=names))

    def test_one_with_the_same_name_as_a_root_variable_keeps_its_value(self):
        for reference, expected in (
            ("var.n", "root"),
            ("var.a.n", "imported"),
            ("var.a.b.n", "nested"),
        ):
            with self.subTest(reference=reference):
                text = f"{{{{ {reference} }}}}"
                result = self._render(text, n="root", a__n="imported", a__b__n="nested")
                self.assertEqual(result, expected)

    def test_a_variable_named_like_an_import_keeps_its_value(self):
        self.assertEqual(self._render("{{ var.a }}", a="root", a__n="x"), "root")

    def test_the_names_in_an_import_are_its_own(self):
        for name, expected in (("n", "false"), ("m", "true")):
            with self.subTest(name=name):
                text = f"{{{{ '{name}' in var.a }}}}"
                self.assertEqual(self._render(text, n="root", a__m="x"), expected)

    def test_a_root_variable_is_not_found_under_an_import(self):
        with self.assertRaisesRegex(ValueError, "Variable 'a.n' is not defined"):
            self._render("{{ var.a.n }}", n="root", a__other="imported")


class TestMissingEnvironmentVariables(unittest.TestCase):
    """The same rule as for arguments."""

    def test_an_unset_one_is_named_without_listing_the_others(self):
        config = build_task_config(env={"OTHER": "x"})
        with self.assertRaises(ValueError) as ctx:
            render("{{ env.NOPE }}", config)
        self.assertEqual(
            str(ctx.exception),
            "Undefined variable: Environment variable 'NOPE' is not set",
        )

    def test_a_template_can_allow_for_an_unset_one(self):
        config = build_task_config(env={"SET": "x", "EMPTY": ""})
        for text, expected in (
            ("{{ env.NOPE | default('y') }}", "y"),
            ("{{ env.SET | default('y') }}", "x"),
            ("{{ env.EMPTY | default('y') }}", ""),
            ("{% if env.NOPE is defined %}yes{% else %}no{% endif %}", "no"),
        ):
            with self.subTest(text=text):
                self.assertEqual(render(text, config), expected)


class TestMissingBuiltinVariables(unittest.TestCase):
    """The same rule as for arguments, wherever built-in variables are given."""

    def setUp(self):
        builtins = {"uid": "501", "gid": "20"}
        self.configs = {
            "task": build_task_config(builtins=builtins),
            "runner": build_runner_config(builtins=builtins),
            "dependency argument": build_dependency_arg_config(
                variables={}, args={}, exported_args=set(), builtins=builtins
            ),
        }

    def test_the_built_in_variables_that_exist_are_listed(self):
        for field, config in self.configs.items():
            with self.subTest(field=field), self.assertRaisesRegex(
                ValueError,
                "Built-in variable 'typo' is not defined. Available: gid, uid$",
            ):
                render("{{ tt.typo }}", config)

    def test_a_template_can_allow_for_a_missing_one(self):
        for field, config in self.configs.items():
            with self.subTest(field=field):
                text = "{{ tt.typo | default('1000') }}:{{ tt.uid }}"
                self.assertEqual(render(text, config), "1000:501")

class TestVariablesInTheRunnerContext(unittest.TestCase):
    def test_a_variable_is_available(self):
        config = build_runner_config(variables={"tag": "3.12"}, builtins={})
        self.assertEqual(render("{{ var.tag }}", config), "3.12")

    def test_a_name_that_does_not_exist_is_explained(self):
        for variables in ({"tag": "3.12"}, None):
            with self.subTest(variables=variables), self.assertRaisesRegex(
                ValueError, "Variable 'typo' is not defined"
            ):
                config = build_runner_config(variables=variables, builtins={})
                render("{{ var.typo }}", config)


class TestPythonInternalsAreOutOfReach(unittest.TestCase):
    """A namespace gives a template its names, and no way in to Python."""

    def test_the_attributes_of_a_namespace_are_not_available(self):
        config = build_task_config(
            variables={"x": "1"}, args={"x": "1"}, builtins={"x": "1"}, env={"x": "1"}
        )
        for namespace in ("var", "arg", "tt", "env"):
            for template in (
                "{{ %s.__class__ }}",
                "{{ %s.__init__ }}",
                "{{ %s['__class__'] }}",
                "{{ %s | attr('__class__') }}",
            ):
                text = template % namespace
                with self.subTest(text=text), self.assertRaises(ValueError):
                    render(text, config)


if __name__ == "__main__":
    unittest.main()
