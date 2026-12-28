"""Rendering helpers for tests."""

from tasktree.parser import Recipe
from tasktree.rendering import render
from tasktree.task_config import build_runner_config


def runner_field_when_used(recipe: Recipe, text: str) -> str:
    """A runner field's text as a task would see it, given the recipe's variables."""
    return render(
        text, build_runner_config(variables=recipe.evaluated_variables, builtins={})
    )
