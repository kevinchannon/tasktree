"""
Jinja2-based template rendering for task definitions.

This module renders a task definition field (a string template) against a
single context object that holds all variable namespaces (var, arg, env, tt,
dep, self). It replaces the hand-rolled regex substitution in substitution.py.

Jinja2 errors are intercepted and translated into actionable, Tasktree-flavoured
messages. Users should never see a raw Jinja2 traceback.
"""

import json
import re
from collections.abc import Callable, Collection, Mapping
from typing import Any

from jinja2 import (
    StrictUndefined,
    TemplateError,
    TemplateSyntaxError,
    UndefinedError,
)
from jinja2.exceptions import SecurityError
from jinja2.sandbox import SandboxedEnvironment

from tasktree.template_refs import collect_template_refs
from tasktree.template_spans import sub_expressions, sub_in_code


def _finalize(value: Any) -> Any:
    """
    Coerce rendered values to Tasktree's string conventions.

    Booleans render as lowercase ``true``/``false`` to match YAML/shell
    conventions (Jinja2's default would be ``True``/``False``).
    """
    if isinstance(value, bool):
        return str(value).lower()
    return value


class Namespace(dict):
    """
    Names that a recipe's author chose, for a template to refer to.

    Jinja tries an object's Python attributes before its keys, so with a plain
    ``dict`` an argument called ``items`` would be filled in with a description
    of the ``dict.items`` method. The names in one of these are only ever
    looked up as keys. A subclass says what a missing one means.
    """


class _Environment(SandboxedEnvironment):
    def getattr(self, obj: Any, attribute: str) -> Any:
        if isinstance(obj, Namespace):
            return obj[attribute]
        return super().getattr(obj, attribute)


def _build_environment() -> SandboxedEnvironment:
    """
    Create the Jinja2 environment used for all task rendering.

    Sandboxed: rendering happens inside the tt process, on the host, before
    any container is launched, so a template that could reach Python's
    object graph would be running code with tt's own privileges -- from an
    imported recipe too, and for a task whose command would have run in a
    container. The runner-field prefix check cannot cover this, since a
    payload like ``{{ ''.__class__.__mro__ }}`` names no prefix for it to
    match.

    It bounds reach, not resources: ``{{ 'a' * 10**10 }}`` is still a
    template this will happily try to render, so the sandbox is not a
    denial-of-service boundary. A recipe that can make tt render arbitrary
    text can make it allocate, and an imported recipe is as able to do that
    as the root one.
    """
    return _Environment(
        undefined=StrictUndefined,
        finalize=_finalize,
        autoescape=False,
        keep_trailing_newline=True,
    )


_ENVIRONMENT = _build_environment()

# Jinja2 reserves ``self`` (it refers to the template's own block namespace), so
# the recipe-facing ``{{ self.inputs.x }}`` syntax must be rewritten to a
# non-reserved name before rendering. This rewrite is confined to this module;
# the rest of Tasktree (and the config object) keeps the logical name ``self``.
_RESERVED_ALIAS = "this"
# The lookbehind, not \b: \b matches after a dot, so `{{ arg.self.x }}`
# had its middle segment rewritten and became `arg.this.x`, which resolves
# to nothing. A prefix only counts at the start of a path.
_SELF_NAMESPACE = re.compile(r"(?<![\w.])self\.")

# Dependency task names may be namespaced with dots (e.g. ``build.compile``),
# which Jinja2 cannot dot-access. Rewrite ``dep.<name>.outputs.<output>`` to
# subscript form ``dep["<name>"].outputs.<output>`` so the full dotted name is
# treated as a single key. This also covers simple (un-namespaced) names.
# Anchored the same way, for the same reason. A path merely passing through
# a segment called `dep` kept working only because Jinja resolves subscript
# and attribute access alike, so the rewritten text happened to mean the
# same thing -- not something to rely on.
_DEP_OUTPUT = re.compile(
    r"(?<![\w.])dep\.([a-zA-Z_][a-zA-Z0-9_.-]*)\.outputs\.([a-zA-Z_][a-zA-Z0-9_]*)"
)


def _translate_reserved(text: str) -> str:
    """
    Rewrite recipe-facing syntax into valid Jinja2.

    Only what Jinja will evaluate is rewritten, so a string literal that
    happens to contain ``self.`` or ``dep.`` -- and anything inside a
    ``{% raw %}`` block -- reaches the renderer as the author wrote it.
    Rewriting whole blocks as text used to turn ``{{ "note: self.value" }}``
    into ``note: this.value``, and a literal naming a dependency output into
    a template that would not parse at all.
    """
    text = sub_in_code(_SELF_NAMESPACE, f"{_RESERVED_ALIAS}.", text)
    return sub_in_code(_DEP_OUTPUT, r'dep["\1"].outputs.\2', text)


def _quote_unusual_variable_names(text: str, variables: Mapping[str, Any]) -> str:
    """
    Rewrite ``var.my-name`` as ``var["my-name"]`` for the variables there are.

    A recipe can give a variable any name without a dot, but to Jinja that is
    ``var.my`` minus ``name``. Only the names of real variables are rewritten,
    so it is still a subtraction if there is no variable called ``my-name``.
    """
    unusual = [
        name
        for name in variables
        if not all(part.isidentifier() for part in name.split("."))
    ]
    if not unusual:
        return text
    longest_first = "|".join(map(re.escape, sorted(unusual, key=len, reverse=True)))
    pattern = re.compile(rf"(?<![\w.])var\s*\.\s*({longest_first})(?![\w-])")
    return sub_in_code(
        pattern, lambda match: f"var[{json.dumps(match[1], ensure_ascii=False)}]", text
    )


def _alias_reserved(context: dict[str, Any]) -> dict[str, Any]:
    """Expose the ``self`` namespace under the non-reserved alias."""
    if "self" not in context:
        return context
    return {**context, _RESERVED_ALIAS: context["self"]}


def render(text: str, context: dict[str, Any], task_name: str | None = None) -> str:
    """
    Render a template string against a context of variable namespaces.

    Args:
    text: Template string (may contain {{ ... }} placeholders)
    context: Mapping of namespace name (var, arg, env, tt, dep, self) to values
    task_name: Optional task name, used to make error messages actionable

    Returns:
    The rendered string

    Raises:
    ValueError: If the template references an undefined value or is malformed.
    The message is Tasktree-flavoured and never exposes Jinja2 internals.
    """
    if not isinstance(text, str):
        return text

    where = f" in task '{task_name}'" if task_name else ""

    text = _translate_reserved(text)
    text = _quote_unusual_variable_names(text, context.get("var") or {})
    context = _alias_reserved(context)

    try:
        template = _ENVIRONMENT.from_string(text)
        return template.render(context)
    except UndefinedError as e:
        raise ValueError(
            f"Undefined variable{where}: {_clean_message(str(e))}"
        ) from e
    except SecurityError as e:
        raise ValueError(
            f"Template{where} is not permitted to access Python internals: "
            f"{_clean_message(str(e))}"
        ) from e
    except TemplateSyntaxError as e:
        raise ValueError(
            f"Malformed template{where} (line {e.lineno}): {_clean_message(e.message or str(e))}"
        ) from e
    except TemplateError as e:
        raise ValueError(
            f"Template error{where}: {_clean_message(str(e))}"
        ) from e


def map_strings(value: Any, fill: Callable[[str], str]) -> Any:
    """Apply ``fill`` to the strings of a field, whatever shape it has."""
    if isinstance(value, str):
        return fill(value)
    if isinstance(value, list):
        return [map_strings(item, fill) for item in value]
    if isinstance(value, dict):
        return {k: map_strings(v, fill) for k, v in value.items()}
    return value


_EXPRESSION = re.compile(r"\{\{.*?\}\}", re.DOTALL)
_ONLY_A_VARIABLE = re.compile(r"\{\{\s*var\s*\.[^\s}|()]+\s*\}\}")
_STATEMENT = re.compile(r"\{%[-+]?\s*(?:if|for|set|raw|with|filter|macro|call)\b")


def render_variables(text: str, variables: Mapping[str, Any]) -> str:
    """
    Fill in the expressions that need only variables, for display.

    Anything else is left as written: it depends on a run that isn't
    happening. A whole-template render cannot do that, because an undefined
    name anywhere fails all of it.

    Args:
    text: Template text
    variables: The ``var`` namespace, as built for a task's context

    Returns:
    The text with each expression it could evaluate replaced by its value
    """

    def fill(match: re.Match) -> str:
        expression = match.group(0)
        if not collect_template_refs(expression)["var"]:
            return expression
        try:
            return render(expression, {"var": variables})
        except Exception:
            # Displaying a task must not fail on what running it would report
            return expression

    return sub_expressions(_EXPRESSION, fill, text)


def render_references(
    text: str, context: dict[str, Any], pending: Collection[str] = ()
) -> str:
    """
    Fill in the expressions that refer to something in the context.

    An expression that also needs something else is left as written, for
    whatever can fill it in. So are braces that refer to nothing: they belong to
    the command that the text is for, as in ``docker ps --format '{{.Names}}'``.

    Args:
    text: Template text
    context: Mapping of namespace name to values, as for ``render``
    pending: Variables that are not filled in yet. What is held for one can be
    put in place of it, but not worked with, as a filter would.

    Returns:
    The text with those expressions replaced by their values

    Raises:
    ValueError: If one of them cannot be filled in
    """

    def needs(part: str) -> set[str]:
        refs = collect_template_refs(part)
        needed = {prefix for prefix, names in refs.items() if names}
        return needed | {"pending"} if refs["var"] & {*pending} else needed

    def fill(match: re.Match) -> str:
        expression = match.group(0)
        if _ONLY_A_VARIABLE.fullmatch(expression):
            return render(expression, context)
        needed = needs(expression)
        return render(expression, context) if needed and needed <= {*context} else expression

    # What a statement does depends on the text around it
    if _STATEMENT.search(text):
        return render(text, context) if needs(text) <= {*context} else text
    return sub_expressions(_EXPRESSION, fill, text)


def _clean_message(message: str) -> str:
    """Strip Jinja2 implementation details from an error message."""
    # StrictUndefined messages look like: "'foo' is undefined" or
    # "'dict object' has no attribute 'bar'". Keep them, they are readable.
    return message.replace("jinja2.exceptions.", "").strip()
