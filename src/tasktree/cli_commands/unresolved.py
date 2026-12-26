"""
Picking out the variables a printing command could not fill in.
"""

import re

# Whatever still names a variable once everything fillable has been filled
UNRESOLVED = re.compile(r"\{\{[^{}]*(?<![\w.])var\.[^{}]*\}\}")
UNRESOLVED_STYLE = "red"


def marked(markup: str) -> str:
    """Wrap each unresolved expression in Rich markup that makes it stand out."""
    return UNRESOLVED.sub(
        lambda match: f"[{UNRESOLVED_STYLE}]{match[0]}[/{UNRESOLVED_STYLE}]", markup
    )
