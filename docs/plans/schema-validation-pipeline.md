# Runtime schema validation pipeline

> **Delivered.** Tracking issue
> [#43](https://github.com/kevinchannon/tasktree/issues/43); built on branch
> `schema-validation-pipeline` via
> [PR #212](https://github.com/kevinchannon/tasktree/pull/212).
>
> This was a plan; it is now a record of the decisions behind the code, kept
> because the reasons are not obvious from reading it. The slice-by-slice
> worklog it used to carry has been removed — the commit history holds that.
> What remains is: why the pipeline is shaped this way, the decisions that
> must not be quietly reversed, the traps that cost real time to find, the
> behaviour changes users will notice, and the work still outstanding.

## 1. What was built, and why

`schema/tasktree-schema.json` used to be read only by editors, while every
runtime check was hand-written. Parsing is now an explicit pipeline, with the
JSON schema as the structural validator:

1. Read the recipe YAML from disk (errors: not valid YAML).
2. Merge all imports into **one raw dict** — namespacing, `run_in` blanket
   overrides and pinned-runner reference rewrites applied as dict transforms
   (errors: missing import files, circular imports, malformed `imports`).
3. Compute the tasks reachable from the invoked task and prune the rest
   (errors: a reachable task has a non-existent dependency).
4. Prune runners and interpreters no reachable task references.
5. **Schema-validate the pruned merged tree.** Before anything is evaluated,
   so running a task never runs an `eval:` variable in a structurally invalid
   recipe.
6. Evaluate the variables the surviving tasks require, lazily.
7. Render runners and interpreters — once, before any task.
8. Render and execute tasks one by one in dependency order; a task's patterns
   render where they are matched, its command where it runs.

Checks that are inherently graph- or lifecycle-based stay in Python for good:
circular imports, dependency-name existence (falls out of step 3), variable
cycles, and lazy pinned-runner resolution. So do the ones JSON Schema cannot
express — identifier rules, duplicate names, argument semantics — and the
per-file key check, because naming the file an offending key came from is the
whole value of its message and the merged tree no longer knows.

`CLAUDE.md` describes the same pipeline for day-to-day work; this section is
the reasoning behind it.

## 2. Locked design decisions

These were settled in the issue #43 discussion. Do not re-litigate them
mid-implementation; if one proves untenable, stop and raise it.

1. **Typed fields take no templates.** `min`/`max`, arg `type`, runner `type`,
   `run_as_root` and interpreter `ext` reject `{{ ... }}`, because each is
   consumed before rendering. The issue discussion first decided the opposite
   (schema accepts the native type or a template string), on the assumption
   that users already wrote templates there; they could not, on this pipeline
   or in v1.3.2, so the schema was not loosened. `tests/unit/test_schema.py`
   pins that. String fields such as `ports` and docker build `args` accept
   templates as before.
2. **Prune before validating — tolerance is a feature.** Errors in parts of the
   file the user isn't invoking right now are deliberately ignored. Accepted
   cost: the reachability traversal runs on *unvalidated* dicts, so it keeps a
   small permanent set of defensive shape checks (task names and `deps` shape)
   with good bespoke errors. Every CLI command prunes: `--show`/`--tree` to the
   named task's reachable set, and `--list`, which has no root task, keeps all
   tasks. Runners, interpreters and variables that no surviving task uses are
   then dropped, including a `default:` runner nothing falls back on.
   `--list`, `--show` and `--tree` print rather than vet: the schema does not
   fail them unless the recipe cannot be built, and it is then what explains
   why. They
   evaluate what they print, `eval:` included, whether or not the recipe
   matches it.
3. **The merged-tree schema is generated on the fly** from the user-facing file
   schema: load the JSON, rewrite the name-key patterns (`^[^.]+$` →
   `^[^.]+(\.[^.]+)*$` and the `^(?!default$)…` variants likewise), and
   **forbid the `imports` key** (imports are consumed by the merge; their
   presence in the merged tree indicates a merge bug). A unit test must assert
   the transform rewrote the expected number of patterns, so schema edits that
   would silently break the transform fail tests instead.
4. **Runner/interpreter templates are restricted** to `var.*`, `env.*`, and the
   host-global `tt.*` builtins (`project_root`, `recipe_dir`, `user_home`,
   `user_name`, `uid`, `gid`). Forbidden: `arg.*`, `dep.*`, `self.*`, and per-task `tt.*`
   (`task_name`, `working_dir`). Enforced by a Python parse-time check (not a
   schema `not`/`pattern`) so the error can explain *why*: runners are shared
   across tasks, so per-task values aren't available. This is what makes
   one-shot runner rendering (step 7) sound, and matches de-facto v1.3.2
   behaviour (the old regex path never supported `arg.*` in runner fields).
5. **Hashing uses unrendered template strings PLUS the resolved values of every
   `var.*` and `env.*` the task references** (volatile builtins like
   `tt.timestamp` excluded). Hashing values-not-templates covers
   `eval:`/`read:`/env-sourced indirection automatically: however a value was
   produced, if it changed, the hash changes. Two consequences to preserve:
   - Variable values used to be substituted into `cmd` at parse time, so
     they were implicitly baked into the hash. A naive "hash the unrendered
     fields" would silently *lose* variable-change detection; the referenced
     values restore it. `TestVariableChangesTriggerReruns` is the net —
     nothing else catches that regression.
   - Including `env.*` values is a deliberate behaviour change: v1.3.2 never
     re-runs on env-var changes (e.g. `PYTHONPATH`). Only *referenced* env vars
     count — implicit environment inheritance still doesn't trigger re-runs.
     The contract is "if your task depends on an env var, reference it" (a
     future `sensitive_to:` field could cover vars that matter but don't appear
     in command text — out of scope here).
6. **Requirement discovery via a single generic walker**:
   `collect_template_refs(raw_subtree) -> {prefix: set[names]}` traverses every
   string in a node's dict/list subtree — tasks/runners/interpreters each point
   it at their sub-dict. No enumerated field list, so new fields can't be
   silently missed. The same function serves pruning (which variables to
   evaluate), hashing (which values to fold in), and the decision-4 restriction
   (reject forbidden prefixes in runner subtrees) — sharing one implementation
   makes pruning/hashing disagreement structurally impossible. Bias extraction
   toward **over-matching**: evaluating an extra variable is harmless; missing
   one breaks rendering or hashing. Take the transitive closure over variable
   definitions (`var.a`'s definition may reference `var.b` or `env.X`);
   existing variable-cycle detection guards termination.


7. **Error wording is new, not reproduced.** `jsonschema`'s raw output is
   wrapped in a formatter that gives the file, a recipe-relative path and a
   plain-English reason. Deliberately *not* a translation layer reproducing
   the old hand-written messages: the tests pinned to those were updated as
   each check migrated, and a few messages that taught the fix (the
   args-as-mapping advice) had that advice rehomed into the formatter's
   remediation hints rather than lost.

## 3. Traps worth knowing

Each of these cost real time to find, and none is apparent from the code.

**`Executor.task_hash` is the only place hash inputs may be listed.** A third
call site once computed them from a duplicated argument list, so a task was
looked up under one key, recorded under a second and pruned against a third,
and every task re-ran forever. Add a hash input there and nowhere else.

**`task_hash` must stay invocation-independent.** `State.prune` recomputes it
per task with no arguments available, so a hash that varied with `arg.*` would
give one task many valid hashes, only one of which pruning can produce — and
every other invocation's entry would be pruned on every run. Invocation
variance belongs in `args_hash`, the other half of the cache key.

**`StrictUndefined` rules out a partial render.** Rendering
`"{{ var.dir }}/{{ arg.x }}"` with only `var` in context raises rather than
leaving `arg.x` alone, which is why variable substitution could not simply
become a Jinja pass in the same place: rendering had to move to the point of
use, where the whole context exists.

**An unrendered pattern is worse than an error.** It is matched literally,
matches nothing, and the task then looks permanently fresh — correct on its
first run and silently stale after. That asymmetry is why patterns render
where they meet the filesystem.
`tests/integration/test_hash_sensitivity.py::TestVariablesInInputPatterns`
is the gate.

**A path injected into another field goes in rendered.** A dependency's output
or a self-reference lands in text that is itself about to be rendered, so an
unrendered path would be rendered a second time — and a value containing
`{{ ... }}` executed as a template. Every injection site takes the renderer,
and it renders against the *dependency's* invocation, not the consumer's.

**Discovery and rewriting share one definition of a reference.** Both go
through `template_spans`: `collect_template_refs` scans the spans Jinja will
evaluate and `sub_in_code` substitutes in those same spans, so a string
literal or a `{% raw %}` block keeps what the author wrote and neither half
can find a reference the other does not. Discovery had its own block regex
for a while, and over-matching was called harmless — true of a comment or a
raw block, but that regex also ended a block at the first `}}`, which a
string literal can contain, so `{{ "}}" ~ var.x }}` yielded no references at
all while the rewrite namespaced it. Within a span discovery still
over-matches deliberately: evaluating one variable too many is harmless,
missing one breaks rendering or hashing.

**The schema file's location is load-bearing.** It stays at
`schema/tasktree-schema.json` because the raw-GitHub URL in the READMEs is
what users point their editors at. The wheel force-includes a copy under the
package, and `recipe_schema.schema_candidates` checks that first — so a stale
copy left in a source tree would silently win, which is why
`src/tasktree/schema/` is gitignored and a test asserts every copy present is
identical.

**The object builders do not check shape; their callers must.**
`runner_from_config`, `parse_interpreter_spec`, `parse_arg_spec` and the rest
rely on the schema having run. The recipe path validates the merged tree and
`config.py` validates its runner against the same definition. A new path that
builds these objects has to do the same. What stays in Python is what the
schema cannot say: cross-references, how an argument's type, default, limits
and choices agree, and the remote-flakeref refusal, whose message matters.

**The v1.3.2 parity gate.** Several test files are deliberately self-contained,
importing only symbols that existed in v1.3.2, so they can be copied into a
checkout of that tag and run there to show which assertions are new behaviour
and which are regressions: `test_hash_sensitivity.py`,
`test_unreachable_task_tolerance.py`, `test_schema_validation.py` and
`test_variable_reachability.py`. Keep them that way, or the gate stops working.

## 4. User-visible behaviour changes, for release notes

Collected here because the repository has no CHANGELOG to put them in, and a
reviewer asked (rightly) where a release note would come from. Whoever cuts
the release should lift this list; if a CHANGELOG is added, this section
should move into it rather than be duplicated.

- **Unknown or misspelled fields are now errors.** Previously ignored, so a
  typo meant a task quietly did the wrong thing. This includes the runner in a
  user, machine or project config file.
- **Some error messages for a malformed definition are plainer.** They name the
  file, the location and the rule, without the old worked examples.
- **Templates are rejected in `private`, `pin_runner` and `task_output`.**
  They never worked; they were silently accepted.
- **Every task that references a `var.*` or `env.*` value re-runs once** after
  upgrade, because those values are now part of its hash. One-time.
- **A change to a referenced environment variable now re-runs a task.** v1.3.2
  never noticed. Only *referenced* variables count — inherited environment
  still does not trigger a re-run. The corollary, raised in review and now in
  `src/tasktree/README.md`: referencing a value that changes every run
  (`{{ env.CI_JOB_ID }}`) makes the task run every time, and the way to use
  such a value without that is to read it inside the command instead.
- **A task with a variable in an output path re-runs once** after upgrade: its
  hash now holds the unrendered template plus the value behind it.
- **A dependency named as a bare string now gets its argument defaults**, so
  such a task re-runs once as its cache key gains the arguments it should
  always have had. It also stops running twice when reached both directly and
  as a dependency.
- **Filters and conditionals now work in task fields** — input and output
  patterns, argument defaults, descriptions — not only in `cmd`. Runner fields
  are the exception: one that uses them on `var.*` fails with
  `'var' is undefined`
  ([#234](https://github.com/kevinchannon/tasktree/issues/234)).
- **Task-independent `tt.*` builtins now resolve in descriptions and argument
  defaults.** `tt.working_dir`, `tt.timestamp` and `tt.timestamp_unix` are
  refused in argument defaults with an error naming what is allowed;
  previously all of them reached the shell as literal text. A description that
  cannot be rendered is printed as written and never stops a run, and an
  argument default that cannot be rendered fails only a run that takes it.
- **Absolute input and output patterns now work**, such as
  `{{ tt.project_root }}/src/*.c`. They used to match nothing, silently.
- **A bad `self.*` reference in a command is reported when the task renders**,
  not when the execution order is resolved, so earlier tasks in the order run
  first.
- **On the first run after upgrading, saved state for tasks outside that run is
  dropped** when it was written by an older version, so each of those tasks
  re-runs once.
- **Some templates that reached the shell or matched nothing are now errors:**
  an input or output pattern naming an unset environment variable or holding
  other `{{ }}` text, `{{ var.* }}` in an interpreter defined in the
  `interpreters` section
  ([#226](https://github.com/kevinchannon/tasktree/issues/226)), and
  `{{ arg.* }}` in a runner or interpreter definition.
- **`--list`, `--show` and `--tree` print what they cannot evaluate** as
  written, in red, instead of failing, and do not fail on a schema error.
- **A variable whose value holds other braces**, such as a Go template passed
  to `docker --format`, now works in a command.
- **`parse_arg_spec`, part of the public API, no longer checks the shape of a
  spec.** The schema does that for recipes. A caller passing its own dict may
  have an unknown key ignored, or get an `AttributeError` where it used to get
  a `ValueError`.
- **`jsonschema` is now a runtime dependency.**

## 5. Remaining work

Nothing in the slice plan is outstanding. What is left falls into three
kinds, none of it blocking a merge:

**Defects found in review, recorded rather than fixed, each with a gate
that reports itself when addressed:**
- Imported `interpreter: {use: name}` references are not namespaced, so an
  imported file cannot use the interpreters it defines. Verified identical
  on `main`. Gates: `TestImportedInterpreterUseReferences`.
- A template in an argument's `choices` is rejected before variables are
  evaluated, because `_parse_arg_dict` validates default-against-choices at
  recipe-parse time. Gate: `test_a_filter_in_a_choice_is_rendered`.
- `config.py` validates its runner's shape but does not apply the
  `var`/`env`/host-`tt` template restriction recipes get, so the two entry
  points can still disagree about which templates a runner may use. No gate.

**Gaps between this pipeline and what issue #43 asked for, filed as issues:**
- Runner fields are not fully rendered with Jinja: `var.*` is still substituted
  textually ([#234](https://github.com/kevinchannon/tasktree/issues/234)), is
  not available in named interpreters
  ([#226](https://github.com/kevinchannon/tasktree/issues/226)), and is not
  applied to runner path fields
  ([#228](https://github.com/kevinchannon/tasktree/issues/228)).
- A missing dependency is reported as a traceback
  ([#235](https://github.com/kevinchannon/tasktree/issues/235)).

The issue also hoped schema validation would simplify the code. The shape
checks it made redundant have been deleted, but the pipeline needed to run it
(merging on raw dicts, rendering at the point of use) is larger than what went,
so the source is bigger than before.

**Housekeeping:**
- `CLAUDE.md` states that Claude must never commit locally, which is not what
  happened on this branch. Whichever is now the rule, the two should agree.
- This document was trimmed on delivery: the slice-by-slice worklog, the
  local paths of a reference checkout, and notes about a working arrangement
  came out, since none of it is durable and review flagged it as content that
  should not ship. The commit history holds the chronology.

**Deliberately not done, with reasons on record:** wrapping the cached
schema in `MappingProxyType` (a test already pins that nothing mutates it);
benchmarking schema validation on large recipes; honouring a host runner's
`working_dir`, which is currently ignored outright
([#237](https://github.com/kevinchannon/tasktree/issues/237)).

**A fair point not acted on: the silent fallbacks are not traceable.**
`render_output` in `graph.py` and `_render` in `get_implicit_inputs` both
swallow a `ValueError`/`KeyError` and use the path as it stands. That is
deliberate — one unresolvable dependency path must not fail the whole
execution order — but it leaves a freshness check globbing a literal
`{{ ... }}` with no hint of why a task is always or never stale. A
`logger.trace` there would make it diagnosable; neither function has a
logger, and `Recipe` carries none, so it would mean threading one through
two functions with several callers each. Worth doing, not worth doing
late.
