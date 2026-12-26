"""
Unit tests for the Jinja2-based rendering module.
"""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tasktree.task_config import build_task_config
from tasktree.rendering import render


class TestRenderNamespaces(unittest.TestCase):
    """Rendering of the variable namespaces against a context object."""

    def test_renders_var_namespace(self):
        result = render("Hello {{ var.name }}", {"var": {"name": "world"}})
        self.assertEqual(result, "Hello world")

    def test_renders_arg_namespace(self):
        result = render("mode={{ arg.mode }}", {"arg": {"mode": "debug"}})
        self.assertEqual(result, "mode=debug")

    def test_renders_env_namespace(self):
        result = render("user={{ env.USER }}", {"env": {"USER": "alice"}})
        self.assertEqual(result, "user=alice")

    def test_renders_tt_namespace(self):
        result = render(
            "root={{ tt.project_root }}", {"tt": {"project_root": "/proj"}}
        )
        self.assertEqual(result, "root=/proj")

    def test_renders_simple_dep_output(self):
        context = {"dep": {"build": {"outputs": {"bundle": "dist/app.js"}}}}
        result = render("deploy {{ dep.build.outputs.bundle }}", context)
        self.assertEqual(result, "deploy dist/app.js")

    def test_renders_multiple_namespaces_in_one_template(self):
        context = {"var": {"target": "prod"}, "arg": {"v": "1.2.3"}}
        result = render("{{ var.target }}-{{ arg.v }}", context)
        self.assertEqual(result, "prod-1.2.3")

    def test_text_without_placeholders_is_unchanged(self):
        self.assertEqual(render("echo hello", {}), "echo hello")


class TestRenderValueCoercion(unittest.TestCase):
    """Rendered values follow Tasktree's string conventions."""

    def test_booleans_render_lowercase(self):
        self.assertEqual(render("{{ arg.flag }}", {"arg": {"flag": True}}), "true")
        self.assertEqual(render("{{ arg.flag }}", {"arg": {"flag": False}}), "false")

    def test_integers_render_as_strings(self):
        self.assertEqual(render("{{ arg.n }}", {"arg": {"n": 42}}), "42")

    def test_numeric_index_into_list(self):
        context = {"this": {"inputs": ["a.txt", "b.txt"]}}
        self.assertEqual(render("{{ this.inputs.0 }}", context), "a.txt")

    def test_non_string_input_returned_unchanged(self):
        self.assertEqual(render(5, {}), 5)
        self.assertIsNone(render(None, {}))


class TestSelfReservedWordTranslation(unittest.TestCase):
    """`self` is reserved in Jinja2 and is transparently aliased."""

    def test_self_namespace_renders_despite_reserved_word(self):
        context = {"self": {"inputs": {"src": "main.c"}}}
        self.assertEqual(render("{{ self.inputs.src }}", context), "main.c")

    def test_self_positional_renders(self):
        context = {"self": {"inputs": ["a", "b"]}}
        self.assertEqual(render("{{ self.inputs.1 }}", context), "b")

    def test_literal_word_self_outside_template_is_untouched(self):
        # "self." appearing in plain command text must not be rewritten
        self.assertEqual(render("echo self.test", {}), "echo self.test")


class TestNamespacedDepTranslation(unittest.TestCase):
    """Dotted (namespaced) dependency names render via subscript rewrite."""

    def test_simple_dep_name_still_renders(self):
        context = {"dep": {"build": {"outputs": {"x": "1"}}}}
        self.assertEqual(render("{{ dep.build.outputs.x }}", context), "1")

    def test_namespaced_dep_name_renders(self):
        context = {"dep": {"build.compile": {"outputs": {"bundle": "app.js"}}}}
        self.assertEqual(
            render("{{ dep.build.compile.outputs.bundle }}", context), "app.js"
        )

    def test_deeply_namespaced_dep_name_renders(self):
        context = {"dep": {"a.b.c": {"outputs": {"out": "/p"}}}}
        self.assertEqual(render("{{ dep.a.b.c.outputs.out }}", context), "/p")

    def test_literal_dep_text_outside_template_untouched(self):
        self.assertEqual(
            render("echo dep.build.outputs.x", {}), "echo dep.build.outputs.x"
        )


class TestRenderErrorTranslation(unittest.TestCase):
    """Jinja2 errors are translated into actionable Tasktree messages."""

    def test_undefined_variable_raises_value_error(self):
        with self.assertRaises(ValueError) as ctx:
            render("{{ var.missing }}", {"var": {}})
        self.assertIn("Undefined variable", str(ctx.exception))

    def test_undefined_variable_includes_task_name(self):
        with self.assertRaises(ValueError) as ctx:
            render("{{ var.missing }}", {"var": {}}, task_name="build")
        self.assertIn("build", str(ctx.exception))

    def test_malformed_template_raises_value_error(self):
        with self.assertRaises(ValueError) as ctx:
            render("{{ var.x", {"var": {"x": "y"}})
        self.assertIn("Malformed template", str(ctx.exception))

    def test_error_does_not_leak_jinja_internals(self):
        with self.assertRaises(ValueError) as ctx:
            render("{{ var.missing }}", {"var": {}})
        self.assertNotIn("jinja2", str(ctx.exception).lower())
        self.assertNotIn("Traceback", str(ctx.exception))


class TestSandboxing(unittest.TestCase):
    """
    Rendering runs in the tt process on the host, before any container is
    launched, so a template must never be able to reach Python itself. The
    prefix check on runner fields cannot help here: a payload that names no
    known prefix has nothing for it to match on.
    """

    def test_attribute_introspection_is_refused(self):
        with self.assertRaises(ValueError) as ctx:
            render("{{ ''.__class__.__mro__[1].__subclasses__() }}", {})
        self.assertIn("not permitted", str(ctx.exception))

    def test_dunder_access_on_a_value_is_refused(self):
        with self.assertRaises(ValueError) as ctx:
            render("{{ var.x.__class__ }}", {"var": {"x": "hello"}})
        self.assertIn("not permitted", str(ctx.exception))

    def test_refusal_does_not_leak_jinja_internals(self):
        with self.assertRaises(ValueError) as ctx:
            render("{{ ''.__class__ }}", {})
        message = str(ctx.exception)
        self.assertNotIn("jinja2", message.lower())
        self.assertNotIn("Traceback", message)

    def test_ordinary_string_methods_still_work(self):
        """The sandbox must not cost the templating users rely on."""
        self.assertEqual(render("{{ var.x.upper() }}", {"var": {"x": "hi"}}), "HI")

    def test_filters_and_conditionals_still_work(self):
        self.assertEqual(
            render("{{ var.a | upper if var.flag else var.b }}",
                   {"var": {"a": "x", "b": "y", "flag": "1"}}),
            "X",
        )


class TestARewrittenPrefixOnlyCountsAtTheStart(unittest.TestCase):
    """
    ``self`` and ``dep`` are rewritten because Jinja cannot take them as
    written. Both patterns began with ``\b``, which matches after a dot, so
    a path that merely passed through a *segment* called ``self`` or ``dep``
    was rewritten too -- ``{{ arg.self.x }}`` became ``{{ arg.this.x }}``.
    Same mistake, and same fix, as the var reference in template_refs.

    Raised in the PR #212 review.
    """

    def test_a_segment_called_self_is_left_alone(self):
        self.assertEqual(
            render("{{ arg.self.x }}", {"arg": {"self": {"x": "kept"}}}), "kept"
        )

    def test_a_segment_called_dep_is_left_alone(self):
        """
        Needs the full dep.<name>.outputs.<key> shape to match the pattern
        at all, which is why a weaker example proves nothing here.
        """
        context = {"var": {"dep": {"a": {"outputs": {"b": "kept"}}}}}
        self.assertEqual(render("{{ var.dep.a.outputs.b }}", context), "kept")

    def test_a_real_self_reference_still_resolves(self):
        config = build_task_config(
            task_name="t", inputs_named={"src": "a.txt"}
        )
        self.assertEqual(render("{{ self.inputs.src }}", config), "a.txt")

    def test_a_hyphenated_dependency_name_is_one_key(self):
        """
        Task names may contain hyphens, so `dep.a-b.outputs.x` names the
        task `a-b` -- it is not the subtraction a reader of the raw text
        might see. The rewrite to subscript form is what settles that, and
        this pins which reading wins.
        """
        config = build_task_config(
            task_name="t", dep_outputs={"a-b": {"bin": "out/app"}}
        )
        self.assertEqual(render("{{ dep.a-b.outputs.bin }}", config), "out/app")

    def test_a_namespaced_dependency_name_is_one_key(self):
        """
        A dotted task name is the whole key, however many segments it has:
        that is why the rewrite exists, since Jinja would otherwise read it
        as attribute access.
        """
        config = build_task_config(
            task_name="t", dep_outputs={"a.b.c": {"bin": "out/app"}}
        )
        self.assertEqual(
            render("{{ dep.a.b.c.outputs.bin }}", config), "out/app"
        )


class TestTheContextExposesValuesNotObjects(unittest.TestCase):
    """
    The sandbox stops a template reaching Python's internals, but it cannot
    stop it calling the public methods of whatever the context holds. An
    argument declared ``type: path`` arrived as a ``Path``, so
    ``{{ arg.p.unlink() }}`` deleted a file *while rendering* -- in the tt
    process, on the host, before any container is launched and whatever
    runner the task names. An imported recipe is as able to write that as
    the root one, which is the case the sandbox exists for.

    The fix is to hand the renderer values rather than objects. Raised in
    the PR #212 review.
    """

    def test_a_path_argument_cannot_be_called(self):
        with TemporaryDirectory() as tmp:
            victim = Path(tmp) / "victim.txt"
            victim.write_text("data")
            config = build_task_config(args={"p": victim})

            with self.assertRaises(ValueError):
                render("{{ arg.p.unlink() }}", config)

            self.assertTrue(victim.exists(), "rendering deleted the file")

    def test_a_path_argument_still_renders_as_its_path(self):
        config = build_task_config(args={"p": Path("/tmp/x")})

        self.assertEqual(render("{{ arg.p }}", config), str(Path("/tmp/x")))

    def test_numbers_keep_their_type_for_arithmetic(self):
        config = build_task_config(args={"n": 2})

        self.assertEqual(render("{{ arg.n + 1 }}", config), "3")

    def test_a_boolean_still_renders_lowercase(self):
        config = build_task_config(args={"flag": False})

        self.assertEqual(render("{{ arg.flag }}", config), "false")


class TestStringLiteralsInsideTemplates(unittest.TestCase):
    """
    A string literal in a template block is content, not a reference. The
    rewrites that make Tasktree's spellings valid Jinja -- ``self.`` to
    Jinja's reserved-name alias, and ``dep.<task>.outputs.<name>`` to
    subscript form -- work on the block's raw text, so they reach inside
    quotes too.

    Both rewrites now run only where Jinja will evaluate the text
    (``template_spans.sub_in_code``), so a literal reaches the renderer as
    the author wrote it. Before that they worked on whole blocks: one
    direction was silent -- ``{{ "note: self.value" }}`` rendered as
    ``note: this.value`` -- and the other was baffling, since the subscript
    rewrite landed inside the quotes and the template no longer parsed.
    """

    def test_a_literal_mentioning_self_is_not_rewritten(self):
        """Was silently corrupted: the reserved-name alias went in."""
        self.assertEqual(
            render('{{ "note: self.value" }}', {}), "note: self.value"
        )

    def test_a_literal_mentioning_a_dependency_output_is_not_rewritten(self):
        """
        This was the worse of the two: the subscript rewrite landed inside
        the quotes and the result would not parse, so a correctly written
        template was reported as malformed.
        """
        self.assertEqual(
            render('{{ "see dep.build.outputs.x" }}', {}),
            "see dep.build.outputs.x",
        )


if __name__ == "__main__":
    unittest.main()
