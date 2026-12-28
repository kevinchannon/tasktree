"""
Build the per-task configuration object used for template rendering.

This is the "evaluate variables" stage (stage 2 of the rendering pipeline):
once the reachable tasks are known, the values needed for substitution are
gathered into a single context object keyed by namespace (var, arg, env, tt,
and later dep/self). That object is then handed to ``rendering.render`` to
produce the final task definition.

Keeping this assembly in a pure function lets the variable-evaluation stage be
tested independently of resolution and rendering.
"""

import os
from collections.abc import Callable, Iterable, Mapping, Sequence
from functools import partial
from typing import Any

from jinja2 import StrictUndefined

from tasktree.rendering import Namespace, render


class _OutputsNamespace(Namespace):
    """
    The ``outputs`` map for one dependency task.

    Raises an actionable error when a template references an output name that the
    dependency task does not define.
    """

    def __init__(self, dep_task_name: str, outputs: Mapping[str, str]):
        super().__init__(outputs)
        self._dep_task_name = dep_task_name

    def __missing__(self, key: str) -> Any:
        available = ", ".join(self.keys()) if self else "(none)"
        raise ValueError(
            f"Dependency '{self._dep_task_name}' has no output named '{key}'.\n"
            f"Available named outputs in '{self._dep_task_name}': {available}"
        )


class _DepNamespace(Namespace):
    """
    The ``dep`` namespace.

    Maps a dependency task name to an object exposing its ``outputs``. Raises an
    actionable error when a template references a task that is not a dependency
    of the current task (or that exposes no named outputs).
    """

    def __missing__(self, key: str) -> Any:
        available = ", ".join(self.keys()) if self else "(none)"
        raise ValueError(
            f"'{key}' is not a dependency of this task (or exposes no named "
            f"outputs).\n"
            f"Available dependencies with named outputs: {available}"
        )


class _VarNamespace(Namespace):
    """
    The ``var`` namespace.

    Variables merged from an import keep their dotted name
    (``build.greeting``), which a template writes as ``var.build.greeting``.
    Jinja resolves that a segment at a time, so a segment that is only a
    prefix of real variable names returns a namespace scoped to it, and the
    final segment resolves to the value. Keeping the value map flat (rather
    than nesting it) is what leaves ``{{ var.name.upper() }}`` working.

    A variable whose own name matches an intermediate segment wins over the
    namespace: with both ``build`` and ``build.greeting`` defined,
    ``var.build`` is the value of ``build``.

    A name is only ever looked up in full. An imported file and the root one
    can each define ``greeting``, so within ``var.build`` the bare name would
    find the wrong one.

    A variable whose own text needs more than other variables is held as a
    template. It is filled in when it is used, with what the user of it has, and
    the result goes in as data.
    """

    def __init__(
        self,
        variables: Mapping[str, Any],
        prefix: str = "",
        fill_ins: Mapping[str, Callable[[], str]] | None = None,
    ):
        super().__init__(variables)
        self._prefix = prefix
        self._fill_ins = fill_ins or {}

    def __contains__(self, key: object) -> bool:
        return dict.__contains__(self, f"{self._prefix}{key}")

    def __getitem__(self, key: str) -> Any:
        qualified = f"{self._prefix}{key}"
        if qualified in self._fill_ins:
            return self._fill_ins[qualified]()
        if dict.__contains__(self, qualified):
            return dict.__getitem__(self, qualified)
        if any(name.startswith(f"{qualified}.") for name in self):
            return _VarNamespace(self, f"{qualified}.", self._fill_ins)
        raise ValueError(
            f"Variable '{qualified}' is not defined. "
            f"Variables must be defined before use."
        )


def _with_variables(
    context: dict[str, Any],
    variables: Mapping[str, Any] | None,
    templates: Mapping[str, str] | None,
) -> dict[str, Any]:
    """
    Add the ``var`` namespace to the other namespaces that a field can use.

    Args:
    context: The other namespaces, which the templates can use too
    variables: Evaluated variables
    templates: The text of the variables that are filled in when they are used
    """
    complete = dict(context)
    fill_ins = {
        name: partial(render, text, complete)
        for name, text in (templates or {}).items()
    }
    # Added to the same dict, so that a template can use other variables too
    complete["var"] = _VarNamespace(variables or {}, fill_ins=fill_ins)
    return complete


class _EnvNamespace(Namespace):
    """
    The ``env`` namespace.

    Those that are set are not listed for one that is not, as there are many
    and their names can be private.
    """

    def __missing__(self, key: str) -> Any:
        return StrictUndefined(hint=f"Environment variable '{key}' is not set")


class _FieldNamespace:
    """
    The ``self.inputs`` or ``self.outputs`` namespace for the current task.

    Supports both named access (``{{ self.inputs.src }}``) via the named map and
    positional access (``{{ self.inputs.0 }}``) via the indexed list, which
    includes anonymous entries in YAML declaration order.
    """

    def __init__(
        self,
        task_name: str,
        field: str,
        named: Mapping[str, str],
        indexed: Sequence[str],
    ):
        self._task_name = task_name
        self._field = field  # "inputs" or "outputs"
        self._named = dict(named)
        self._indexed = list(indexed)

    @property
    def _singular(self) -> str:
        return "input" if self._field == "inputs" else "output"

    def __getitem__(self, key: Any) -> str:
        if isinstance(key, int):
            return self._positional(key)
        return self._by_name(str(key))

    def _positional(self, index: int) -> str:
        if not self._indexed:
            raise ValueError(
                f"Task '{self._task_name}' references {self._singular} index "
                f"'{index}' but has no {self._field} defined"
            )
        if index >= len(self._indexed):
            max_index = len(self._indexed) - 1
            raise ValueError(
                f"Task '{self._task_name}' references {self._singular} index "
                f"'{index}' but only has {len(self._indexed)} {self._field} "
                f"(indices 0-{max_index})"
            )
        return self._indexed[index]

    def _by_name(self, name: str) -> str:
        if name not in self._named:
            available = (
                ", ".join(self._named)
                if self._named
                else f"(none - all {self._field} are anonymous)"
            )
            raise ValueError(
                f"Task '{self._task_name}' references {self._singular} '{name}' "
                f"but has no {self._singular} named '{name}'.\n"
                f"Available named {self._field}: {available}\n"
                f"Hint: Define named {self._field} like: "
                f"{self._field}: [{{ {name}: 'path/to/file' }}]"
            )
        return self._named[name]


def _as_value(value: Any) -> Any:
    """
    Reduce an argument to something a template can only read.

    Arguments arrive converted to the type their spec declares, and some of
    those types are objects with behaviour: ``type: path`` gives a ``Path``,
    whose public methods the sandbox has no reason to block. That let a
    template *do* something while merely being rendered --
    ``{{ arg.p.unlink() }}`` deleted a file, in the tt process, on the host,
    before any container was launched and whatever runner the task named.
    An imported recipe can write that as easily as the root one.

    Numbers and booleans are left as they are: arithmetic on an ``int``
    argument is useful, a ``bool`` has no methods worth reaching, and
    rendering a bool goes through the environment's own finalize step.
    Everything else becomes the string it renders as anyway, so nothing
    documented is lost.

    Args:
    value: One converted argument value

    Returns:
    The value, or its string form if it is an object
    """
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _missing(kind: str, name: str, available: Iterable[str]) -> StrictUndefined:
    """
    Stand in for a name that a namespace does not hold.

    Returned rather than raised, so that Jinja decides whether it matters: a
    template may allow for it with ``default`` or ``is defined``. The message
    is only seen if it does not.
    """
    names = ", ".join(sorted(available)) or "(none)"
    return StrictUndefined(hint=f"{kind} '{name}' is not defined. Available: {names}")


class _TaskNamespace(Namespace):
    """
    What a template can refer to in one task: ``self``, or ``dep.<task>``.
    """

    def __init__(self, reference: str, fields: Mapping[str, Any]):
        super().__init__(fields)
        self._reference = reference

    def __missing__(self, key: str) -> Any:
        available = [f"{self._reference}.{field}" for field in self]
        return _missing("Reference", f"{self._reference}.{key}", available)


class _ArgNamespace(Namespace):
    """
    The ``arg`` namespace.

    Holds values rather than objects (see _as_value), and behaves like a
    plain dict for regular arguments -- but raises an actionable error when
    a template references an *exported* argument. Exported arguments are
    only available to commands as ``$NAME`` environment variables, never via
    ``{{ arg.name }}`` substitution. That is raised, rather than left
    undefined, so that a ``default`` cannot quietly replace a value the user
    passed in.
    """

    def __init__(self, values: Mapping[str, Any], exported_names: set[str]):
        super().__init__({name: _as_value(v) for name, v in values.items()})
        self._exported_names = set(exported_names)

    def __missing__(self, key: str) -> Any:
        if key in self._exported_names:
            raise ValueError(
                f"Argument '{key}' is exported (defined as ${key}) and cannot be "
                f"used in template substitution.\n"
                f"Exported arguments are available to commands as environment "
                f"variables: ${key}"
            )
        return _missing("Argument", key, self)


class _BuiltinNamespace(Namespace):
    """
    The ``tt`` namespace.

    Which names it holds depends on the platform as well as on the field:
    there is no ``tt.uid`` on Windows.

    One that exists, but not for this field, can be given with the reason.
    Using it is raised, as for an exported argument.
    """

    def __init__(
        self,
        values: Mapping[str, str],
        unavailable: Mapping[str, str] | None = None,
    ):
        super().__init__(values)
        self._unavailable = dict(unavailable or {})

    def __missing__(self, key: str) -> Any:
        if key in self._unavailable:
            raise ValueError(
                f"{{{{ tt.{key} }}}} cannot be used here: {self._unavailable[key]}."
            )
        return _missing("Built-in variable", key, self)


def build_runner_config(
    *,
    variables: Mapping[str, str] | None = None,
    builtins: Mapping[str, str] | None = None,
    env: Mapping[str, str] | None = None,
    variable_templates: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """
    Assemble the rendering context for runner and interpreter fields.

    Runners are shared across tasks, so only task-independent namespaces are
    available: ``var``, ``env`` and the ``tt`` built-ins. Per-task namespaces
    (``arg``, ``dep``, ``self``) are deliberately absent — referencing one
    fails the render.

    Args:
    variables: Evaluated recipe variables (the ``var`` namespace)
    builtins: Built-in variable values (the ``tt`` namespace)
    env: Environment variables (the ``env`` namespace); defaults to a snapshot
    of ``os.environ``

    Returns:
    A context dict with ``var``, ``env`` and ``tt`` keys suitable for passing to
    ``rendering.render``.
    """
    return _with_variables(
        {
            "env": _EnvNamespace(env if env is not None else os.environ),
            "tt": _BuiltinNamespace(builtins or {}),
        },
        variables,
        variable_templates,
    )


class _UnavailableNamespace:
    """
    A namespace that exists, but not for the field being rendered.

    Its use is raised, rather than left undefined, so that it is explained.
    """

    def __init__(self, prefix: str, reason: str, instead: Sequence[str]):
        self._prefix = prefix
        self._reason = reason
        self._instead = " or ".join(f"{{{{ {name}.* }}}}" for name in instead)

    def __getitem__(self, key: Any) -> Any:
        raise ValueError(
            f"{{{{ {self._prefix}.* }}}} cannot be used here: {self._reason}.\n"
            f"Use {self._instead} instead."
        )


_TIME_VARIES = (
    "dependencies are worked out several times in a run, "
    "and each could get a different time"
)
_BUILTINS_UNAVAILABLE_IN_DEPENDENCY_ARGS = {
    "working_dir": "it is not known until the task runs",
    "timestamp": _TIME_VARIES,
    "timestamp_unix": _TIME_VARIES,
}


def build_variable_config(variables: Mapping[str, str]) -> dict[str, Any]:
    """
    Assemble the context for a variable's own text: the variables before it.

    What it uses besides them is filled in by whatever uses the variable.
    """
    return {"var": _VarNamespace(variables)}


_NO_TASK_YET = "variables are worked out before any task runs"


def build_eval_config(
    variables: Mapping[str, str],
    builtins: Mapping[str, str],
    variable_templates: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """
    Assemble the context for the command of an ``eval:`` variable.

    It runs before any task does, so only what does not depend on one can be
    used. The rest is here to say why it cannot.

    Args:
    variables: The variables evaluated so far (the ``var`` namespace)
    builtins: The built-in variables known by then (the ``tt`` namespace)

    Returns:
    A context dict with a key for each namespace, suitable for passing to
    ``rendering.render``.
    """
    usable = {
        "env": _EnvNamespace(os.environ),
        "tt": _BuiltinNamespace(
            builtins,
            dict.fromkeys(
                ("task_name", "working_dir", "timestamp", "timestamp_unix"),
                _NO_TASK_YET,
            ),
        ),
    }
    unavailable = {
        prefix: _UnavailableNamespace(prefix, _NO_TASK_YET, ["var", *usable])
        for prefix in ("arg", "self", "dep")
    }
    return _with_variables(usable | unavailable, variables, variable_templates)


def build_dependency_arg_config(
    *,
    variables: Mapping[str, str],
    args: Mapping[str, Any],
    exported_args: set[str],
    builtins: Mapping[str, str],
    env: Mapping[str, str] | None = None,
    variable_templates: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """
    Assemble the context for the arguments a task passes to its dependencies.

    These are filled in while working out which tasks to run, so only what is
    known by then can be used. The rest is here to say why it cannot.

    Args:
    variables: Evaluated recipe variables (the ``var`` namespace)
    args: The calling task's argument values, exported ones included
    exported_args: Names of the exported ones, which a template cannot use
    builtins: The built-in variables known by then (the ``tt`` namespace)
    env: Environment variables (the ``env`` namespace); defaults to a snapshot
    of ``os.environ``

    Returns:
    A context dict with a key for each namespace, suitable for passing to
    ``rendering.render``.
    """
    regular_args = {k: v for k, v in args.items() if k not in exported_args}
    usable = {
        "arg": _ArgNamespace(regular_args, exported_args),
        "env": _EnvNamespace(env if env is not None else os.environ),
        "tt": _BuiltinNamespace(builtins, _BUILTINS_UNAVAILABLE_IN_DEPENDENCY_ARGS),
    }
    names = ["var", *usable]
    unavailable = {
        "self": _UnavailableNamespace(
            "self", "a task's own inputs and outputs are filled in later", names
        ),
        "dep": _UnavailableNamespace(
            "dep",
            "the outputs of dependencies are not known until the dependencies are",
            names,
        ),
    }
    return _with_variables(usable | unavailable, variables, variable_templates)


def build_task_config(
    *,
    variables: Mapping[str, str] | None = None,
    args: Mapping[str, Any] | None = None,
    exported_args: set[str] | None = None,
    builtins: Mapping[str, str] | None = None,
    env: Mapping[str, str] | None = None,
    dep_outputs: Mapping[str, Mapping[str, str]] | None = None,
    task_name: str = "",
    inputs_named: Mapping[str, str] | None = None,
    inputs_indexed: Sequence[str] | None = None,
    outputs_named: Mapping[str, str] | None = None,
    outputs_indexed: Sequence[str] | None = None,
    variable_templates: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """
    Assemble the rendering context for a single task.

    Args:
    variables: Evaluated recipe variables (the ``var`` namespace)
    args: Regular (non-exported) argument values (the ``arg`` namespace)
    exported_args: Names of exported arguments; referencing one in a template
    raises an actionable error rather than substituting a value
    builtins: Built-in variable values (the ``tt`` namespace)
    env: Environment variables (the ``env`` namespace); defaults to a snapshot
    of ``os.environ``
    dep_outputs: Named outputs of dependency tasks, keyed by task name then
    output name (the ``dep`` namespace)
    task_name: Name of the current task, used in ``self.*`` error messages
    inputs_named: Named inputs of the current task (``self.inputs.<name>``)
    inputs_indexed: All inputs in YAML order (``self.inputs.<index>``)
    outputs_named: Named outputs of the current task (``self.outputs.<name>``)
    outputs_indexed: All outputs in YAML order (``self.outputs.<index>``)
    variable_templates: The text of the variables that are filled in when they
    are used, because they need more than other variables

    Returns:
    A context dict with ``var``, ``arg``, ``env``, ``tt``, ``dep`` and ``self``
    keys suitable for passing to ``rendering.render``.
    """
    env_snapshot = _EnvNamespace(env if env is not None else os.environ)

    dep_namespace = _DepNamespace(
        {
            task_name: _TaskNamespace(
                f"dep.{task_name}", {"outputs": _OutputsNamespace(task_name, outputs)}
            )
            for task_name, outputs in (dep_outputs or {}).items()
        }
    )

    self_namespace = _TaskNamespace(
        "self",
        {
            "inputs": _FieldNamespace(
                task_name, "inputs", inputs_named or {}, inputs_indexed or []
            ),
            "outputs": _FieldNamespace(
                task_name, "outputs", outputs_named or {}, outputs_indexed or []
            ),
        },
    )

    return _with_variables(
        {
            "arg": _ArgNamespace(args or {}, exported_args or set()),
            "env": env_snapshot,
            "tt": _BuiltinNamespace(builtins or {}),
            "dep": dep_namespace,
            "self": self_namespace,
        },
        variables,
        variable_templates,
    )
