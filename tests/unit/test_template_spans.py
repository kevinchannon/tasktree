"""Tests for telling a template's code apart from its text."""

import re
import unittest

from tasktree.template_spans import code_spans, sub_in_code

VAR = re.compile(r"\bvar\.")


def marked(text: str) -> str:
    """The text with its code spans bracketed, for readable assertions."""
    out = []
    cursor = 0
    for start, end in code_spans(text):
        out.append(text[cursor:start])
        out.append("[" + text[start:end] + "]")
        cursor = end
    out.append(text[cursor:])
    return "".join(out)


class TestCodeSpans(unittest.TestCase):
    def test_text_with_no_blocks_has_no_code(self):
        self.assertEqual(code_spans("echo hello"), [])

    def test_an_expression_block_is_code(self):
        self.assertEqual(marked("echo {{ var.x }}!"), "echo {{[ var.x ]}}!")

    def test_a_statement_block_is_code(self):
        self.assertEqual(marked("{% if var.x %}a{% endif %}"),
                         "{%[ if var.x ]%}a{%[ endif ]%}")

    def test_a_string_literal_is_not_code(self):
        self.assertEqual(marked('{{ "var.x" }}'), '{{[ ]"var.x"[ ]}}')

    def test_code_either_side_of_a_literal_is_code(self):
        self.assertEqual(
            marked('{{ var.a ~ "var.b" ~ var.c }}'),
            '{{[ var.a ~ ]"var.b"[ ~ var.c ]}}',
        )

    def test_single_and_double_quotes_both_count(self):
        self.assertEqual(marked("{{ 'var.x' }}"), "{{[ ]'var.x'[ ]}}")

    def test_an_escaped_quote_does_not_end_a_literal(self):
        self.assertEqual(marked(r'{{ "a\"var.x" }}'), r'{{[ ]"a\"var.x"[ ]}}')

    def test_a_comment_is_not_code(self):
        self.assertEqual(code_spans("{# var.x #}"), [])

    def test_a_raw_block_holds_no_code(self):
        """Its contents are handed back verbatim, blocks included."""
        self.assertEqual(
            marked("{% raw %}{{ var.x }}{% endraw %}"),
            "{%[ raw ]%}{{ var.x }}{%[ endraw ]%}",
        )

    def test_code_after_a_raw_block_is_code_again(self):
        self.assertEqual(
            marked("{% raw %}{{ var.a }}{% endraw %}{{ var.b }}"),
            "{%[ raw ]%}{{ var.a }}{%[ endraw ]%}{{[ var.b ]}}",
        )

    def test_a_delimiter_inside_a_literal_does_not_end_the_block(self):
        self.assertEqual(marked('{{ "}}" ~ var.x }}'), '{{[ ]"}}"[ ~ var.x ]}}')

    def test_an_unterminated_block_yields_no_code(self):
        """Jinja will report it; nothing here is safe to rewrite."""
        self.assertEqual(code_spans("{{ var.x"), [])


class TestSubInCode(unittest.TestCase):
    def test_it_substitutes_in_code(self):
        self.assertEqual(sub_in_code(VAR, "var.ns.", "{{ var.x }}"), "{{ var.ns.x }}")

    def test_it_leaves_a_literal_alone(self):
        self.assertEqual(sub_in_code(VAR, "var.ns.", '{{ "var.x" }}'), '{{ "var.x" }}')

    def test_it_leaves_a_raw_block_alone(self):
        self.assertEqual(
            sub_in_code(VAR, "var.ns.", "{% raw %}{{ var.x }}{% endraw %}"),
            "{% raw %}{{ var.x }}{% endraw %}",
        )

    def test_it_leaves_plain_text_alone(self):
        self.assertEqual(sub_in_code(VAR, "var.ns.", "echo var.x"), "echo var.x")

    def test_it_handles_both_in_one_string(self):
        self.assertEqual(
            sub_in_code(VAR, "var.ns.", '{{ var.a }} and {{ "var.b" }}'),
            '{{ var.ns.a }} and {{ "var.b" }}',
        )

    def test_a_replacement_function_works_too(self):
        self.assertEqual(
            sub_in_code(VAR, lambda m: "VAR.", "{{ var.x }}"), "{{ VAR.x }}"
        )


if __name__ == "__main__":
    unittest.main()
