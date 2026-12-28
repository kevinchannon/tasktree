"""
Which parts of a template are code, and which are text Jinja hands back.

Tasktree rewrites a few things in templates before Jinja sees them: an
import namespaces its ``var.*`` references, and the renderer rewrites
``self.`` (a name Jinja reserves) and the dotted ``dep.<task>.outputs.<name>``
into forms Jinja can evaluate. Those rewrites changed *text*, so they
reached into places Jinja never evaluates and altered what the author
wrote: a string literal such as ``{{ "see var.x" }}``, or the contents of a
``{% raw %}`` block.

This module answers the question the rewrites need to ask first -- which
spans of the text will Jinja actually evaluate -- so a rewrite can leave
everything else alone. It deliberately does not use Jinja's own parser: an
AST can say what a template *means* but not where in the source each name
sat, and rebuilding source from an AST would rewrite far more than the few
names in question.

**It is still a scanner, not Jinja**, and the limits that follow from that
are worth knowing:

- It sees *where* names are, not what they mean, so a name bound to one of
  the rewritten prefixes escapes the rewrite: ``{% set s = self %}`` and
  then ``{{ s.inputs.x }}`` is never rewritten, and will not resolve.
- A block's end is found by scanning past string literals, which is better
  than a plain regex but not Jinja's lexer; a construct that closes a block
  some other way would confuse it.
- It knows the delimiters Jinja is configured with here. Changing them
  would mean changing this module too.

None of these is reachable from a recipe today, and each would fail loudly
rather than silently if it were.
"""

import re
from typing import Callable, Match, Pattern

# A block opens with {{ or {%. Jinja comments ({# ... #}) are not here on
# purpose: nothing inside a comment is evaluated, so nothing in one is
# rewritten, which is also what the old regex did by accident.
_BLOCK_START = re.compile(r"\{\{|\{%|\{#")
_BLOCK_END = {"{{": "}}", "{%": "%}", "{#": "#}"}
# A comment is never evaluated, so its contents are not scanned at all -- not
# merely left out of the spans. Scanning them would let an unterminated quote
# inside a comment swallow the rest of the template, and the real reference
# after it would be missed.
_COMMENT = "{#"
_QUOTES = ("'", '"')
# Jinja's whitespace-control markers sit inside the delimiters: {%- raw -%},
# {{- x -}}, and the + forms. They are not part of the keyword or the
# expression, and reading the keyword off a body of "- raw -" gave "-", so a
# raw block spelled that way was never recognised.
_WHITESPACE_CONTROL = "-+"


def holds_a_template(text: str) -> bool:
    """Whether Jinja would find anything to fill in, or a comment to remove."""
    return _BLOCK_START.search(text) is not None


def _skip_string(text: str, start: int) -> int:
    """
    The index just past the string literal that opens at ``start``.

    Args:
    text: The template text
    start: Index of the opening quote

    Returns:
    The index after the closing quote, or len(text) if it is unterminated
    """
    quote = text[start]
    i = start + 1
    while i < len(text):
        if text[i] == "\\":
            i += 2
            continue
        if text[i] == quote:
            return i + 1
        i += 1
    return len(text)


def _without_whitespace_control(text: str, start: int, end: int) -> tuple[int, int]:
    """
    The block's body with Jinja's whitespace-control markers left out.

    ``{%- raw -%}`` and ``{{- x -}}`` carry a ``-`` or ``+`` just inside the
    delimiter. It is not code, so it is not part of a code span.

    Args:
    text: The template text
    start: Index just past the opening delimiter
    end: Index of the closing delimiter

    Returns:
    The narrowed (start, end)
    """
    if start < end and text[start] in _WHITESPACE_CONTROL:
        start += 1
    if end > start and text[end - 1] in _WHITESPACE_CONTROL:
        end -= 1
    return start, end


def _block_code_spans(text: str, start: int, end: int) -> list[tuple[int, int]]:
    """
    The code spans inside one block, with its string literals removed.

    Args:
    text: The template text
    start: Index just past the block's opening delimiter
    end: Index of the block's closing delimiter

    Returns:
    (start, end) index pairs covering the block's code
    """
    spans = []
    cursor = start
    i = start
    while i < end:
        if text[i] in _QUOTES:
            if i > cursor:
                spans.append((cursor, i))
            i = min(_skip_string(text, i), end)
            cursor = i
            continue
        i += 1
    if cursor < end:
        spans.append((cursor, end))
    return spans


def code_spans(text: str) -> list[tuple[int, int]]:
    """
    The spans of ``text`` that Jinja will evaluate as code.

    Everything outside a ``{{ ... }}`` or ``{% ... %}`` block is literal
    output, a comment is never evaluated, a string literal inside a block is
    data, and the contents of ``{% raw %}...{% endraw %}`` are handed back
    verbatim however much they look like a template.

    A block's end is found *after* skipping its string literals, so a
    delimiter inside a literal -- ``{{ "}}" }}`` -- does not end the block
    early.

    Args:
    text: Template text, which may contain no blocks at all

    Returns:
    (start, end) index pairs, in order and non-overlapping
    """
    spans: list[tuple[int, int]] = []
    position = 0
    in_raw = False

    while True:
        match = _BLOCK_START.search(text, position)
        if match is None:
            return spans

        opening = match.group(0)
        body_start = match.end()
        closing = _BLOCK_END[opening]

        if opening == _COMMENT:
            # A comment has no string semantics, so its end is just the next
            # "#}". Stepping over quotes here let an unterminated one inside
            # a comment swallow the rest of the template, losing every real
            # reference after it.
            i = text.find(closing, body_start)
            if i == -1:
                i = len(text)
        else:
            # Find the close, stepping over string literals so a delimiter
            # inside one is not mistaken for the end of the block.
            i = body_start
            while i < len(text):
                if text[i] in _QUOTES:
                    i = _skip_string(text, i)
                    continue
                if text.startswith(closing, i):
                    break
                i += 1
        if i >= len(text):
            # Unterminated block: Jinja will report it. Nothing after the
            # opening delimiter is safe to treat as code.
            return spans

        body = text[body_start:i].strip().strip(_WHITESPACE_CONTROL)
        keyword = body.split(None, 1)[0] if body.strip() else ""

        if opening == _COMMENT:
            position = i + len(closing)
            continue

        code_start, code_end = _without_whitespace_control(text, body_start, i)

        if in_raw:
            # Between the tags everything is literal, blocks included. The
            # tag that closes it is code again, like the one that opened it
            # -- and only a statement closes it, as only a statement opened
            # it: `{{ endraw }}` inside a raw block is literal text, and
            # taking it for the close let the rest of the block be rewritten.
            if opening == "{%" and keyword == "endraw":
                in_raw = False
                spans.extend(_block_code_spans(text, code_start, code_end))
        else:
            spans.extend(_block_code_spans(text, code_start, code_end))
            if opening == "{%" and keyword == "raw":
                in_raw = True

        position = i + len(closing)


def sub_in_code(pattern: Pattern[str], repl: str | Callable, text: str) -> str:
    """
    Apply a substitution only where Jinja will evaluate the text.

    A drop-in replacement for ``pattern.sub(repl, text)`` for the rewrites
    that must not touch what the author wrote: the same substitution, run
    over each code span and nowhere else.

    Args:
    pattern: The pattern to replace
    repl: Replacement string or function, as ``re.sub`` takes
    text: The template text

    Returns:
    The text with the substitution applied within its code spans
    """
    spans = code_spans(text)
    if not spans:
        return text

    out = []
    cursor = 0
    for start, end in spans:
        out.append(text[cursor:start])
        out.append(pattern.sub(repl, text[start:end]))
        cursor = end
    out.append(text[cursor:])
    return "".join(out)


def sub_expressions(
    pattern: Pattern[str], repl: Callable[[Match[str]], str], text: str
) -> str:
    """
    ``pattern.sub`` for a pattern that matches a whole ``{{ ... }}``.

    ``sub_in_code`` works inside the braces, so it can never match one. Only
    expressions Jinja will evaluate are replaced.

    Args:
    pattern: Matches an expression, braces included
    repl: Returns the replacement for a match
    text: The template text

    Returns:
    The text with those expressions replaced
    """
    spans = code_spans(text)

    def replace(match: Match[str]) -> str:
        evaluated = any(match.start() < start < match.end() for start, _ in spans)
        return repl(match) if evaluated else match.group(0)

    return pattern.sub(replace, text)
