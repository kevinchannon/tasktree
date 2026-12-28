"""
Generic discovery of template references in raw recipe subtrees.

collect_template_refs walks every string in a dict/list subtree and extracts
the ``{{ prefix.name }}`` references it finds, grouped by prefix. It serves
pruning (which variables to evaluate), hashing (which values to fold into the
task hash) and the runner variable-class restriction — one shared
implementation so those consumers cannot disagree about what a subtree
references.

Extraction is regex-based, over the spans ``template_spans`` says Jinja will
evaluate -- the same spans the rewrite below substitutes in, so the two halves
of this module cannot disagree about where a reference lives. Within a span it
is biased toward over-matching: evaluating an extra variable is harmless, while
missing one breaks rendering or hashing.
"""

import re
from collections.abc import Callable
from typing import Any

from tasktree.template_spans import code_spans, sub_in_code

TEMPLATE_PREFIXES = ("var", "arg", "env", "tt", "dep", "self")

# Continuation segments may be purely numeric: positional references like
# {{ self.inputs.0 }} are documented syntax and must keep their index.
# The lookbehind matters: \b alone matches after a dot, so `{{ foo.var.x }}`
# read as a reference to var.x and -- worse -- had its text rewritten on
# import as though var were the namespace prefix. A prefix only counts at
# the start of a path, never partway along one.
_NOT_ASCII = r"[^\x00-\x7f]"
_NAME_CHARACTER = rf"(?:[A-Za-z0-9_-]|{_NOT_ASCII})"
_REFERENCE = re.compile(
    r"(?<![\w.])(var|arg|env|tt|dep|self)\s*\.\s*"
    rf"((?:[A-Za-z_]|{_NOT_ASCII}){_NAME_CHARACTER}*"
    rf"(?:\.(?:[A-Za-z0-9_]|{_NOT_ASCII}){_NAME_CHARACTER}*)*)"
)


def collect_template_refs(node: Any) -> dict[str, set[str]]:
    """
    Collect every template reference in a raw recipe subtree.

    Args:
    node: Any node of a parsed-YAML tree (str, dict, list or scalar)

    Returns:
    Mapping of prefix -> set of referenced names, with a (possibly empty)
    entry for every prefix in TEMPLATE_PREFIXES. Names keep their full
    dotted form after the prefix (e.g. ``dep.build.outputs.bin`` yields
    ``build.outputs.bin`` under ``dep``).
    """
    refs: dict[str, set[str]] = {prefix: set() for prefix in TEMPLATE_PREFIXES}
    _walk(node, refs)
    return refs


def expand_variable_refs(
    refs: dict[str, set[str]], raw_variables: dict[str, Any]
) -> dict[str, set[str]]:
    """
    Expand collected refs with the transitive closure over variable definitions.

    A referenced variable's definition may itself reference other variables
    (``var.a: "{{ var.b }}"``), so consumers that need *everything* a subtree
    depends on must chase definitions to a fixpoint. Names with no definition
    in raw_variables are kept but not chased — discovery is not validation.

    Args:
    refs: Mapping as returned by collect_template_refs
    raw_variables: The recipe's raw ``variables`` section

    Returns:
    A new mapping of the same shape, a superset of refs.
    """
    expanded = {prefix: set(refs.get(prefix, ())) for prefix in TEMPLATE_PREFIXES}
    pending = list(expanded["var"])
    chased: set[str] = set()
    while pending:
        name = pending.pop()
        if name in chased:
            continue
        chased.add(name)
        definition = raw_variables.get(name)
        definition_refs = collect_template_refs(definition)
        # The { env: NAME } definition form names its env var as a bare
        # string, not a {{ env.NAME }} template, so the walker cannot see it.
        if isinstance(definition, dict) and isinstance(definition.get("env"), str):
            definition_refs["env"].add(definition["env"])
        for prefix in TEMPLATE_PREFIXES:
            expanded[prefix] |= definition_refs[prefix]
        pending.extend(definition_refs["var"])
    return expanded


def rewrite_var_refs(node: Any, namespace: str) -> Any:
    """
    Prefix every ``var.*`` reference in a subtree with an import namespace.

    Used by the merge to point an imported file's variable references at the
    namespaced copies of its own variables: ``{{ var.greeting }}`` becomes
    ``{{ var.build.greeting }}``. References are found the same way
    ``collect_template_refs`` finds them -- block first, then every reference
    inside it -- so one in a filter or a conditional is rewritten just like a
    bare one, and a reference in another namespace (``arg``, ``env``, ``tt``,
    ``dep``, ``self``) sharing the block is left alone.

    Args:
    node: Any node of a parsed-YAML tree (str, dict, list or scalar)
    namespace: The import namespace to insert

    Returns:
    A rewritten copy; the input is not modified. Non-string scalars pass
    through unchanged.
    """
    if isinstance(node, str):
        return sub_in_code(_REFERENCE, _namespaced(namespace), node)
    if isinstance(node, list):
        return [rewrite_var_refs(item, namespace) for item in node]
    if isinstance(node, dict):
        # Values only: keys are section and item names, never templates.
        return {key: rewrite_var_refs(value, namespace) for key, value in node.items()}
    return node


def _namespaced(namespace: str) -> Callable[[re.Match], str]:
    """
    A replacement that inserts the import namespace into a var reference.

    Other prefixes match the same pattern and are returned untouched: only
    variables are namespaced on import.

    Args:
    namespace: The import namespace to insert

    Returns:
    A replacement function for re.sub
    """

    def rewrite(match: re.Match) -> str:
        prefix, name = match.group(1), match.group(2)
        if prefix != "var":
            return match.group(0)
        return f"{prefix}.{namespace}.{name}"

    return rewrite


def _walk(node: Any, refs: dict[str, set[str]]) -> None:
    if isinstance(node, str):
        _extract_from_string(node, refs)
    elif isinstance(node, dict):
        for key, value in node.items():
            _walk(key, refs)
            _walk(value, refs)
    elif isinstance(node, (list, tuple)):
        for item in node:
            _walk(item, refs)


def _extract_from_string(text: str, refs: dict[str, set[str]]) -> None:
    """
    Add the references in one string to ``refs``.

    Scanned over the code spans, not over a regex of its own. Discovery used
    to end a block at the first ``}}``, which a string literal can contain
    (``{{ "}}" ~ var.x }}``), and did not know ``{% raw %}`` at all -- so it
    found references the rewrite did not, and missed ones the rewrite made.
    A missed reference is the costly direction: the variable is never
    evaluated, and the render then fails on a variable the recipe defines.
    """
    for start, end in code_spans(text):
        for match in _REFERENCE.finditer(text, start, end):
            refs[match.group(1)].add(match.group(2))
