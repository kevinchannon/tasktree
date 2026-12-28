"""
Bad recipe and config definitions are rejected, naming where they are.

These go in through the real entry points (parse_recipe, parse_config_file)
rather than the functions that build individual objects, because the schema is
what rejects most of them and only the entry points apply it. Each case asserts
the location named, so that a definition rejected for some other reason does
not count as a pass.
"""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml

from tasktree.config import ConfigError, parse_config_file
from tasktree.graph import TaskNotFoundError, resolve_execution_order
from tasktree.parser import parse_recipe

DOCKER = {"type": "containerised", "engine": "docker", "dockerfile": "Dockerfile"}
NIX = {"type": "nix", "flake": "."}


def variable(spec):
    return {"variables": {"v": spec}, "tasks": {"main": {"cmd": "echo {{ var.v }}"}}}


def interpreters(section):
    task = {"interpreter": "a", "cmd": "echo"}
    return {"interpreters": section, "tasks": {"main": task}}


def argument(spec):
    return {"tasks": {"main": {"args": [spec], "cmd": "echo"}}}


def dependency(dep):
    tasks = {"x": {"cmd": "echo", "args": ["n"]}, "main": {"deps": [dep], "cmd": "echo"}}
    return {"tasks": tasks}


# name -> (runner definition, what the message must name, under the runner)
BAD_RUNNERS = {
    "not a mapping": (5, ""),
    "type not a string": ({"type": 5}, ".type"),
    "unknown type": ({"type": "vm"}, ".type"),
    "working_dir not a string": ({"working_dir": 5}, ".working_dir"),
    "engine not a string": ({**DOCKER, "engine": 5}, ".engine"),
    "unknown engine": ({**DOCKER, "engine": "podman"}, ".engine"),
    "no engine": ({"type": "containerised", "dockerfile": "Dockerfile"}, "engine"),
    "no dockerfile": ({"type": "containerised", "engine": "docker"}, "dockerfile"),
    "dockerfile not a string": ({**DOCKER, "dockerfile": 5}, ".dockerfile"),
    "context not a string": ({**DOCKER, "context": 5}, ".context"),
    "volumes not a list": ({**DOCKER, "volumes": "a"}, ".volumes"),
    "ports not a list": ({**DOCKER, "ports": "a"}, ".ports"),
    "env_vars not a mapping": ({**DOCKER, "env_vars": []}, ".env_vars"),
    "run_as_root not a bool": ({**DOCKER, "run_as_root": "yes"}, ".run_as_root"),
    "args not a mapping": ({**DOCKER, "args": []}, ".args"),
    "args.build not a list": ({**DOCKER, "args": {"build": "a"}}, ".args.build"),
    "args.run not a list": ({**DOCKER, "args": {"run": "a"}}, ".args.run"),
    "build arg not a string": ({**DOCKER, "args": {"build": [1]}}, ".args.build"),
    "run arg not a string": ({**DOCKER, "args": {"run": [1]}}, ".args.run"),
    "no flake": ({"type": "nix"}, "flake"),
    "flake not a string": ({**NIX, "flake": 5}, ".flake"),
    "remote flake": ({**NIX, "flake": "github:a/b"}, "remote flakerefs"),
    "devshell not a string": ({**NIX, "devshell": 5}, ".devshell"),
    "interpreter not a string or mapping": ({"interpreter": 5}, ".interpreter"),
    "interpreter unknown field": (
        {"interpreter": {"cmd": "bash", "zzz": 1}},
        ".interpreter",
    ),
    "interpreter field not a string": ({"interpreter": {"cmd": 5}}, ".interpreter"),
}

# name -> (recipe, what the message must name)
BAD_RECIPES = {
    "variables not a mapping": (
        {"variables": [1], "tasks": {"main": {"cmd": "echo"}}},
        "variables",
    ),
    "env variable with an extra key": (
        variable({"env": "HOME", "zzz": 1}),
        "variables.v",
    ),
    "env name not a string": (variable({"env": 5}), "variables.v"),
    "env name malformed": (variable({"env": "a b"}), "variables.v"),
    "env default not a string": (
        variable({"env": "HOME", "default": 5}),
        "variables.v",
    ),
    "read with an extra key": (variable({"read": "f", "zzz": 1}), "variables.v"),
    "read path not a string": (variable({"read": 5}), "variables.v"),
    "eval with an extra key": (variable({"eval": "x", "zzz": 1}), "variables.v"),
    "eval command not a string": (variable({"eval": 5}), "variables.v"),
    "interpreters not a mapping": (
        {"interpreters": [1], "tasks": {"main": {"cmd": "echo"}}},
        "interpreters",
    ),
    "default interpreter not a string": (
        interpreters({"a": "bash", "default": 5}),
        "interpreters.default",
    ),
    "interpreter entry not a string or mapping": (
        interpreters({"a": 5}),
        "interpreters.a",
    ),
    "interpreter entry using another": (
        interpreters({"a": {"use": "a"}}),
        "interpreters.a",
    ),
    "argument with two names": (argument({"a": {}, "b": {}}), "tasks.main.args[0]"),
    "argument with no name": (argument({"": {}}), "tasks.main.args[0]"),
    "argument config not a mapping": (argument({"a": 5}), "tasks.main.args[0]"),
    "argument unknown key": (argument({"a": {"zzz": 1}}), "tasks.main.args[0]"),
    "choices not a list": (argument({"a": {"choices": "x"}}), "choices"),
    "choices empty": (argument({"a": {"choices": []}}), "choices"),
    "dependency not a name or mapping": (dependency(5), "tasks.main.deps[0]"),
    "dependency on two tasks": (
        dependency({"x": ["1"], "y": ["2"]}),
        "tasks.main.deps[0]",
    ),
    "interpreter reference with another key": (
        {
            "interpreters": {"a": "bash"},
            "runners": {"r": {"interpreter": {"use": "a", "cmd": "b"}}},
            "tasks": {"main": {"runner": "r", "cmd": "echo"}},
        },
        "runners.r.interpreter",
    ),
    "interpreter reference not a string": (
        {
            "runners": {"r": {"interpreter": {"use": 5}}},
            "tasks": {"main": {"runner": "r", "cmd": "echo"}},
        },
        "runners.r.interpreter",
    ),
}


# A field belonging to one kind of runner is rejected on the others. Listed one
# by one, since the schema has to name each.
CONTAINER_FIELDS = {
    "engine": "docker",
    "dockerfile": "Dockerfile",
    "context": ".",
    "volumes": [],
    "ports": [],
    "env_vars": {},
    "args": {},
    "run_as_root": True,
}
NIX_FIELDS = {"flake": ".", "devshell": "default"}

for field, value in CONTAINER_FIELDS.items():
    BAD_RUNNERS[f"{field} without type"] = ({field: value}, field)
    BAD_RUNNERS[f"{field} on nix"] = ({**NIX, field: value}, field)
for field, value in NIX_FIELDS.items():
    BAD_RUNNERS[f"{field} without type"] = ({field: value}, field)
    BAD_RUNNERS[f"{field} on docker"] = ({**DOCKER, field: value}, field)


class BadDefinitionTestCase(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "Dockerfile").write_text("FROM alpine\n", encoding="utf-8")
        (self.root / "flake.nix").write_text("{}", encoding="utf-8")

    def write(self, name, document):
        path = self.root / name
        path.write_text(yaml.safe_dump(document), encoding="utf-8")
        return path


class TestBadRecipes(BadDefinitionTestCase):
    def assert_rejected(self, document, named):
        path = self.write("tasktree.yaml", document)
        # Running a task prunes first; --list does not. Both must reject.
        for kwargs in ({"root_task": "main", "prune_unreachable": True}, {}):
            with self.subTest(**kwargs):
                with self.assertRaises(ValueError) as cm:
                    parse_recipe(path, **kwargs)
                self.assertIn(named, str(cm.exception))

    def test_bad_runners(self):
        for name, (runner, named) in BAD_RUNNERS.items():
            with self.subTest(name):
                recipe = {
                    "runners": {"r": runner},
                    "tasks": {"main": {"runner": "r", "cmd": "echo"}},
                }
                # ".field" is a location under the runner; anything else is
                # text the message must contain.
                under = not named or named.startswith(".")
                self.assert_rejected(recipe, f"runners.r{named}" if under else named)

    def test_bad_recipes(self):
        for name, (recipe, named) in BAD_RECIPES.items():
            with self.subTest(name):
                self.assert_rejected(recipe, named)


class TestBadDependencyArguments(BadDefinitionTestCase):
    """Rejected when the dependency graph is built, not when the file is read."""

    def test_bad_dependency_arguments(self):
        cases = {
            "no task name": ({"": ["1"]}, TaskNotFoundError, "depends on ''"),
            "no arguments listed": ({"x": []}, ValueError, "Empty argument list"),
        }
        for name, (spec, error, named) in cases.items():
            with self.subTest(name):
                recipe = parse_recipe(self.write("tasktree.yaml", dependency(spec)))
                with self.assertRaisesRegex(error, named):
                    resolve_execution_order(recipe, "main")


class TestBadConfigRunners(BadDefinitionTestCase):
    def test_bad_runners(self):
        for name, (runner, named) in BAD_RUNNERS.items():
            with self.subTest(name):
                path = self.write("config.yml", {"runners": {"default": runner}})
                with self.assertRaises(ConfigError) as cm:
                    parse_config_file(path)
                expected = named.lstrip(".") if named else "default"
                self.assertIn(expected, str(cm.exception))


if __name__ == "__main__":
    unittest.main()
