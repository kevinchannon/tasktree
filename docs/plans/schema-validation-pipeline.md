# Implementation plan: runtime schema validation pipeline

> **Status:** **slices 0–9 done**, bar slice 8's residue — which turned out
> to be far smaller than planned (see its entry: most remaining checks serve
> a second, unvalidated entry point or are not expressible in JSON Schema).
> The branch is ready to merge; everything below it is follow-on work that
> the schema pipeline exposed rather than created.
> **Slice 10** (deleting the parse-time substitution pass) was re-planned on
> 2026-10-16 and split into **10a–10d**: tracing its consumers showed seven
> of them rather than two, and `StrictUndefined` rules out swapping the pass
> for a Jinja one in place, so rendering has to move to point of use.
> **Slice 10 is done** (10a–10c on 2026-10-17, 10d on 2026-10-18). Every
> pattern on the freshness path renders; `self.*` and a dependency's output
> paths reach a command through rendered values rather than by injection
> into text about to be rendered; descriptions and argument specs render
> where they always were, since they cannot depend on the invocation; and
> the parse-time substitution of `cmd`, `working_dir`, `inputs` and
> `outputs` is gone. **Runner fields are the last textual substitution**,
> which belongs with slice 11. **Slice 10e** closed both `self.*`
> deferrals: patterns order themselves through `field_order.py`, and
> argument defaults are staged around the pattern render by
> `Executor.resolve_arg_specs`. It also turned up a pre-existing defect,
> since fixed: a dependency named as a bare string got no argument
> defaults at all, which cost it a second cache key as well as any
> argument its command referenced.
> **Slices 11 and 12** are the two defects the PR #212 review turned up,
> promoted to slices so they can be scheduled. Recommended order:
> 10a → 12 → 10b → 10c → 10d, with 11 droppable in anywhere.
> Branch `schema-validation-pipeline`;
> [PR #212](https://github.com/kevinchannon/tasktree/pull/212) tracks it.
> **Tracking issue:** [#43](https://github.com/kevinchannon/tasktree/issues/43).
> This document is self-contained: it is written so a fresh contributor (human or
> Claude) can implement the feature without the conversation that produced it.
> Read `CLAUDE.md` first — its development philosophy (small incremental commits,
> test-as-you-go, no unconditional test skips) governs *how* these slices land.

## 1. What we're building and why

Today `schema/tasktree-schema.json` is used only by editor tooling; all runtime
validation is hand-written (~128 `raise ValueError(...)` sites in `parser.py`,
with ~232 unit-test assertions pinned to the exact message text). This work
restructures parsing into an explicit pipeline so the JSON schema becomes the
primary structural validator at runtime:

1. Read the tasktree YAML from disk (errors: not valid YAML).
2. Merge all imports into **one raw dict** — namespacing, `run_in` blanket
   overrides and pinned-runner reference rewrites applied as dict transforms
   (errors: missing import files, circular imports).
3. Compute the tasks reachable from the invoked task and prune the rest
   (errors: reachable task has a non-existent dependency).
4. Prune runners/interpreters not referenced by any reachable task
   (errors: reachable task references a non-existent runner/interpreter).
5. **Schema-validate the pruned merged tree** (JSON schema used here).
6. Evaluate the variables required by the surviving tasks (errors: variable
   evaluation failures).
7. Render runners and interpreters (Jinja) — these render **once**, before tasks.
8. Render and execute tasks one-by-one in dependency order (outputs of one task
   flow into later ones, so simultaneous rendering is impossible).

Checks that are inherently graph- or lifecycle-based stay as Python forever:
circular imports, dependency-name existence (falls out of step 3), variable
cycles, and lazy pinned-runner resolution.

## 2. Locked design decisions

These were settled in the issue #43 discussion. Do not re-litigate them
mid-implementation; if one proves untenable, stop and raise it.

1. **Typed-but-templatable fields** (`min`/`max`, `ports`, docker build `args`,
   …): schema accepts `oneOf` — the native type, OR a string that must match
   `\{\{.+\}\}` (so a plain typo like `min: "fivee"` still fails). The
   author-time file schema gets the same loosening, since users legitimately
   write templates in these fields in their editors today.
2. **Prune before validating — tolerance is a feature.** Errors in parts of the
   file the user isn't invoking right now are deliberately ignored. Accepted
   cost: the reachability traversal runs on *unvalidated* dicts, so it keeps a
   small permanent set of defensive shape checks (task names and `deps` shape)
   with good bespoke errors. `--list`/`--show`/`--tree` have no root task, so
   they skip pruning and effectively validate the whole file.
3. **The merged-tree schema is generated on the fly** from the user-facing file
   schema: load the JSON, rewrite the name-key patterns (`^[^.]+$` →
   `^[^.]+(\.[^.]+)*$` and the `^(?!default$)…` variants likewise), and
   **forbid the `imports` key** (imports are consumed by the merge; their
   presence in the merged tree indicates a merge bug). A unit test must assert
   the transform rewrote the expected number of patterns, so schema edits that
   would silently break the transform fail tests instead.
4. **Runner/interpreter templates are restricted** to `var.*`, `env.*`, and the
   host-global `tt.*` builtins (`project_root`, `recipe_dir`, `user_home`,
   `user_name`, and — added to `main` after this decision was written —
   `uid`, `gid`; see the slice 3 amendment). Forbidden: `arg.*`, `dep.*`, `self.*`, and per-task `tt.*`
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
   - Today `var.*` is substituted at parse time, so variable values are
     implicitly baked into the hashed `cmd` — a naive "hash the unrendered
     fields" would silently *lose* variable-change detection. The referenced
     values in the hash restore it. Write the "variable value change triggers
     re-run" test **early** — nothing else catches this regression.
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

## 3. Process decisions

- **Error wording:** new. Wrap `jsonschema` errors in a friendly formatter
  (file, path, plain-English reason — raw `oneOf` failures are cryptic). Do
  **not** build a translation layer reproducing today's exact messages; the
  ~232 pinned tests are updated as each hand-written check migrates.
- **State reset:** the hash-input change invalidates every `.tasktree-state`
  entry, so all tasks re-run once after upgrade. Accepted; changelog note.
- **Branching:** all slices land on **one feature branch**, merged to `main`
  at the end. The branch is mergeable after slice 7 (double validation — schema
  plus not-yet-retired manual checks — is fine); slice 8 can trail.
- **Local commits:** Kevin has granted per-increment local commits for this
  work (supersedes `CLAUDE.md`'s never-commit rule); pushing still needs his
  explicit go-ahead.
- **Test bar before a push / slice completion:** all three suites — unit,
  integration, **and e2e** — must pass, not just the affected tests
  (Kevin's requirement, 2026-07-03). Per-increment runs of the affected
  tests remain the working rhythm; the full pyramid gates the push.

## 4. Reference arbiter

`main` at the start of this work is exactly the v1.3.2 release, and a git
worktree exists at `~/repos/tasktree-ref` pinned to tag `v1.3.2`
(commit `36de66d`, detached). `uv run tt …` there gives reference behaviour;
the source is readable and debuggable for "why does it do that" questions.

**The reference gates every increment — it is not only for disputes.** Before
declaring any change ready for review and commit:

1. Run the affected tests in the dev tree as usual.
2. Run every new or materially changed **behaviour-level** test against the
   reference: copy the test file(s) into the reference worktree, run just
   those tests there (`uv run --extra dev python -m pytest <files>`), then
   restore the worktree to pristine (`git checkout -- . && git clean -fd` in
   `~/repos/tasktree-ref`). Behaviour-level means integration/e2e tests and
   any unit test of pre-existing behaviour. Only tests of genuinely new
   internals with no v1.3.2 counterpart (e.g. the walker's own unit tests)
   are exempt — anything a user could observe through `tt` is never "new
   internals".
3. Record the verdict:
   - Reference **passes** → parity confirmed for that behaviour; proceed.
   - Reference **fails** → the test encodes a divergence. It must correspond
     to an entry in the expected-divergences list below (if it is a
     newly-intended divergence, add it to the list in the same increment).
     Otherwise **stop**: reproduce against the reference, write a
     characterization test capturing the **old** behaviour, and make a
     conscious keep-or-change decision before anything is committed.

The point is that parity evidence is collected continuously, increment by
increment — by the time the branch merges, every behaviour-level test in the
suite has a recorded verdict against v1.3.2, rather than the reference having
been consulted only when something felt dicey.

Never point both versions at the same project directory — they fight over
`.tasktree-state`, and the hash format differs after slice 7. Run comparisons
in separate copies of a fixture directory.

**Gate practicalities learned in slices 2–3:**

- Write behaviour tests destined for the gate in **self-contained files**
  (importing only v1.3.2-era symbols like `parse_recipe`), so a single file
  copies cleanly into the reference worktree. Tests of new internals can't
  even import there — keep them in separate files/classes.
- Make gate recipes **valid apart from the behaviour under test**, or the
  reference fails for the wrong reason and the verdict is contaminated.
  Concretely: v1.3.2 validates `dockerfile:`/`context:` paths on disk at
  parse time, so a gate fixture must create a real `docker/Dockerfile`; and
  a template in the `dockerfile:` field itself never parsed in v1.3.2 (path
  check), so templates under test belong in non-path-validated fields
  (volumes, env_vars, ports…). The clean divergence signature for a
  new-rejection test is exactly `AssertionError: ValueError not raised`.
- **Never hardcode `bash` in a test that executes the task it invokes** —
  on Windows CI it becomes a test of whether bash is installed. This has
  broken CI three times (slices 5, 7). Use a platform-appropriate
  interpreter (`cmd.exe /c` + `.bat` on Windows), as
  `test_unreachable_task_tolerance.py` and `test_hash_sensitivity.py` now
  each do via a local `interpreter_yaml` helper. The helper is duplicated
  per file on purpose: gate files must stay self-contained to be copied
  into the reference worktree. Note the local pyramid cannot catch this
  class at all — nor Windows path-separator bugs — so both only surface in
  CI after a push.
- Restore with `git checkout -- . && git clean -fd` in `~/repos/tasktree-ref`
  and confirm `git status --porcelain` is empty before recording verdicts.

**Expected divergences** (intended, not regressions — grow this list as slices
land):

- env-var changes trigger re-runs (slice 7; v1.3.2 never re-runs on env change)
- validation error wording is new (slices 6/8)
- one-time full re-run after the hash format change (slice 7)
- `arg.*`/`dep.*`/`self.*` templates in runner or interpreter fields are
  rejected with an error (v1.3.2 silently left these unsubstituted, producing
  e.g. broken mount paths). Arrives field-by-field as slice 1 migrates each
  field onto Jinja's strict renderer (generic "undefined variable" wording);
  slice 3 makes it a parse-time check with an explanatory message.
- per-task `tt.*` builtins (`task_name`, `working_dir`, `timestamp`,
  `timestamp_unix`) in runner or interpreter fields are rejected at parse time
  (slice 3, decision 4; v1.3.2 rendered them per task at execution — only the
  four global builtins `project_root`/`recipe_dir`/`user_home`/`user_name`
  remain valid there)
- broken-but-unreachable tasks are tolerated when invoking a specific task
  (slices 5/6; v1.3.2 errors on any parse-time-invalid task anywhere —
  landed in slice 5, gate verdicts in
  `tests/integration/test_unreachable_task_tolerance.py`; `--list`/
  `--show`/`--tree` still validate the whole file)
- state entries carry their task's name, and targeted runs no longer prune
  the state of tasks that merely weren't invoked (slice 5 prerequisite;
  fixes a v1.3.2 bug where any un-invoked task using variables was hashed
  with its templates unsubstituted and its state thrashed on every run of
  another task — gate verdicts in `tests/integration/test_state_pruning.py`.
  Entries written by older versions carry no name and are pruned under the
  old hash-only rule once, i.e. a one-time re-run of un-invoked var-using
  tasks after upgrade)
- var-references in imported dep-argument templates and inline
  runner/interpreter definitions resolve in the imported file's scope
  (slice 4 tasks cutover; the merge's generic var-ref walk rewrites every
  string in an imported task, where v1.3.2 rewrote only an enumerated field
  list and left these pointing at root scope — gate verdicts recorded in
  `tests/unit/test_task_merge_cutover.py`)
- variable discovery is walker-based and over-matches (slice 5): every
  string in a reachable task's definition and its referenced runners'
  definitions is scanned, so variables v1.3.2's enumerated field list
  missed are now evaluated. Notably fixes a v1.3.2 bug where a variable
  referenced only by a non-Docker runner field (e.g. an inline host
  runner's working_dir) was never evaluated under lazy parsing and
  invocation failed with "Variable not defined" — gate verdicts in
  `tests/unit/test_variable_reachability.py`
- broken-but-unreferenced runners and interpreters are tolerated when
  invoking a specific task (slice 5; v1.3.2 built and validated every
  definition. The default runner/interpreter and CLI --runner/--interpreter
  override names always survive pruning; `--list`/`--show`/`--tree` still
  validate everything — gate verdicts in
  `tests/integration/test_unreachable_task_tolerance.py`)
- structurally invalid recipes are rejected at parse by the schema (slice 6
  part 3). What this newly catches, all of which v1.3.2 accepted silently:
  misspelled or unknown fields on tasks, runners and interpreters (neither
  the parser nor the runner builders have a key whitelist, so `outpts:` or a
  runner keyed `shell:` was ignored and the task quietly did the wrong
  thing); wrong scalar types (`desc: 42`, non-string `ports`/`volumes`/
  `env_vars` entries); template strings in fields that are never rendered
  (`private`, `pin_runner`, `task_output`); and parameterized dep arguments
  that are neither a list nor a mapping (v1.3.2 accepted these at parse and
  failed at invocation). Gate verdicts in
  `tests/integration/test_schema_validation.py`, where the new rejections
  fail on v1.3.2 with "ValueError not raised"
- variable-definition form errors (`{env:…}`/`{read:…}`/`{eval:…}` with
  extra keys, a missing or non-string value, or a malformed env-var name)
  report the schema's wording and location instead of the hand-written
  message, because those checks run inside variable evaluation and the
  schema now precedes it (slice 6 part 3)
- a task re-runs when the value behind a `var.*`/`env.*` reference in its
  definition — or in the runner it resolves to — changes (slice 7,
  decision 5). v1.3.2 never re-ran on an environment change, and could not
  notice a variable used inside a Jinja expression at all. Only referenced
  names count; implicit environment inheritance still triggers nothing.
  Gate verdicts in `tests/integration/test_hash_sensitivity.py`
- `var.*` references render inside Jinja expressions — filters,
  conditionals — in any recipe (slice 7). v1.3.2 supported only a
  whole-block `{{ var.x }}`, since variables reached templates purely by
  parse-time text substitution. Gate verdicts in
  `tests/integration/test_imported_jinja_expressions.py`
- broken non-pinned imported runners are tolerated (slice 4 runners cutover;
  v1.3.2 eagerly built every imported file's runners — validating configs,
  Dockerfile paths, template restrictions — then discarded the non-pinned
  ones. The merged tree never contains them, so they are never built. A
  task referencing one still errors at reachability, as before.)

## 5. Slices

Dependency-ordered. Each slice is a run of small, individually-reviewable
increments (test + implementation per commit).

### Slice 0 — verifications (findings only, no code) ✅ done
Both assumptions confirmed (2026-07-03):
- **Jinja prefix coverage: yes.** `rendering.py` is namespace-agnostic — it
  renders whatever context it is given, and the two necessary rewrites already
  exist (`self` aliased around Jinja's reserved word; dotted `dep.` task names
  rewritten to subscript form). `task_config.build_task_config` supplies all
  six namespaces, with `env` defaulting to an `os.environ` snapshot.
- **No forbidden prefixes in runner fields: confirmed.** 471
  `arg.*`/`dep.*`/`self.*` template references exist across tests/fixtures,
  but zero occur inside `runners:`/`interpreters:`/inline `runner:` blocks
  (indentation-scoped scan, validated against planted positives). Slice 3's
  restriction breaks nothing.
- **Extra finding:** the regex runner-substitution path
  (`executor._substitute_builtin_in_runner`) covers more fields than this plan
  originally listed — see slice 1's expanded field list.

### Slice 1 — unify rendering onto Jinja ✅ done
Completed 2026-07-03: all runner/interpreter fields render through
`Executor._render_runner_field` (Jinja with the env+tt `build_runner_config`
context); the executor's regex wrappers are deleted. Every field has parity
coverage and an `arg.*`-rejection test; reference-gate verdicts recorded per
increment. Original scope follows.

Move runner field substitution off the old regex path
(`executor._substitute_builtin_in_runner`, which chains
`_substitute_builtin` for `tt.*` and `_substitute_env` for `env.*`) onto
`rendering.py`'s Jinja engine — one field + test per commit; delete the regex
helpers last. The full field list (wider than first assumed): `volumes`,
`ports`, `env_vars`, runner `working_dir`, `dockerfile`, `context`, docker
build/run `args`, and the runner's interpreter `cmd`/`preamble`. The Jinja
context for runner fields carries only `env` and `tt` (`var.*` was already
folded in at parse time; `arg.*`/`dep.*`/`self.*` are forbidden per decision
4). Independently valuable and a prerequisite for one-mechanism rendering.

### Slice 2 — the reference walker ✅ done
Completed 2026-07-03: `collect_template_refs` and `expand_variable_refs` live
in `src/tasktree/template_refs.py` with unit tests in
`tests/unit/test_template_refs.py`. Regex-based extraction as planned; dict
keys are walked too (over-matching bias). Reference gate: exempt — new
internals, no v1.3.2 counterpart. Original scope follows.

Build `collect_template_refs` (decision 6) plus the variable-definition
transitive closure. Purely additive — nothing calls it yet. Unit tests cover
all prefixes, nested dicts/lists, Jinja expressions (`{{ var.a if flag else
var.b }}`), and closure/cycle behaviour. Start with regex extraction
(over-matching is safe); a Jinja-AST upgrade can come later if fidelity needs
it.

### Slice 3 — runner variable-class restriction ✅ done
**Amended 2026-08-02:** `tt.uid`/`tt.gid` (added on `main` after this branch
was cut) joined the allowed set — they are host-global, resolved once per run
like `tt.user_name`, and the restriction was rejecting the canonical Docker
user-mapping recipe. Surfaced as four rebase-collision failures in
`tests/integration/test_builtin_variables.py`; one of those tests also pinned
the pre-slice-1 regex wording and now asserts the Jinja renderer's message.

Completed 2026-07-03: `check_runner_template_refs` in `parser.py` (uses the
slice-2 walker), called from `build_recipe_runner` (section + inline task
runners, including their `interpreter` fields) and
`_parse_inline_interpreter` (interpreters section + task-level inline
interpreters). Allowed `tt.*` names are exactly the four global builtins, so
`tt.timestamp`/`tt.timestamp_unix` are rejected alongside
`task_name`/`working_dir`. Behaviour tests live in
`tests/unit/test_runner_template_restriction.py` (self-contained for the
reference gate); gate verdicts: all six rejection tests fail on v1.3.2 with
"ValueError not raised" (recipes silently accepted — matches the
expected-divergences entries), both acceptance tests pass there. The
`builtin_vars_runner_volumes` fixture swapped its `tt.task_name` env var for
`tt.user_name`. Note: machine-config runners (`config.py` →
`runner_from_config`) are not covered — recipe-parse scope only; their
forbidden refs still fail at render via slice 1's strict Jinja. Original
scope follows.

Parse-time check (uses the walker) rejecting forbidden prefixes in runner and
interpreter subtrees, with the "runners are shared across tasks" explanation
in the error.

### Slice 4 — raw-dict merge phase *(the big one)* ✅ done
**Progress (2026-07-04, session 1):** the merge module is built and fully
unit-tested; no cutover yet (parse_recipe still runs the old object path
untouched, so nothing user-observable changed and the reference gate has not
been engaged).

- `src/tasktree/raw_merge.py` provides `merge_recipe(recipe_path) -> dict`:
  recursive import merge with circular/missing-file errors (message parity),
  task/runner/variable/interpreter namespacing, dep rewriting (incl. the
  local-import-namespace rule for dotted deps), task runner-name prefixing,
  `run_in` blanket, selective pinned-runner import, imported `default:` keys
  dropped, `imports` key consumed. Tests: `tests/unit/test_raw_merge.py`
  (47 tests), including a parity cross-check class against `parse_recipe`
  on a nested-import fixture — extend that class if cutover surfaces
  disagreements.
- `CircularImportError` and `VAR_REFERENCE_REWRITE_PATTERN` moved to
  `raw_merge.py`; `parser.py` imports them (import direction chosen so the
  eventual `parser -> raw_merge` dependency has no cycle).
- Var-ref namespacing is a **generic tree walk over values** (broader than
  the old enumerated field list): dep argument templates and inline
  runner/interpreter defs in imported files now get rewritten too. Add to
  expected divergences when the tasks cutover lands.
- Interpreter semantics preserved from the old path (verified in code):
  imported *runners* resolve `use:` against their own file's interpreters
  (merge rewrites the ref and keeps the namespaced interpreter); imported
  *tasks*' named interpreters and inline task-runner `use:` refs resolve
  against the **root** registry (left unprefixed). New tolerance: imported
  interpreters are now present (namespaced) in the merged tree instead of
  being discarded after runner construction.
**Progress (2026-07-04, session 2): runners, interpreters and variables are
cut over.** `_parse_file_with_env` now takes runners/interpreters (via
`_parse_runners_from_data` on the merged tree) and `raw_variables` straight
from `merge_recipe_files`; deferred name errors come from the merge
(`MergedRecipe.name_errors`, collected where local names are still visible
pre-namespacing — `local_name_error` lives in raw_merge, parser aliases it).
`_parse_file` now collects Task objects only (`ParsedFileResult` reduced to
`tasks`); deleted: `_extract_and_validate_runners`,
`_extract_and_validate_variables`, `_rewrite_runner_variable_references`,
`_rewrite_variable_references_in_raw_value`. Full pyramid green after each
cutover. Gate run for the runners cutover
(`tests/unit/test_runner_merge_cutover.py`, self-contained): 5 parity tests
pass on v1.3.2; the tolerance test fails there as intended (new
expected-divergences entry above). Variables cutover judged zero-divergence
(variable specs are strings/flat dicts, where the merge rewrite and the old
per-field rewrite coincide) — no new behaviour tests, existing suite is the
parity net.

**Progress (2026-07-05, session 3): tasks cut over — slice complete.**
`parse_recipe` now builds everything from one `merge_recipe_files` call:
`_build_tasks_from_merged` constructs Task objects from
`merged.data["tasks"]` (shape checks and
`_check_case_sensitive_arg_collisions` only — all cross-file transforms
are the merge's). Deleted: `_parse_file`, `_parse_file_with_env`,
`ParsedFileResult`, the per-field var-reference rewrite helpers, and
parser.py's direct YAML read (`import yaml` gone). Supporting merge work:
`MergedRecipe.task_sources` provenance (feeds `Task.source_file`),
per-file top-level-keys validation moved verbatim into `_merge_file`
(children validated before importer, matching old recursion order), and
local task names raise during the merge (runners/variables still defer).
`Recipe._original_yaml_data` is now `merged.data` — `_eval_interpreter`
only reads the runners/interpreters sections, whose root `default:` keys
survive the merge; imported interpreters became resolvable there as a
side benefit. Gate (`tests/unit/test_task_merge_cutover.py`,
self-contained): 3 parity tests pass on v1.3.2; the 2 divergence tests
(imported dep-argument templates, inline runner definitions — see
expected-divergences entry) fail there as intended. Full pyramid green.
Note for later: `TestParityWithObjectPath` in `test_raw_merge.py` is now
tautological (parse_recipe is merge-based) — repurpose or drop when
slice 5 touches that file.

Original scope follows.
Restructure `parser.py` so imports merge into one raw dict **before** any
`Task`/`Runner` object is constructed (today `_parse_file_with_env` recursively
builds objects with validation interleaved, and only the main file's raw dict
is retained). Namespacing, `run_in`, and pin rewrites become dict transforms.
Build the new path additively alongside the old one and cut over one section at
a time — runners first (most isolated) — deleting the old path when nothing
uses it.

**Handoff notes from the slice 2–3 session** (parser entry points verified
2026-07-03; find by name, line numbers drift):

- Runner construction is already well funnelled: the `runners:` section goes
  `_parse_runners_from_data` → `build_recipe_runner` → `runner_from_config`,
  and task-inline runners go `_materialise_inline_definitions` (registers
  them as `<task>.__inline__`) → `build_recipe_runner`. `build_recipe_runner`
  takes the **raw config dict**, which is what makes it the natural cutover
  seam for the runners-first migration.
- Interpreters likewise: `_parse_interpreters_section` and
  `parse_interpreter_spec` both bottom out in `_parse_inline_interpreter`
  (all in `parser.py`).
- Slice 3's `check_runner_template_refs` (parser.py) runs at the top of
  `build_recipe_runner` and `_parse_inline_interpreter` — the new merge path
  must keep calling it on raw definitions.
- The slice-2 walker lives in `src/tasktree/template_refs.py`
  (`collect_template_refs`, `expand_variable_refs`, `TEMPLATE_PREFIXES`).
  Slice 5 will use it to replace the Task-object-based
  `collect_reachable_tasks`/`collect_reachable_variables` (parser.py) —
  the latter's enumerated field list is exactly what the walker obsoletes.
- Not yet surveyed: the import-merge core itself (`_parse_file` /
  `_parse_file_with_env`, namespacing, `run_in`, pin rewrites). Start slice 4
  by reading those before writing anything.
- Don't forget the third runner kind: `NixRunner` (`type: nix`) exists in
  v1.3.2 and on this branch — `runner_from_config` has a `nix` branch
  (`nix_runner_from_config`), and `build_recipe_runner` validates flake
  paths on disk. The merge phase must carry it along like the other kinds
  (the §1/§2 prose predates it and only discusses host/containerised).

### Slice 5 — reachability + pruning over raw dicts ✅ done
Completed 2026-07-07 (session 4). What landed, in order:

- **Name-aware state pruning first** (discovered prerequisite, not in the
  original plan): `.tasktree-state` entries are hash-keyed with no task
  name, and `execute_dynamic_task` pruned state against the hashes of
  `recipe.tasks` — pruning tasks at parse would therefore have wiped
  un-invoked tasks' state on every targeted run. Worse, this thrash
  *already existed* in v1.3.2 for un-invoked tasks using variables (hashed
  with templates unsubstituted). Entries now carry `task_name`; the prune
  rule is: task gone from the recipe → removed, task in this run with a
  stale hash → removed, defined-but-not-invoked → kept, legacy nameless
  entries → old hash-only rule (one-time re-run for those after upgrade).
  `Recipe.defined_task_names` carries the pre-pruning universe. Gate:
  `tests/integration/test_state_pruning.py`.
- **Task pruning**: `parse_recipe(prune_unreachable=True)` — opt-in from
  `execute_dynamic_task` only — drops tasks unreachable from the root task
  (raw-dict traversal `collect_reachable_task_names` in `raw_merge.py`,
  same tolerance as the old object traversal: shape problems and missing
  deps defer to construction/graph errors). **Plan correction:** `--show`/
  `--tree` DO pass a root task (for lazy variable evaluation, incl. on
  v1.3.2), so pruning keys off the explicit flag, not off root_task —
  decision 2's "--list/--show/--tree have no root task" was wrong in that
  detail; its intent (those paths validate the whole file) holds. Gate:
  `tests/integration/test_unreachable_task_tolerance.py`.
- **Runner/interpreter pruning**: `prune_unreferenced_runners` /
  `prune_unreferenced_interpreters` (raw_merge) run after task pruning;
  `default` declarations + targets and `{use:}` refs from survivors are
  kept, and the CLI `--runner`/`--interpreter` override names thread
  through `get_recipe`/`parse_recipe` as keep-hints (an override naming an
  otherwise-unreferenced definition must survive — parity-tested).
- **Variable reachability via the slice-2 walker**: `evaluate_variables`
  computes the reachable set on the merged raw tree and discovers `var.*`
  refs with `collect_template_refs` over reachable task subtrees + their
  referenced runners (+ default). The object-based
  `collect_reachable_tasks`/`collect_reachable_variables` (enumerated
  field list) are deleted. Over-matching fixed a v1.3.2 bug (see
  expected-divergences). Gate: `tests/unit/test_variable_reachability.py`.

Note for slice 6: the eval-variable context `_original_yaml_data` is the
*pruned* merged tree on invocation paths — post-prune schema validation
can run on exactly that dict. Full pyramid green at slice end.

Original scope follows.
Reimplement reachability over the merged dict (today `collect_reachable_tasks`
walks constructed `Task` objects): `deps` including parameterized syntax, with
the decision-2 defensive shape checks. Extend pruning to runners/interpreters
(new capability — today all are always parsed). `--list`/`--show`/`--tree`
skip pruning.

### Slice 6 — schema wiring
Three parts, in order:
1. ✅ **Part 1 done (2026-08-02): the file schema now accepts everything the
   parser does.** Decision 1 assumed the loosening would be
   "native type OR a `{{…}}` string" for `min`/`max`, `ports`, docker build
   `args` and friends. **Correction: no such field exists.** Probing the
   parser (both this branch and v1.3.2) shows every typed field rejects
   templates outright, because each is consumed before any rendering:
   `min`/`max` (type-inferred as `str` → "does not match value types"),
   arg `type`, runner `type`/`engine`, `run_as_root`, interpreter `ext`
   (dot check). `ports`/`volumes`/docker `args` are already `string` in both
   schema and parser, so templates there always validated. The schema was
   therefore left narrow (`tests/unit/test_schema.py::
   TestTypedFieldsRejectTemplates` pins this, so nobody "implements
   decision 1" and loosens it below the parser).

   What the audit *did* find, and what landed:
   - **Bug:** `variables` listed `integer` and `number` as separate `oneOf`
     branches, so every integer value matched both and failed — `port: 8080`
     was rejected outright (4 fixtures hit it). Redundant branch removed.
   - A runner fixture carried a stray `default: true` key (silently ignored
     by the parser, rightly rejected by `additionalProperties: false`);
     dropped so it doesn't break when validation runs at parse time.
   - **Corpus test** (`TestFixtureCorpus`): all 355 recipes under
     `tests/fixtures` validate, bar an explicit allowlist of intentional
     negatives (currently just the dotted-task-name fixture). This is the
     regression net for parts 2–3 — verified it bites (an artificially
     stricter variables schema turns 1 rejection into 26).

   **Prospective divergences for part 3** — cases where the schema is
   *stricter* than the parser, so wiring validation turns them into new
   errors. Each is a silent-failure trap today and rejecting them is the
   point of the schema, but they need expected-divergences entries when
   part 3 lands: `desc: 42` and non-string `ports`/`volumes`/`env_vars`
   values (all TypeError'd in v1.3.2's regex path; slice 1's Jinja renderer
   passes non-strings through, so the branch currently tolerates them),
   and template strings in `private`/`pin_runner`/`task_output` (parsed
   today, never rendered — `private: "{{ var.f }}"` is simply always
   truthy). Note `task_output` is not converted to `TaskOutputTypes` at
   parse either (`parser.py`, `task_data.get("task_output")`) — worth a
   look while wiring part 3.

   Reference-gate verdict: the new schema tests pass on v1.3.2 except
   `test_integer_value_valid` (same schema bug there — an intended fix).
   The corpus test isn't gate-meaningful: v1.3.2 has a different fixture
   set and the schema file isn't consumed by `tt` at runtime in either
   version. **The reference worktree at `~/repos/tasktree-ref` had been
   deleted; recreated at `36de66d` (detached) — `git worktree prune` then
   `git worktree add … 36de66d --detach` if it goes missing again.**
2. ✅ **Part 2 done (2026-08-03):** `src/tasktree/recipe_schema.py` holds
   `merged_tree_schema(file_schema)` — deep-copies, rewrites every
   `patternProperties` name pattern to its namespaced form, and drops
   `imports` (plus its `anyOf` branch; top-level `additionalProperties:
   false` does the rejecting). An unrecognised name pattern **raises**
   rather than passing through, so a new name-keyed section can't silently
   reject imported definitions. Tests in `tests/unit/test_merged_schema.py`:
   the plan's pattern-count regression test (4 name-keyed sections: tasks,
   variables, runners, interpreters), plus — the load-bearing one — every
   fixture project that uses imports is merged and validated against the
   generated schema (28 merge cleanly, all 28 pass; without the rewrite all
   28 fail).

   **Schema packaging (Kevin's call, asked because it is user-visible):**
   the file stays at `schema/tasktree-schema.json` so the raw-GitHub URL in
   the READMEs keeps resolving; `[tool.hatch.build.targets.wheel.force-include]`
   copies it to `tasktree/schema/` in the wheel. `schema_candidates()`
   prefers the packaged copy and falls back to the authored one, so source
   checkouts work unchanged. `tests/e2e/test_packaging.py` builds the wheel
   and looks inside — without it the force-include could rot invisibly,
   since the fallback keeps every other test green.

   **Landmine cleared:** a tracked `__init__.py` at the repo root made the
   checkout directory importable as `tasktree` (the directory is named
   `tasktree`), and pytest's rootdir insertion let it shadow `src/tasktree`
   for tests in package-rooted directories. Deleted; full pyramid green.
3. ✅ **Part 3 done (2026-08-03):** `_schema_validate` in `parser.py` checks
   the merged tree; `jsonschema` is a runtime dependency;
   `schema_error_message` (recipe_schema.py) does the friendly formatting.

   **Placement — plan correction.** The plan put validation immediately
   post-prune, *before* object construction. Measured: that preempts 27
   hand-written checks at once, breaking their pinned tests and doing
   slice 8's migration in one lump — the opposite of additive. Validation
   therefore runs **after** the hand-written checks and **before**
   `recipe.evaluate_variables()`, which keeps every intent of the pipeline
   order that matters: pruned tree (unreachable defects stay tolerated),
   and nothing structural unvalidated before an `eval:` variable runs a
   shell command. Slice 8 flips the order naturally as each manual check
   is deleted.

   Exception: the variable-form checks live *inside* variable evaluation,
   so the schema does reach those recipes first — nine pinned tests in
   `test_parser.py` moved to the new wording (they now assert the location,
   e.g. `variables.my_var.env`). Those checks are already schema-covered,
   so slice 8 can delete them first.

   **The formatter earns its place**: jsonschema's raw message for a
   missing `cmd` prints the entire task schema. `schema_error_message`
   keeps the reason and locates it in recipe terms (`tasks.build.inputs[0]`,
   `tasks['build.release']` when the name itself has dots), rewords `oneOf`
   failures as the list of accepted forms, and turns `not: {required: [...]}`
   — used only to keep one runner kind's fields off the others — into
   "'dockerfile' is not valid for this runner's type".

   **Name validity is deliberately *not* the schema's job** (this is a
   correction to decision 3's "rewrite the name-key patterns"): the merge
   already reports a bad local name lazily, so an unreferenced one never
   breaks a run. Keeping the dotted patterns would have turned an empty
   variable name from a deferred error into a hard parse failure. The
   merged-tree patterns now accept any name, except that `default` must
   still fail to match (it declares a default, not names one).

   **Fallout worth knowing about:** the container-based nested-invocation
   tests mount only `src/`, so a validating tt inside the container could
   not find the schema at the repo root — they now mount the schema
   directory too (an installed wheel carries its own copy). Two test
   recipes were also using config that parses but does nothing: a
   parameterized dep with a bare-string argument (rejected by
   `parse_dependency_spec` the moment it is invoked) and a runner keyed
   `shell:` instead of `interpreter:` (silently ignored, leaving the task
   on the default interpreter).

   Gate: `tests/integration/test_schema_validation.py` (self-contained).
   On v1.3.2 five new-rejection tests fail with exactly "ValueError not
   raised"; the tolerance test errors on the slice-5 `prune_unreachable`
   argument; four pass (valid recipes still parse, hand-written wording
   unchanged, lazy name errors still lazy). Full pyramid green.

### Slice 7 — hash change ✅ done (2026-08-06)
Decision 5's *behaviour* is delivered; its literal "unrendered templates"
form is not, and deliberately so — see "What is not done" below.

What landed:
- `Recipe.referenced_values(task_name, runner_name)` reads `var.*`/`env.*`
  references off the **raw merged tree** (the built Task has had its
  variable references substituted away) via `collect_template_refs`, takes
  the transitive closure through variable definitions, and resolves them.
  The resolved runner's own definition is walked too, so an env var in an
  interpreter preamble, a `working_dir`, or a container's volumes/env_vars
  counts like one in the command.
- `hash_task(..., referenced_values=...)` folds them in, but only when
  non-empty, so tasks referencing neither keep the hash they had and the
  one-time re-run after upgrade is limited to tasks this concerns.
- **`var.*` is now a real render-time namespace** (the slice-9 discovery):
  `build_task_config` gets `variables=` at the executor's call site and
  `_VarNamespace` resolves the dotted names imports produce a segment at a
  time. This had to come *after* the hash change — an expression reference
  is never substituted into the command text, so until referenced values
  were hashed, editing such a variable would not have re-run the task.

**A trap worth remembering:** a *third* `hash_task` call site existed in
`cli_commands/execute_dynamic_task.py`, computing the hashes that state
pruning validates against, from a duplicated argument list. Adding an
input to the other two made it disagree, so every state entry was pruned
on every run and tasks re-ran forever. All three now go through
`Executor.task_hash`, the only place the inputs are listed. Any future
hash input must be added there and nowhere else.

**What is not done: parse-time variable substitution still stands.** The
plan wanted the hash built from unrendered templates, which means deleting
the substitution pass in `Recipe.evaluate_variables`. Probed: with it
disabled only **two** unit tests fail, which looks safe and is not. A
variable used in an *input pattern* (`inputs: ["{{ var.dir }}/*.txt"]`) is
resolved by that pass before the pattern is matched against the
filesystem; without it the task matches no files, looks permanently fresh,
and silently stops re-running when its inputs change. No test caught it —
`tests/integration/test_hash_sensitivity.py::TestVariablesInInputPatterns`
now does, and should be treated as the gate for any attempt to remove the
pass. Doing it properly means rendering inputs/outputs on the freshness
path (pipeline step 8), which is its own slice, not a tail of this one.
The hash contract does not depend on it: values are in the hash either
way.

Gate (`tests/integration/test_hash_sensitivity.py`, self-contained): on
v1.3.2 four fail — the direct env reference, the two runner-field
references, and the expression-referenced variable — and seven pass.

**Original scope follows.**
Hash becomes unrendered templates + referenced `var.*`/`env.*` values via the
walker (decision 5). **Tests first**: variable change → re-run; env change →
re-run; one env reference per rendered field type (cmd, working_dir,
inputs/outputs, runner preamble/volumes/env_vars). Changelog notes the
one-time state invalidation and the new env sensitivity.

**Also lands here: `var.*` as a real render-time namespace** (discovered
during slice 9, 2026-08-06). `var.*` is substituted *textually at parse
time* and `build_task_config` is called from the executor without
`variables=` at all, so the task render context has no `var` namespace.
Consequence: **a `var.*` reference inside any Jinja expression fails to
render** — `{{ var.greeting | upper }}` errors in a plain import-free
recipe exactly as it does in an imported one, on this branch and on
v1.3.2. Only whole-block references work, because those never reach Jinja.
This is why slice 9's namespacing fix, though necessary, cannot make the
PR #212 review's example work on its own.

It belongs in this slice rather than earlier because enabling it alone
would be a silent incremental-execution bug: the hash covers the `cmd`
string, parse-time substitution bakes whole-block variable values into
it, and an expression reference stays literal — so editing the variable
would not change the hash and the task would not re-run. Decision 5's
warning is exactly this hazard. Sequence within the slice: hash inputs
first, then pass `variables=` at the executor's `build_task_config` call
site.

The namespace object needed is a small one, validated during slice 9 and
then reverted as premature (recover it from that session if useful): a
`_VarNamespace(dict)` in `task_config.py`, alongside the existing
`_DepNamespace`/`_EnvNamespace`, whose `__missing__` resolves a dotted
merged name a segment at a time — `var.build.greeting` looks up
`build.greeting` in the flat evaluated-variable map, an intermediate
segment that is only a prefix returns a namespace scoped to it, and an
unknown name raises the existing "Variable 'x' is not defined" wording
rather than Jinja's "'dict object' has no attribute". Keeping the value
map flat this way also preserves `{{ var.name.upper() }}`, which a nested
dict would break. Tests exist for the shape in
`tests/integration/test_imported_jinja_expressions.py::
TestPlainRecipesShareTheLimitation` — they assert today's failure and
flip to asserting success when this lands.

### Slice 8 — retire hand-written checks *(long tail, in progress)*
**Started 2026-08-08.** Two things had to be settled before any check could
go, and they govern the rest of the slice:

1. **Validation had to move ahead of construction.** The shape checks are
   load-bearing where they stood: delete the `cmd`-required one with
   validation running afterwards and a raw `KeyError('cmd')` escapes
   instead of any message. Validation now runs immediately after pruning
   (where slice 6 originally wanted it), so construction reads fields the
   schema has guaranteed. Twelve pinned messages migrated in that commit.
2. **"Covered by the schema" is not sufficient — it must be covered on
   *every* path that reaches the check.** `runner_from_config` is also the
   machine-config loader's constructor (`config.py`), and machine config
   files are not schema-validated at all. Its checks (`type`/`engine`
   enums, field types) are therefore the only validation on that path and
   **must stay**, however redundant they look from the recipe side.

   A third consideration: **a check that teaches the fix is worth more than
   the schema's description of it.** The `args`-written-as-a-mapping check
   showed the list form; the schema can only say "not of type 'array'".
   That advice moved into `schema_error_message`'s remediation hints rather
   than being lost. Any other check in that category should move the same
   way before it retires.

Retired so far: `cmd` is required; a task must be a dictionary; task
`runner`/`interpreter` must be a name or a mapping; and in
`Task.__post_init__`, the input/output entry type, the one-pair rule for a
named entry, and the string path. `raise ValueError` in `parser.py`:
**128 → 116**.

**The tail is much shorter than "~128 hand-written checks" suggests.**
Applying the rule above, most of what remains is not eligible at all:

- **A second, unvalidated entry point.** `runner_from_config` and
  `parse_interpreter_spec` are the machine-config loader's constructors
  (`config.py`), and machine config is never schema-validated — so runner
  field/enum checks and the interpreter type checks stay.
- **Public API.** `parse_arg_spec` is exported in `tasktree.__all__`, so
  its arg-shape checks (one key per entry, config is a mapping, no unknown
  keys) guard callers we don't control, even though the schema covers all
  three for recipes.
- **Runs before validation.** `raw_merge._validate_top_level_keys` reports
  which *file* carried a bad key, which the post-merge schema cannot; the
  reachability traversal's defensive checks are decision 2's, by design.
- **Not expressible in JSON Schema.** Named input/output identifiers,
  duplicate names across entries, min/max-vs-choices exclusivity, type
  inference consistency, variable cycles, dependency existence.

What is left that is genuinely eligible is small and worth doing only when
touching the surrounding code. Treat the slice as effectively complete
rather than a standing backlog, and apply the rule to any new check
instead.

**Original scope follows.**
One manual structural check deleted per commit, its pinned tests updated to
the new wording as each goes. Only checks now covered by the schema are
eligible; graph/lifecycle checks (§1) stay. This slice can trail after the
branch merges.

### Slice 9 — block-scan var-ref namespacing ✅ done (2026-08-06)
Landed as planned below, with one correction that matters for reading the
rest of this entry: **namespacing was only half the reported problem.** The
PR #212 review's example still does not render, because `var.*` inside a
Jinja expression is unsupported everywhere — see the addition to slice 7,
which now owns that half. What slice 9 fixes is the *scope*: the reference
is now rewritten to `var.<namespace>.<name>` wherever it sits in the
expression, so it can never be resolved against the importing file's
variables.

The review's "or, worse, silently resolves to the wrong variable" case is
**not reachable today** — with no `var` namespace in the render context,
an un-namespaced reference errored rather than quietly using the
importer's value. It becomes reachable the moment slice 7 makes `var` a
render-time namespace, which is precisely why this fix had to land first.

What landed: `rewrite_var_refs(node, namespace)` in `template_refs.py`
(block-then-reference, `var.*` only, values not keys);
`VAR_REFERENCE_REWRITE_PATTERN` and `_namespace_var_refs` deleted from
`raw_merge.py`, its four call sites switched over. Tests:
`tests/unit/test_template_refs.py::TestRewriteVarRefs` (filters,
conditionals, mixed prefixes, multiple blocks, nested namespace chains,
text outside blocks), the two known-gap tests in `test_raw_merge.py`
flipped to parity, and `tests/integration/test_imported_jinja_expressions.py`
for the end-to-end scope behaviour. Gate: that integration file's
`test_reference_is_resolved_under_its_namespace_not_bare` fails on v1.3.2
(the failure there names the bare `greeting`, proving the importer's scope
was being used); the other four pass. Full pyramid green.

**Original plan follows.**

### Slice 9 — block-scan var-ref namespacing (as planned)
**Problem** (found in PR #212 review, pinned as a known-gap regression net by
`tests/unit/test_raw_merge.py::TestVariableMerging::
test_var_ref_inside_jinja_filter_is_not_namespaced` and
`::test_var_refs_in_if_else_expression_are_not_namespaced`):
`raw_merge._namespace_var_refs` rewrites `{{ var.X }}` via
`VAR_REFERENCE_REWRITE_PATTERN`, which only matches when the reference is the
**entire content** of the template block (`^var\.NAME$` modulo whitespace and
the `{{`/`}}` delimiters). A `var.*` reference used inside a larger Jinja
expression in an imported file — a filter (`{{ var.greeting | upper }}`) or a
conditional referencing two variables (`{{ var.a if var.flag else var.b }}`)
— is not the whole block, so the regex finds no match and the reference is
left pointing at the importer's own (unnamespaced, possibly nonexistent or
wrong-scope) variable name. This is not a new regression: v1.3.2's
enumerated-field rewrite was narrower still (didn't cover dep-argument
templates or inline runner/interpreter defs at all, per the slice 4
expected-divergences entry) and never handled expressions either — so fixing
this closes a pre-existing shared gap rather than introducing a new
divergence; no new expected-divergences entry is needed once it lands.

**Fix — reuse the slice 2 walker instead of a second regex.**
`template_refs.py` already solves "find every reference inside a `{{ ... }}`
block, however it's nested in the expression" for `collect_template_refs`
(`_TEMPLATE_BLOCK` finds each block, `_REFERENCE` finds every
`prefix.name` inside it — the same two-step this pattern needs). Maintaining
a second, weaker regex in `raw_merge.py` for namespacing is exactly the kind
of drift the walker was built to prevent (three consumers already share it
per its module docstring; namespacing becomes the fourth). Concretely:

1. Add `rewrite_var_refs(node, namespace) -> Any` to `template_refs.py`,
   next to `collect_template_refs`. Walks a raw subtree the same shape as
   `_namespace_var_refs` does today (recurse into `dict`/`list`, act on
   `str`, **values only** — keys are section/item names, never templates,
   so key-walking would be wrong here even though `collect_template_refs`'s
   own walk does cover keys for its own, different purpose).
2. For each string, run `_TEMPLATE_BLOCK.sub(...)` so only text inside
   `{{ ... }}` blocks is ever touched (plain text containing the substring
   `"var."` outside a block must not change). Within each block, run
   `_REFERENCE.sub(...)`, rewriting only the matches whose captured prefix
   is `"var"` (`{name!r}` → `f"var.{namespace}.{name}"`) and leaving
   `arg`/`env`/`tt`/`dep`/`self` matches in the same block untouched.
3. Delete `VAR_REFERENCE_REWRITE_PATTERN` and `_namespace_var_refs` from
   `raw_merge.py`; its four call sites (local task namespacing, runner
   namespacing, variable-value namespacing, interpreter namespacing —
   `raw_merge.py` lines ~199, ~228, ~246, ~267 as of this PR) call
   `template_refs.rewrite_var_refs` instead.
4. Known trade-off to accept explicitly, not silently: `_REFERENCE` permits
   whitespace around the dot (`var . greeting`) where the old pattern didn't,
   and the rewrite re-emits `prefix.namespace.name` without preserving any
   such internal whitespace. Harmless (Jinja doesn't care), but worth one
   sentence in the commit message so it doesn't read as an oversight.

**Tests first, in `tests/unit/test_template_refs.py`** (mirrors that file's
existing per-prefix/expression coverage for `collect_template_refs`):
- `{{ var.greeting | upper }}` → `{{ var.build.greeting | upper }}`
  (filter — the case this slice exists for).
- `{{ var.a if tt.uid == 0 else var.b }}` → both `var.a` and `var.b` gain
  the namespace and `tt.uid` is left alone — covers a mixed-prefix block,
  where only the `var.*` matches must be rewritten.
- `{{ var.a if var.flag else var.b }}` (all three references are `var.*`)
  → all three gain the namespace — covers the plan's original if/else
  example, where every reference in the block is in-scope.
- Multiple independent blocks in one string (`"{{ var.a }}-{{ var.b }}"`)
  both rewritten.
- A block with no `var.*` reference (`{{ arg.x }}`) returned unchanged.
- Plain text containing the literal substring `var.` outside any `{{ }}`
  block left untouched.
- Whole-block form (`{{ var.x }}`) still rewritten — parity with today's
  behaviour, so this is a superset fix, not a rewrite.

**Then flip the two regression tests added in this PR** (`test_raw_merge.py`)
from asserting the current unnamespaced output to asserting the namespaced
output, deleting their "known gap" comments — they become ordinary parity
tests once the fix lands, same as
`test_var_refs_in_imported_cmd_are_namespaced` already reads for the
whole-block case.

**Sizing**: one session — the walker and regexes already exist; this is
mostly `rewrite_var_refs` plus its tests, then a mechanical swap at the four
call sites with the full pyramid re-run after.

### Slice 10 — render tasks instead of substituting them *(re-planned 2026-10-16)*
Identified during slice 7; re-scoped on 2026-10-16 after tracing every
consumer of the fields it touches. `Recipe.evaluate_variables` still ends
with a text-substitution pass (`parser.py:586` onward) that rewrites
`{{ var.* }}` **in place** in each reachable task's `cmd`, `desc`,
`working_dir`, `inputs`, `outputs` and `args`, using an enumerated field
list and the regex `substitute_variables` (`substitution.py:30`). It is the
last thing standing between the pipeline and its §1 step 8 ("render tasks
one-by-one in dependency order").

**Do not simply delete it.** Probed during slice 7: disabling the pass
fails only **two** unit tests, both of which merely assert that `task.cmd`
is substituted at parse. What it hides is that input and output patterns
are matched against the filesystem *without ever being rendered*. The
failure shape is worth stating precisely, because it is silent in the worst
way:

- An unrendered input pattern is still a non-empty string, so the "no
  inputs → always run" escape at `executor.py:638` does **not** fire;
  `_check_inputs_changed` then matches zero files, outputs exist, and the
  task is **skipped**. The first run is correct and it never re-runs again.
- An unrendered *output* pattern fails the mirror way: it never matches, so
  `_check_outputs_missing` always reports it missing and the task **always**
  runs. Noisy rather than silent, but equally wrong.

The gate is `tests/integration/test_hash_sensitivity.py::TestVariablesInInputPatterns`,
written for exactly this reason.

#### What the first plan got wrong

It read as "fix two freshness functions, then delete the pass". Three facts
found while re-planning make it bigger, and change its shape:

1. **Seven consumers, not two.** `task.inputs` / `task.outputs` are read
   by: the freshness input list (`_get_all_inputs`, `executor.py:1575`);
   the output-missing check (`_expand_output_paths` / `_check_outputs_missing`,
   `executor.py:1719` / `:1739`); the **task hash** (`task_hash` hashes
   `task.outputs`, `executor.py:1975`); inherited dependency inputs and
   dep-output-as-input (`get_implicit_inputs`, `graph.py:575-583`);
   `{{ dep.*.outputs.* }}` resolution, which both reads producer outputs and
   writes back `task.outputs` (`graph.py:392-413`); `{{ self.inputs.* }}` /
   `{{ self.outputs.* }}` resolution (`substitution.py:411`); and `--show`
   (`show_task.py:86`).
2. **A partial Jinja render is impossible, so the pass cannot be swapped
   in place.** `_build_environment` uses `StrictUndefined`
   (`rendering.py:49`). At parse time `arg.*` is not yet known, so
   rendering `"{{ var.dir }}/{{ arg.x }}"` with only `var` in context
   *raises* rather than leaving `arg.x` alone. The regex pass is inherently
   partial; Jinja is not. There is no halfway house where the same pass
   becomes a Jinja pass at the same point in the pipeline — rendering has
   to move to where the full context exists, which is point of use.
3. **Patterns are invocation-dependent once rendering moves.** `var.*` is
   the same for every invocation of a task, which is why one up-front pass
   has worked. But `get_implicit_inputs` already renders a dependency's
   output patterns with *that dependency's* resolved args
   (`graph.py:578`), and the same task can appear in the order under
   different args. So point-of-use rendering is per `(task, args)` pair,
   not once per `Task` object — and must not write back into the shared
   `Task`.

#### Constraints the sub-slices have to respect

- **Ordering.** `resolve_dependency_output_references` and
  `resolve_self_references` run *before* the execution loop
  (`executor.py:780`, `:784`) and inject output/input path text into
  `cmd`. If those paths still hold `{{ var.* }}`, the later task render
  resolves them — it works by accident, but it means a variable's *value*
  is re-rendered as a template, so a value containing `{{ ... }}` becomes
  template injection. Rendering must therefore happen before these passes
  consume the paths, not after.
- **Hash and state: hash the *unrendered* output, deliberately.** `task_hash`
  hashes `task.outputs`; stop substituting and it hashes the unrendered
  template instead. Do **not** "fix" this by hashing the rendered output —
  `task_hash` has to be invocation-independent, because `State.prune`
  reproduces it from `{executor.task_hash(task) for task in recipe.tasks.values()}`
  (`cli_commands/execute_dynamic_task.py:131`) with **no args available**,
  and prunes any reachable task whose stored hash is not in that set.
  Outputs may legitimately contain `{{ arg.* }}` — parameterised output
  paths are a supported feature (`graph.py:524-526`) — so a rendered-output
  hash would give one task many valid hashes, only one of which pruning can
  compute. Every other invocation's state entry would be pruned on every
  run and parameterised tasks would re-run forever: the exact failure slice
  7's trap records. Invocation variance belongs in `args_hash`, the other
  half of the cache key (`hasher.py:202`).
  Sensitivity is not lost by hashing the template: `referenced_values`
  already folds in the value behind every `var.*`/`env.*` the task
  references, and it covers references that appear in *no* task field at all
  (an env var in a runner preamble), so hashing rendered text would be a
  second mechanism covering a subset of the first. This is also decision 5's
  own point — hashing values rather than rendered text is what makes
  `eval:`/`read:`/env-sourced indirection work uniformly.
  The change does invalidate state for every task with a variable in an
  output, so those re-run once after upgrade. Covered by the existing §3
  state-reset decision; add a changelog line.
- **Two consumers cannot move into the execution loop.** Argument defaults
  are read and Click-converted at `parser.py:3022`, `:3086` and `:3234`,
  and for parameterised dependency defaults at `graph.py:563` — all while
  the CLI is still assembling arguments, necessarily before any `arg.*`
  context exists. `desc` and `inputs` are displayed by `--list` / `--show`
  (`list_tasks.py:88`, `show_task.py:86`), which run on the eager
  `root_task=None` path with no task render at all. These need their own
  render at their own point of use, restricted to `var.*`/`env.*`/host
  `tt.*` — which is legitimate there precisely because `arg.*` genuinely
  is not known yet.

#### Sub-slices

- **10a — the freshness path (the gate) ✅ done (2026-10-17).** Input
  patterns render in `_get_all_inputs`, output patterns in
  `_expand_output_paths` (no longer a static method) with `args_dict`
  threaded through `_check_outputs_missing` and
  `_output_files_to_modified_times`, and inherited dependency patterns in
  `get_implicit_inputs`. The substitution pass stayed in place throughout,
  so nothing that worked before changed — rendering an already-substituted
  pattern is a no-op.

  Three things it turned up:
  - **`dep.*` and `self.*` in a pattern are deferred, explicitly.**
    `_render_field` populates neither namespace, and both resolve against
    *another* task's invocation, so rendering such a pattern raises instead
    of matching. `Executor._resolved_after_patterns` asks the slice 2
    walker whether a pattern references either, and leaves it verbatim if
    so — which keeps today's behaviour (it matches nothing) rather than
    turning it into an error. `tests/fixtures/self_ref_dep_resolved_before_self`
    proves dep references in *inputs* are a supported, tested feature, so
    this is not hypothetical. **Deleting that guard is slice 10b's visible
    outcome**, and the fixture is its gate.
  - **Inherited named inputs were being passed down as dicts.** The
    no-outputs branch of `get_implicit_inputs` did
    `implicit_inputs.extend(dep_task.inputs)`, so a dependency's
    `{name: path}` input landed in a list of glob patterns as a dict.
    Fixed in passing; both branches share one path extraction now.
  - **Rendering is injected, not imported.** `get_implicit_inputs` takes a
    `render_pattern` callable because an inherited pattern renders against
    the dependency's invocation: graph.py says which pattern belongs to
    which invocation, the executor knows how to render. Without the
    callable it falls back to `substitute_arguments`, so the function's
    existing callers and tests are unchanged.

  Also extracted `Executor._split_task_args`: the execution path's inline
  exported/regular argument split, now shared with the pattern renderer
  rather than copied into it.

  **Gate run (2026-10-17):** unit 1534 passed, integration 336 passed, e2e
  47 passed. The 21 Docker e2e tests cannot run on this machine — their
  fixture raises when no daemon is reachable — so CI's ubuntu leg is the
  only place they are covered for this slice.
- **10b — cross-task references stop injecting into unrendered text ✅ done
  (2026-10-17).** `cmd` and `working_dir` render with the `self` namespace
  in scope (`Executor._rendered_self_maps` feeds `build_task_config`'s
  `inputs_named`/`indexed`/`outputs_*`, which existed and were simply
  unused), against paths `_render_pattern` has already rendered. The
  textual `self` substitution of those two fields is gone.

  **The two halves interlock, so they landed in one commit.** Narrowing the
  self pass alone breaks `tests/fixtures/self_ref_dep_resolved_before_self`:
  `{{ self.inputs.source }}` yields the input's text, and that input is
  `{{ dep.generate.outputs.filename }}`, which the command's render cannot
  resolve. So dep references are now resolved in **input** patterns too —
  `resolve_dependency_output_references` already covered `cmd`,
  `working_dir` and `outputs`, and inputs were simply the gap. With that in
  place the 10a deferral narrows from dep-and-self to **self alone**, which
  is a correction to this plan: a self-reference in a pattern names the very
  set the renderer is building, so it cannot be resolved without deciding an
  order within that set. `_resolved_after_patterns` therefore survives
  10b, narrowed, rather than being deleted.

  **What 10b does *not* achieve, and why.** End to end, a variable value
  containing `{{ ... }}` is still rendered twice: the parse-time pass writes
  the value into the pattern text, and 10a renders patterns. Only 10d closes
  that. The injection step itself is fixed and covered at unit level
  (`TestSelfNamespaceRendering`, `tests/unit/test_executor.py`); the
  end-to-end case is parked as a **running `expectedFailure` gate**,
  `TestNothingIsRenderedTwice` in `tests/integration/test_pattern_rendering.py`.
  An unexpected pass there means 10d has landed and the marker comes off.

  **Behaviour changes to know about:**
  - A bad self-reference in `cmd` is now reported when the task renders,
    not when the execution order is resolved. It surfaces per task in
    dependency order, which is what pipeline step 8 intends, but it means
    earlier tasks in the order run first. `resolve_self_references`'s own
    unit tests were restated to the narrower contract, and the behaviour
    they covered is now tested on the executor.
  - In `--only` mode a dep reference in an *input* now raises the same
    "unknown task" error it already raised in `cmd`, since the pass runs
    with only the invoked task in the order.
  - `_FieldNamespace`'s "no such name" error gained the fuller wording of
    the pass it replaces (`(none - all inputs are anonymous)` plus the
    `Hint:` line), so error quality did not drop on the way across.

  **Still textual, deliberately:** `resolve_self_references` keeps argument
  defaults, and `resolve_dependency_output_references` keeps everything —
  migrating `dep.*` to the render namespace would mean `_DepNamespace`
  losing the pass's ability to tell "unknown task" from "not a dependency"
  (pinned by `tests/integration/test_dependency_outputs.py:141`), and its
  only behavioural payoff is blocked by the parse pass anyway. Fold it into
  10d, where the pass goes.

  **Gate run (2026-10-17):** unit 1539 passed, integration 336 passed +1
  xfailed, e2e 47 passed (Docker legs unrunnable here).
- **10c — the fields that cannot wait for the point of use ✅ done
  (2026-10-17).** `render_arg_spec` / `render_static_value` in `parser.py`
  replace the regex pass over `desc` and the argument specs, **in the same
  place**: these fields cannot name an argument — a description is printed
  by `--list` with no invocation at all — so they do not need point-of-use
  rendering, and one early render is the right shape for them.

  **A correction to this plan.** It said to render these "at display time"
  and "before Click conversion", i.e. to move them. They do not move;
  only the mechanism changes. That also means **10d does not delete the
  whole pass** — a narrowed, correctly-scoped static render stays. What 10d
  deletes is the substitution of `cmd`, `working_dir`, `inputs` and
  `outputs`.

  `var.*`, `env.*` and the task-independent `tt.*` builtins are resolved
  (the `tt` half added 2026-10-18, Kevin's call, after probing showed that
  a default naming `{{ tt.project_root }}` reached the shell as that
  literal text — a silent wrong answer, present since before this branch).
  `host_builtin_variables` in `parser.py` is now the single definition of
  those values, shared with `Executor._collect_early_builtin_variables`,
  which adds the three only a running task can supply. Descriptions and
  argument specs also get `tt.task_name`, since unlike a runner definition
  they belong to one known task.

  **Refused here, with an error naming what is allowed** (following the
  runner restriction's pattern): `tt.working_dir`, which is resolved during
  execution and may itself name an argument; and `tt.timestamp` /
  `tt.timestamp_unix`, which would change the task's arguments on every run
  and so re-run it every time. Passing them through, as before, means
  handing the shell a literal and calling it success.

  A value naming `arg.*`, `dep.*` or `self.*` is still returned untouched —
  see the `self.*` analysis below.

  **Two findings:**
  - **Templated `choices` have never worked, and not for a rendering
    reason.** `_parse_arg_dict` validates default-against-choices while the
    *recipe* is parsed, before variables are evaluated, so it compares a
    rendered default with unrendered choices and rejects the recipe before
    anything runs. Deferring that validation to the point of use belongs
    with the validation pipeline, not here. Parked as a running
    `expectedFailure` gate, `test_a_filter_in_a_choice_is_rendered`.
  - **`Executor._substitute_args` was dead production code — deleted**
    (Kevin's call, 2026-10-18). A two-line wrapper round
    `substitute_arguments` that `_render_field` had superseded; nothing in
    the package called it and only its own three unit tests kept it looking
    alive. `substitute_arguments` itself stays (graph.py, substitution.py),
    with its own tests.
  - Also corrected: the dependency-argument error told users "variables are
    substituted at parse time", explaining a mechanism that is on its way
    out rather than the reason. It now says a dependency argument passes a
    value down from the calling task, so only that task's arguments are in
    scope.

  **`--show` is left alone deliberately.** It prints `task.inputs` as
  stored, so while the pass survives it shows substituted text and after
  10d it will show the templates. That is the better output for `--show`
  and is 10d's to confirm, not a regression to pre-empt here.

  **Gate run (2026-10-17):** unit 1546 passed, integration 338 passed +2
  xfailed, e2e 47 passed (Docker legs unrunnable here).
- **10d — delete the substitution of commands and patterns ✅ done
  (2026-10-18).** Variables now reach a task's `cmd` and `working_dir` when
  it runs, and its `inputs`/`outputs` when they are matched. The pass is
  **narrowed, not removed**: it still renders `desc` and the argument specs,
  per 10c's correction.

  **The deferred half of 10b landed first.** A dependency's output path is
  injected into the consumer's command, which is itself about to be
  rendered, so a path carrying a template was rendered twice. With the
  parse-time pass still in place this made no observable difference, which
  is exactly why it had to be fixed *before* the deletion exposed it.
  `substitute_dependency_outputs` takes a `render_output` callable and
  `resolve_dependency_output_references` an injected `render_pattern`,
  tracking each task's invocation arguments so a producer's path renders
  against its own invocation.

  **`TestNothingIsRenderedTwice` passes and its marker is gone.** It needed
  both halves: 10b fixed the injection step, 10d removed the pass that
  wrote values into pattern text for 10a to render. Either alone left the
  value going through a render it should never have seen. Keeping it as a
  running `expectedFailure` rather than a note in this document is what
  reported the moment it came right.

  **The two unit tests slice 7 predicted are restated, not dropped.** Both
  assert what an import guarantees, which is the *scope* a reference
  resolves in rather than when: they now check the reference was rewritten
  to the imported namespace (`echo {{ var.sub.greeting }}`) and that the
  name carries the imported file's value, with the root's same-named
  variable as the contrast they always existed to draw.

  **Still textual, and now the only such place: runner fields.**
  `evaluate_variables` substitutes interpreter `cmd`/`preamble`,
  `working_dir`, volumes, ports, env_vars and build/run args with the
  regex. So a filter in a runner field does not work, and that is the
  natural companion to slice 11 (host runners never render their fields at
  all). Neither is slice 10's.

  **`--show` now prints templates** for `cmd`/`inputs`/`outputs` rather
  than substituted text, as 10c anticipated. That is the better output for
  a command whose job is to show what a task *is*.

  **Gate run (2026-10-18), the full pyramid for the first time** — Docker
  became available on the machine partway through, so the Docker legs ran
  here rather than only in CI: unit 1550 passed, integration 350 passed +1
  xfailed (the `choices` gate), e2e 76 passed / 3 skipped.

**Payoff, restated honestly.** One mechanism instead of two, and §1 step 8
finally true. The user-visible win is consistency: because the parse pass
is regex, filters and conditionals work in `cmd` today but **not** in
inputs, outputs or arg defaults, so `inputs: ["{{ var.dir | lower }}/*.txt"]`
fails confusingly. `--show` also gains the option of displaying either the
raw or the rendered form.

**Sizing**: 10a is a session on its own; 10b and 10c a session each; 10d is
small but gated on all three. Two to three sessions in total, full pyramid
per increment, and it is a freshness-path change — so it wants its own
session and should not be squeezed into the tail of another slice.

### Slice 10e — an ordered resolver for a task's own fields *(half done)*
**Family 2 is done (2026-10-18); family 1 is not started.** The two
families below turned out to need different machinery in different places,
so they are no longer one slice.

**Family 2 — `self.*` between patterns ✅ done.** `src/tasktree/field_order.py`
decides the order a task's own patterns render in, so each follows the ones
it names, and reports a loop with both ends named. There is nothing
circular about this family: by the time patterns are rendered the
invocation's arguments are known, so the only ordering needed is between
the patterns themselves. The module takes a render callback, since
rendering belongs to the executor.

Positions count paths rather than YAML entries, matching the indexed view
`Task.__post_init__` builds, so `{{ self.inputs.1 }}` means the same thing
to the resolver as to the renderer. A reference to something the task does
not have makes no edge, so the render is reached and reports it with the
names that do exist.

The freshness path now reads the indexed views from that one ordered
render, so the duplicated named-or-anonymous flattening in
`_get_all_inputs` and `_expand_output_paths` is gone, and so is
`_resolved_after_patterns` — **the last of 10a's deferrals**.

**Family 1 — `self.*` in an argument default ✅ done (2026-10-18), bar one
gated case.** `Executor.resolve_arg_specs` stages the work:
`parse_task_args` was split into matching the values that were *given* and
filling the defaults, with a `resolve_specs` hook in the seam, and the
executor is now built before arguments are parsed rather than after. The
arguments given on the command line and the defaults naming no
self-reference are settled first, the patterns rendered against those, and
the remaining defaults settled last.

The staging is what makes the overridden case right: a pattern naming
`{{ arg.config }}` renders with the value the caller passed, so a default
naming that pattern sees the override rather than the default it replaced.
A pattern naming an argument still waiting on its own default is a real
loop and says so; a pattern naming an argument that merely has no value
yet is not, so the specs come back untouched and the familiar "missing
required argument" is reached instead.

Both halves of `parse_task_args` go through one conversion helper, so there
is still a single place that knows how a value becomes its declared type —
the duplication that made three `hash_task` call sites disagree was not
worth repeating.

**A separate pre-existing defect, found here and since fixed (2026-10-25,
Kevin's call): a dependency named as a bare string got no argument defaults
at all.** `parse_dependency_spec` returned `args=None` for that form and
nothing filled them in later, so even a plain literal default was missing
and the task failed with a leaked `_ArgNamespace` name. The positional and
named parsers both filled defaults; the bare-string branch was the odd one
out. Verified identical on c5ad5c7, so it predates this branch.

It had a second symptom with no templates involved at all: reached
directly a task had its defaults and so an args hash, reached as a bare
dependency it had neither, so one task took two cache keys and left two
state entries (`fc148921__3733df25` and `fc148921`). Those now agree, at
the cost of one re-run per affected task.

`_bare_dependency_args` returns `None` rather than an empty dict when there
is nothing to fill, so a dependency taking no arguments keeps its cache
key; a task that does not exist is left alone, so the existing "not found"
report is unchanged; and an argument with **no** default is left out rather
than reported, since making it raise there would fail recipes that get away
with it today because nothing references the value.

**It also corrects something recorded above.** The arg-defaults branch of
`resolve_self_references` is *not* dead — it is dead only for the invoked
task, whose defaults `parse_task_args` consumes too early. For a
dependency it is live, because `resolve_execution_order` runs twice (once
in the CLI at `execute_dynamic_task.py:124`, again inside
`Executor.execute_task` at `executor.py:751`) and the pass rewrites the
default in between. That double resolution is a smell worth its own look:
the two passes can see different task state.

**The original note on why this looked expensive**, kept because the
reasoning held up — the cost was in the staging, not the line move: The staged resolution is clear enough — resolve the defaults
that name no `self.*`, build a partial args dict, render the patterns with
it, then resolve the remaining defaults, and call anything still unresolved
a cycle. What makes it more than a resolver is *where* it has to happen:
`parse_task_args` consumes defaults at `execute_dynamic_task.py:104` and
the `Executor` — which owns rendering — is not built until `:109`. So the
CLI's argument assembly has to be reordered to create the executor first.

That is the riskiest edit in this area (Click parsing, exported arguments
and dependency arguments all hang off it) for the smallest payoff in it:
`self.*` in a default is broken today in both directions, silently on the
invoked task and with a leaked internal on a dependency, and nobody has
reported it. **The cheap alternative is to refuse it** with an error saying
a default cannot name the task's own inputs, and delete the dead
arg-defaults branch of `resolve_self_references` — which would also fix the
leaked `_ArgNamespace` name. Kevin's call.

**Gate run (2026-10-18), full pyramid:** unit 1559 passed, integration 353
passed +1 xfailed, e2e 76 passed / 3 skipped.

### Slice 10e-1 — the original proposal, for reference
Raised by Kevin on 2026-10-18, asking whether `self.*` in an argument
default could be supported for the acyclic cases. It can, but the cycle is
not the one it looks like.

**The cycle does not run input-to-input.** Resolving `self.inputs.src` in an
argument default needs input `src` *rendered*; rendering a pattern needs the
argument values; the argument values need their defaults. So the loop is
**default → pattern → arg → default**. Two distinct families exist:

1. `self.*` in an **argument default**, blocked by that loop.
2. `self.*` in a **pattern** (`inputs: [b: "{{ self.inputs.a }}.bak"]`),
   blocked because a pattern would name the very set being rendered. This is
   what `_resolved_after_patterns` defers today.

**The acyclic subset is larger than first described.** An earlier note in
this plan said `self.*` in a default could only work when the referenced
pattern has no `arg.*` references. That is too pessimistic: with resolution
in dependency order, `args: [target: {default: "{{ self.inputs.src }}"}]`
plus `inputs: [src: "build/{{ arg.config }}/x"]` resolves fine as long as
`config`'s own default does not reference `self.*` — resolve `config`,
render `src`, then resolve `target`. Only a genuine loop is unresolvable.

**Shape of the work.** A small resolver over one task's own fields: nodes
are each argument default, each named and indexed input, and each named and
indexed output; edges come from the `self.*` and `arg.*` references in each;
topologically sort, resolve in that order, and report a cycle as an error
naming the loop. `graphlib.TopologicalSorter` is already a project
dependency and already used for the task graph, so the machinery exists.

**Why it is worth its own slice.** It closes *both* deferrals with one
mechanism, and family 2 is what finally deletes `_resolved_after_patterns`
and the arg-defaults branch of `resolve_self_references`. It wants to land
**after 10d**, so it is built against patterns that no longer have variable
values substituted into them.

**Sizing**: one session for the resolver and its unit tests, plus a second
pass to retire the two deferrals it replaces.

### A pre-existing defect found in review, not fixed: imported `use:` references
An imported file's own interpreters are namespaced on import, but an
`interpreter: {use: name}` reference to one is not, so the reference names
nothing and the recipe fails with `unknown interpreter 'py'`. It affects
both an inline runner on an imported task and a task-level `interpreter`.

**Verified identical on `main`**, so it predates this branch. Raised in the
PR #212 review. Whether an imported file should be able to use the
interpreters it defines is a design question rather than a typo, and the fix
lands in the import/namespacing code, so it is recorded rather than taken.

Gates: `TestImportedInterpreterUseReferences` in
`tests/integration/test_imported_variables_and_runners.py`, two
`expectedFailure` tests that report themselves when this is addressed.

One incidental observation: on `main` both cases report the *inline*
runner's error, because interpreters resolve eagerly there. On this branch
each case reports its own, which is lazy validation doing its job.

### Slice 11 — host runners never render their fields ✅ done (2026-12-05)
`_substitute_builtin_in_runner` was reached only from the Docker execution
path and from `_current_image_fingerprint`, both guarded by
`isinstance(env, ContainerisedRunner)`, so a host runner's interpreter
reached the shell as raw text. `Executor._render_interpreter` now renders
`cmd` and `preamble` on the host path too — the same step a containerised
runner's interpreter already got on its way into the container.

**It renders at execution, not in `resolve_environment`**, which runs
before the task is hashed: the hash holds the unrendered definition plus
the values behind its references (decision 5), so rendering earlier would
fold rendered text into it.

**The symptom was worse than this plan recorded.** Not
`env.TT_PROBE: command not found` but no error at all: `export
MARKER={{ env.TT_PROBE }}` word-splits, the shell sets `MARKER` to `{{`,
and the task reports success having written the wrong value.

**`var.*` already worked on this path** — the parse-time runner
substitution still handles it, which is the last textual substitution left
(see slice 10d). Only `env.*` and the host-global `tt.*` were missing, and
writing the tests is what showed which: the `var` case passed before the
fix and the other two did not.

**A correction: a host runner's `working_dir` is not rendered late, it is
ignored entirely.** `runners: {sh: {working_dir: sub}}` leaves a host task
running in the project root, so there was nothing to render. Whether a host
runner should set a working directory at all is a design question, not a
rendering one — honouring it now would change behaviour for anyone who has
set it and seen it do nothing. Recorded, not taken.

The tests assert the **rendered content**, which was the point: the slice 7
tests covering these fields pass on the strength of the hash counting the
reference and would pass with no rendering at all.

**Gate run (2026-12-05):** unit 1604 passed, integration 366 passed +3
xfailed, e2e 48 passed (Docker not running on this machine; CI covers it).

### Slice 12 — rewrite only what Jinja evaluates ✅ done (2026-12-05)
Found while reviewing PR #212. `rendering.py`'s `_SELF_NAMESPACE` /
`_DEP_OUTPUT` and `template_refs.py`'s `rewrite_var_refs` all substituted
over whole block *text*, so they reached into places Jinja never evaluates
and changed what the author wrote.

**The fix is `src/tasktree/template_spans.py`**, which answers the question
the rewrites needed to ask first: which spans of the text will Jinja
actually evaluate. `sub_in_code(pattern, repl, text)` is a drop-in for
`pattern.sub(repl, text)` that runs the substitution over those spans and
nowhere else. All three rewrites now go through it.

**Not Jinja's own parser**, which the earlier note proposed. An AST says
what a template *means* but not where in the source each name sat, and
regenerating source from one would rewrite far more than the handful of
names in question. The scanner instead tracks what the rewrites actually
need: block boundaries, string literals, and `{% raw %}` regions.

**What is excluded, and why each matters:**
- a **string literal** inside a block — `{{ "note: self.value" }}` rendered
  as `note: this.value`, silently;
- a literal naming a **dependency output** — the subscript rewrite landed
  inside the quotes and the template no longer parsed, so a correct
  template was reported as malformed, which was the worse of the two;
- a **`{% raw %}` block's contents**, handed back verbatim by Jinja however
  much they look like a template;
- **everything outside a block**, and a **comment** (`{# ... #}`), which
  the old regex already skipped by accident and is now skipped on purpose.

**A bonus the old regex got wrong:** a block's end is now found *after*
skipping string literals, so `{{ "}}" ~ var.x }}` is one block rather than
one cut short at the literal's delimiter.

**Discovery is unchanged.** `collect_template_refs` still scans whole
blocks: over-matching there is harmless and documented, and narrowing it
would risk missing a reference, which is the failure that matters on that
side.

**Gate run (2026-12-05):** the four `expectedFailure` gates are passing
tests, so unit went from 4 xfailed to 0 — unit 1630 passed, integration 369
passed +3 xfailed (the `choices` gate and the two imported-`use:` gates),
e2e 48 passed (Docker not running here; CI covers it).

### A pre-existing defect found in review, not fixed: imported `use:` references
An imported file's own interpreters are namespaced on import, but an
`interpreter: {use: name}` reference to one is not, so the reference names
nothing and the recipe fails with `unknown interpreter 'py'`. It affects
both an inline runner on an imported task and a task-level `interpreter`.

**Verified identical on `main`**, so it predates this branch. Raised in the
PR #212 review. Whether an imported file should be able to use the
interpreters it defines is a design question rather than a typo, and the fix
lands in the import/namespacing code, so it is recorded rather than taken.

Gates: `TestImportedInterpreterUseReferences` in
`tests/integration/test_imported_variables_and_runners.py`, two
`expectedFailure` tests that report themselves when this is addressed.

One incidental observation: on `main` both cases report the *inline*
runner's error, because interpreters resolve eagerly there. On this branch
each case reports its own, which is lazy validation doing its job.

### Slice 11 — host runners never render their fields ✅ done (2026-12-05)
`_substitute_builtin_in_runner` was reached only from the Docker execution
path and from `_current_image_fingerprint`, both guarded by
`isinstance(env, ContainerisedRunner)`, so a host runner's interpreter
reached the shell as raw text. `Executor._render_interpreter` now renders
`cmd` and `preamble` on the host path too — the same step a containerised
runner's interpreter already got on its way into the container.

**It renders at execution, not in `resolve_environment`**, which runs
before the task is hashed: the hash holds the unrendered definition plus
the values behind its references (decision 5), so rendering earlier would
fold rendered text into it.

**The symptom was worse than this plan recorded.** Not
`env.TT_PROBE: command not found` but no error at all: `export
MARKER={{ env.TT_PROBE }}` word-splits, the shell sets `MARKER` to `{{`,
and the task reports success having written the wrong value.

**`var.*` already worked on this path** — the parse-time runner
substitution still handles it, which is the last textual substitution left
(see slice 10d). Only `env.*` and the host-global `tt.*` were missing, and
writing the tests is what showed which: the `var` case passed before the
fix and the other two did not.

**A correction: a host runner's `working_dir` is not rendered late, it is
ignored entirely.** `runners: {sh: {working_dir: sub}}` leaves a host task
running in the project root, so there was nothing to render. Whether a host
runner should set a working directory at all is a design question, not a
rendering one — honouring it now would change behaviour for anyone who has
set it and seen it do nothing. Recorded, not taken.

The tests assert the **rendered content**, which was the point: the slice 7
tests covering these fields pass on the strength of the hash counting the
reference and would pass with no rendering at all.

**Gate run (2026-12-05):** unit 1604 passed, integration 366 passed +3
xfailed, e2e 48 passed (Docker not running on this machine; CI covers it).

### Slice 12 — parse template blocks instead of pattern-matching them
Found while reviewing PR #212. `rendering.py`'s `_SELF_NAMESPACE` /
`_DEP_OUTPUT` and `template_refs.py`'s `rewrite_var_refs` all operate on
block *text*, so `{{ "note: self.value" }}` renders as `note: this.value`,
and `{{ "see var.greeting" }}` is namespaced to `var.build.greeting` on
import. Silent mutation, narrow in practice (a string literal that happens
to contain `self.`/`dep.`/`var.`). Verified in both places.

The durable fix is to parse the block rather than pattern-match it —
Jinja's own parser can supply the AST, and rewriting on the AST cannot
touch a literal.

**A second symptom of the same cause is fixed (2026-10-25):** `\b` in
`_REFERENCE` matched after a dot, so `{{ foo.var.bar }}` read as a
reference to `var.bar` and, on import, had its text rewritten as though
`var` were the namespace prefix. A `(?<![\w.])` lookbehind expresses the
actual rule — a prefix counts only at the start of a path — and that case
is now a passing test rather than a gate.

**What is left for the AST rewrite is text Jinja treats as literal**, which
no lookbehind can distinguish from code:

- a string literal — a quote is not a word character, so
  `{{ "see var.greeting" }}` still matches;
- a `{% raw %}` block's contents — `{% raw %}{{ var.x }}{% endraw %}` is
  rewritten to `var.<ns>.x` although Jinja renders it verbatim (found in a
  later review, 2026-12-05, and gated).

Correct already, and now pinned so it stays that way: a Jinja comment
(`{# var.x #}`) is not scanned at all, so nothing in one is discovered or
rewritten; and a reference passed to a filter (`{{ a | default(var.x) }}`)
*is* discovered, which the lookbehind could have broken.

**Gates added 2026-10-25** (from the PR #212 review's own request for a
regression test), three `expectedFailure` tests that will report the moment
this lands: `TestStringLiteralsInsideTemplates` in
`tests/unit/test_rendering.py` for the `self.` and `dep.` rewrites, and
`TestStringLiteralsAreNotNamespaced` in `tests/unit/test_template_refs.py`
for the import-side `var.` rewrite.

**One correction to the description above:** only the `self.` case is
silent. `{{ "see dep.build.outputs.x" }}` has the subscript rewrite applied
*inside the quotes*, producing text that will not parse, so a correctly
written template is reported as `Malformed template (line 1): expected
token 'end of print statement', got 'build'`. That is arguably the worse
symptom of the two, since it accuses the user's own template.

**Sequence with slice 10.** These are the same work seen from two sides:
slice 10 moves rendering to point of use, and slice 12 makes the rewrites
that rendering depends on trustworthy. Doing 12 **first** is tempting, but
10a is the piece that removes a silent-wrong-answer risk and lands with no
behaviour change, so the recommended order is 10a → 12 → 10b → 10c → 10d,
with 11 droppable in anywhere.

**Sizing**: one session, concentrated in `rendering.py` and
`template_refs.py` plus their unit tests.

## 5a. User-visible behaviour changes, for release notes

Collected here because the repository has no CHANGELOG to put them in, and a
reviewer asked (rightly) where a release note would come from. Whoever cuts
the release should lift this list; if a CHANGELOG is added, this section
should move into it rather than be duplicated.

- **Unknown or misspelled fields are now errors.** Previously ignored, so a
  typo meant a task quietly did the wrong thing.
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
- **Filters and conditionals now work everywhere a template does** — input and
  output patterns, argument defaults, descriptions — not only in `cmd`.
- **Task-independent `tt.*` builtins now resolve in descriptions and argument
  defaults.** `tt.working_dir`, `tt.timestamp` and `tt.timestamp_unix` are
  refused there with an error naming what is allowed; previously all of them
  reached the shell as literal text.
- **A bad `self.*` reference in a command is reported when the task renders**,
  not when the execution order is resolved, so earlier tasks in the order run
  first.
- **`--show` prints templates** for `cmd`, `inputs` and `outputs` rather than
  substituted text.

## 6. Rough sizing

Slices 0–3 are each comfortably a single working session; slice 4 is several
sessions and the main risk concentration; slices 5–7 are likely a session
each; slice 8 is piecemeal filler for spare capacity in any session; slice 9
(planned) is a single session once picked up.

The follow-on slices, re-sized 2026-10-16: slice 10 is two to three sessions
across its four sub-slices (10a one on its own, 10b and 10c one each, 10d
small but gated on the other three); slices 11 and 12 are a session each and
independent of one another. Slice 10 is a freshness-path change with a
silent-wrong-answer failure mode, so none of its sub-slices should be
squeezed into the tail of another slice's session.
