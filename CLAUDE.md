# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Task Tree (tt) is a task automation tool that combines simple command execution with intelligent dependency tracking and incremental execution. The project is a Python application built with a focus on:

- **Intelligent incremental execution**: Tasks only run when necessary based on input changes, dependency updates, or task definition changes
- **YAML-based task definition**: Tasks are defined in `tasktree.yaml` or `tt.yaml` files with dependencies, inputs, outputs, and commands
- **Automatic input inheritance**: Tasks automatically inherit inputs from dependencies
- **Parameterized tasks**: Tasks can accept typed arguments with defaults and constraints (int, float, bool, str, path, datetime, hostname, email, IP addresses)
- **File imports**: Task definitions can be split across multiple files and namespaced
- **Runner definitions**: Named execution runners (shell with custom configuration, or Docker containers with full image building support)
- **Template substitution**: Rich variable system with access to arguments, environment variables, built-in variables, dependency outputs, and task inputs/outputs
- **Docker support**: Full Docker integration with volume mounts, port mappings, build arguments, and user mapping
- **Named inputs/outputs**: Reference specific inputs and outputs by name for better clarity and DRY principles

Task Tree is a command-line tool. It is not designed to be used as a Python library, and that use is not supported. Judge compatibility by what someone running `tt` sees: its commands, recipes, config files and saved state. Internal functions and exception types can change freely, and such changes do not belong in the changelog.

## IMPORTANT! Development philosophies

### Small, incremental changes
The project team requires that each commit contains a small number of changes. Ideally, just the addition of a new line or statement in the code and an accompanying unit test (or tests) that validate the functionality of that line.

Tickets and features should be iteratively broken down until they can be implemented as a series of small commits.

When prompting the user to move to the next stage, estimate the size of the work and indicate whether you think there is sufficient usage to implement the next stage, or not. ("estimated required tokens: X, remaining usage in this session: Y tokens")

#### Track each step as a sub-issue
When the plan for a GitHub issue is confirmed and work is ready to start, give each step of the plan its own sub-issue on the main issue, so that progress is easy to follow.

#### Local Claude Code work 
When working locally on a user's machine, Claude Code should NEVER make commits - only stop and ask the user to review and commit, before carrying on with the next incremental change.

#### GitHub Claude Code integration work
When working as a GitHub agent, claude should BREAK DOWN THE TASK into small, incremental commits, AND THEN COMMIT THOSE CHANGES to the feature branch as they are made. GitHub integration Claude Code DOES NOT need to ask for permission to commit each change.

### Write tests, not ad hoc test scripts
If you are checking that a feature you are implementing has been implemented correctly, DO NOT write a bespoke test script to check the output of the app with the new functionality. INSTEAD, write a unit/integration/end-to-end test that will confirm you have correctly implemented the feature and RUN JUST THAT TEST. If it passes, you have implemented things correctly; and you can either carry on with additional parts of the feature, or run all the tests to ensure no regressions.

It is still permissible to write and run an ad hoc script to investigate/confirm the current behaviour. Although, it is better to first search for a test that does the thing that you're investigating. If one exists and is passing: then the app does the thing.

### Forcing is the exception, never the rule
Task Tree exists to decide what needs to run, so let it: use `tt test`, not `tt --force test`. A task that is skipped because nothing it depends on has changed is a correct result, not a missing one.

If a task is skipped when it should have run, or runs when it should have been skipped, THAT IS A BUG. Find out why (`tt --log-level debug` gives the reason for each decision) and report it before considering `--force`. Never force to work around it, which hides the bug and destroys the evidence.

Forcing is fine when forcing is itself what is being tested, or when the user asks for it. Say why whenever you do it.

### Skipping tests for all platforms is not acceptable
The rule that matters: a test must NEVER be silently skipped or made to unconditionally return for all platforms/configurations — that hides loss of coverage. Skipping under a *specific* condition (e.g. Docker is unavailable on macOS CI, or a behaviour is Windows-only) is fine. Any conditional `unittest.skip*` variant is acceptable for this — `skipUnless` and `skipIf` are equivalent; pick whichever reads more naturally for the condition. What is not acceptable is an unconditional skip, or a bare `return`/`pass` inside a test that quietly disables it.

### Test as we go!
We do not plan to implement all the code (maybe even with unit tests) and then write a bunch of integration tests. We PLAN END-TO-END incremental changes. This will involve writing high-level test of the functionality as early as possible, to ensure that the new feature is progressing as expected.

### Run the full test pyramid before pushing to main
The unit, integration and e2e tests must all pass before a push to `main`. This matters less on a branch with a pull request, where CI runs them: the tests affected by the change are enough before pushing there.

### Try to be efficient with token usage
Your sponsor is not made of money! Try to minimise token useage, so that we can maximise the effectiveness of Claude Code on a features per token basis. Obviously, if a thing needs doing and it takes a bunch of tokens, that's just the way it is. Just try to consider/avoid profligacy!

### Architectural philosophies

- Try to follow SOLID principles
- Try to follow the advice in "Clean Code", by Robert Martin.
- Try to keep algorithmic logic abstracted from the TYPES that the logic can be run on. This is a restatement of the Liskov Substitution principle covered in the SOLID principles
- **Small, named functions are preferred over comments**.  If a comment on WHAT the code is doing feels warranted, then refactor that code into a function with an indicative name.  Comment on WHY code is like it is are more permissible.

## Architecture

### Core Components

- **`src/tasktree/parser.py`** (~3,530 lines): Recipe parsing and object
  construction, task and runner definitions (the Runner class hierarchy and
  `runner_from_config` factory), argument specs, lazy variable evaluation, and
  the rendering of the fields that cannot wait for a point of use (a task's
  `desc` and its argument specs)
- **`src/tasktree/executor.py`** (~2,260 lines): Task execution logic, incremental execution engine, state tracking, built-in variables, subprocess management, and the rendering of task fields and patterns at the point each is used
- **`src/tasktree/graph.py`** (~730 lines): Dependency resolution using graphlib.TopologicalSorter, parameterized dependencies, cycle detection, implicit inputs inherited from dependencies
- **`src/tasktree/raw_merge.py`** (~680 lines): Import merging on plain dicts — namespacing, `run_in` blanket overrides, pinned-runner rewrites, variable-reference rewriting, reachability and pruning — all before any object is built, so the schema has a tree to validate
- **`src/tasktree/substitution.py`** (~110 lines): Finds and checks the output that a `dep.*` reference names, and a regex substituter for arguments. Everything else renders through `rendering.py`
- **`src/tasktree/docker.py`** (~490 lines): Docker image building and container execution, user mapping, volume mounts, build args
- **`src/tasktree/process_runner.py`** (~410 lines): Subprocess execution and task output modes
- **`src/tasktree/config.py`** (~300 lines): Machine-level configuration loading — a second entry point for runner construction, which validates its runner against the recipe schema's runner definition
- **`src/tasktree/config_fallback.py`** (~100 lines): Which tasks fall back to a config file's runner, or to its interpreter, decided on the merged recipe before it is built
- **`src/tasktree/task_config.py`** (~310 lines): Assembles a render context from the namespaces available to a field (`var`, `arg`, `env`, `tt`, `dep`, `self`), each raising an actionable error for a name it does not hold
- **`src/tasktree/recipe_schema.py`** (~460 lines): Schema loading, deriving the merged-tree schema and the schema for ad hoc scripts from the authored file schema, and turning `jsonschema` errors into recipe-relative messages
- **`src/tasktree/hasher.py`** (~220 lines): Task hashing for incremental execution, cache key generation, runner definition hashing
- **`src/tasktree/cli.py`** (~230 lines): Typer-based CLI with options: `--ad-hoc`, `--docs`, `--schema`, `--list`, `--show`, `--tree`, `--pull-runners`, `--check-runner-updates`, `--force`, `--only`, `--runner`, `--interpreter`, `--log-level`, `--task-output`
- **`src/tasktree/cli_commands/runner_images.py`** (~380 lines): Finds the images that a recipe's runners use, without building the recipe. `pull_runners.py` and `check_runners.py` both start from it, so they cover the same runners
- **`src/tasktree/state.py`** (~320 lines): Where each recipe's state file goes (`.tasktree/state/`), taking over the `.tasktree-state` of older versions, task execution state tracking, name-aware pruning
- **`src/tasktree/ad_hoc.py`** (~200 lines): Reads an ad hoc script (`tt -a <script>`), which has the fields of one task, as a recipe with only that task, and explains what a script cannot have
- **`src/tasktree/cli_commands/run_script.py`** (~150 lines): Runs an ad hoc script: silently, with no config files or saved state (`UnsavedState` in `state.py`), and with the command's own exit code
- **`src/tasktree/arg_names.py`** (~130 lines): Which names an argument can be declared with, and how one (`$f|out-dir`) splits into the names used in recipes and on the command line, shared by the parser, the hasher, the schema's error messages and the language server. The schema's `argName` pattern states the same rule for editors
- **`src/tasktree/types.py`** (~180 lines): Custom Click parameter types for argument validation (hostname, email, IP, IPv4, IPv6, datetime)
- **`src/tasktree/nix.py`** (~170 lines): Nix devShell realisation for `type: nix` runners
- **`src/tasktree/temp_script.py`** (~150 lines): Writes a task's command to a temporary script for the interpreter to run
- **`src/tasktree/rendering.py`** (~160 lines): The Jinja renderer — a `SandboxedEnvironment` with `StrictUndefined`, plus the rewrites that make Tasktree's `self.`/`dep.` spellings valid Jinja, and Tasktree-flavoured errors
- **`src/tasktree/field_order.py`** (~160 lines): Orders a task's own patterns so each renders after the ones it names via `self.*`, and reports a loop
- **`src/tasktree/template_spans.py`** (~190 lines): Which spans of a template Jinja will evaluate, so the rewrites below leave string literals and `{% raw %}` blocks as the author wrote them
- **`src/tasktree/template_refs.py`** (~170 lines): The generic reference walker — which `{{ prefix.name }}` references a subtree makes — shared by pruning, hashing and the runner restriction so they cannot disagree
- **`src/tasktree/freshness.py`** (~340 lines): Filesystem probing for input and output patterns, on the host or inside a container. An image that lacks the tools for it raises `CannotLookUpFiles`, and the executor then runs the task every time
- **`src/tasktree/globbing.py`** (~170 lines): What a glob pattern means — pure matching of a path against a pattern, with no filesystem access. `freshness.py` uses it to look files up, on the host and in containers
- **`src/tasktree/logging.py`** (~100 lines): Logger interface and levels
- **`src/tasktree/console_logger.py`** (~60 lines): The Rich-backed logger the CLI uses
- **`src/tasktree/__init__.py`** (~50 lines): Package exports
- **`src/tasktree/user_guide.py`** (~50 lines): The user guide that `--docs` prints — `src/tasktree/README.md`, with a primer for AI agents at each end
- **`src/tasktree/interpreter.py`** (~40 lines): The Interpreter dataclass (`cmd`, `ext`, `preamble`) and its error type
- **`src/tasktree/lsp/`**: Language Server Protocol implementation
  - **`server.py`**: Main LSP server with pygls handlers (initialize, shutdown, completion, document tracking)
  - **`builtin_variables.py`**: Built-in variable constant definitions (tt.*)
  - **`parser_wrapper.py`**: YAML parsing for variable/argument extraction (reuses tasktree parser)
  - **`position_utils.py`**: Cursor position detection utilities (task scoping, cmd field detection)

The line counts are approximate and go stale as soon as anything is added; treat them as a sense of scale, not a fact to rely on.

### Parsing and rendering pipeline

A recipe becomes a set of running tasks in this order. Each step has one job,
and the order carries the guarantees:

1. **Read** the YAML from disk.
2. **Merge imports** into one raw dict (`raw_merge.py`) — namespacing, `run_in`
   blanket overrides, pinned-runner rewrites and variable-reference rewriting,
   all as dict transforms before any object exists.
3. **Prune** to the tasks reachable from the invoked one (`--list` keeps them
   all), then to the runners, interpreters and variables those use. Errors in
   parts of the file the command doesn't use are deliberately tolerated.
4. **Schema-validate** the pruned merged tree (`recipe_schema.py`). This comes
   before anything is evaluated, so running a task never runs an `eval:`
   variable in a recipe that is not even structurally valid — pinned by
   `tests/integration/test_validation_ordering.py`. `--list`, `--show` and
   `--tree` skip this step, and consult the schema only to explain a recipe
   they cannot build.
5. **Evaluate variables** that the surviving tasks reference, lazily, so an
   expensive `eval:` or a sensitive `read:` only happens when it is needed.
   `--list`, `--show` and `--tree` only print, so they evaluate just the
   variables behind what they print (`Recipe.evaluate_for_display`), and one
   they cannot evaluate is printed as written, in red. Only the recipe's own
   text is a template: file contents, `eval:` output and environment values are
   data. A variable that uses more than other variables is kept as a template
   (`Recipe.variable_templates`) for step 7.
6. **Build** the `Task` and runner objects from the validated tree, and render
   the fields that cannot wait for a point of use: a task's `desc`, printed by
   `--list` with nothing running, and its argument specs, settled before the
   task starts.
7. **Render at the point of use** (`rendering.py`, a sandboxed Jinja
   environment). A runner's and an interpreter's fields render when a task uses
   them. A task's patterns render when they are matched against the filesystem,
   in an order that respects any `self.*` references between them
   (`field_order.py`); its command and working directory render when it runs.

Two consequences worth knowing. A pattern left unrendered would be matched
literally and match nothing, which reads as "no inputs changed" rather than as
an error — so patterns render where they are used, not earlier. And a path
used in another field (a dependency's output, a self-reference), like a variable
kept as a template, is rendered by itself and goes in as data. Never paste one
into text that is about to be rendered: that would expand it a second time.

### Key Dependencies

- **PyYAML**: For recipe parsing
- **Typer, Click, Rich**: For CLI and rich terminal output
- **graphlib.TopologicalSorter**: For dependency resolution
- **pathlib**: For file operations and glob expansion
- **docker (Python SDK)**: For Docker image building and container management
- **jsonschema**: For recipe schema validation at runtime
- **Jinja2**: For template rendering, in a sandboxed environment

## Development Commands

### Testing
```bash
uv run --extra dev python -m pytest tests/
```
`pytest` lives in the `dev` optional-dependency group, and the runtime deps live
in the project's `uv`-managed virtualenv, so tests must be run through
`uv run --extra dev` (bare `python3 -m pytest` will not see the project's deps).

The project has tests across three categories:
- **Unit tests** (`tests/unit/`): Should always be updated for any change. Makes up the bulk of code coverage
- **Integration tests** (`tests/integration/`): Test changes using the Typer CliRunner to cover end-to-end workflows across multiple modules
- **E2E tests** (`tests/e2e/`): Heavyweight tests that cover running the tool in a subprocess and/or containerized environment 

### Running the Application
The application is exposed as the `tt` console script (entry point
`tasktree.cli:cli`). Run it through `uv`:
```bash
uv run tt [task-names] [--options]
```

### Package Management
This project uses `uv` for dependency management (indicated by `uv.lock` file). Configuration is in `pyproject.toml`.

## State Management

Each recipe has its own state file in `.tasktree/state/` at the project root,
which mirrors the recipe's path (`sub/x.yaml` has `sub/x.yaml.state`). The
folder ignores itself in git; the rest of `.tasktree/` is free for files that
should be committed. State files track:
- When tasks last ran
- Timestamps of input files at execution time
- Task hashes based on command, outputs, working directory, arguments, and runner definitions
- Cached results for incremental execution

## Testing Approach

The project uses Python's built-in `unittest` framework with:
- `unittest.mock` for mocking subprocess calls and external dependencies
- `click.testing.CliRunner` for CLI testing
- Comprehensive coverage across unit, integration, and E2E test layers
- Tests verify subprocess calls, Docker operations, state management, and CLI behavior

## Task Definition Format

Tasks are defined in YAML with the following structure:
```yaml
tasks:
  task-name:
    desc: Description (optional)
    deps: [dependency-tasks]  # Can include parameterized dependencies: {dep-name: [arg1]} or {dep-name: {key: value}}
    inputs:
      - pattern1  # Anonymous glob patterns
      - name: glob-pattern  # Named inputs for reference
    outputs:
      - pattern1  # Anonymous glob patterns
      - name: path-or-pattern  # Named outputs for reference
    working_dir: execution-directory
    runner: runner-name  # Reference to runner definition, or a full inline runner definition
    interpreter: name  # Interpreter override: a name from 'interpreters', an inline {cmd, ext?, preamble?} definition, or {use: name}
    args:
      - name: arg-name  # 'a|arg-name' gives it the short name -a; {{ arg.arg_name }} in templates
        type: str|int|float|bool|path|datetime|hostname|email|ip|ipv4|ipv6
        desc: What it is for  # Optional, shown by 'tt <task> --help'
        default: value
        choices: [option1, option2]  # Optional constraint
        min: value  # Optional for numeric types
        max: value  # Optional for numeric types
        exported: true  # Export as $ARG_NAME environment variable
    cmd: shell-command  # Can use {{ var.name }}, {{ arg.name }}, {{ env.NAME }}, {{ tt.* }}, {{ dep.task.outputs.name }}, {{ self.inputs.name }}
    private: true  # Hide from --list but still executable
    pin_runner: true  # Lock this task's runner, immune to import-level overrides

runners:
  default: runner-name  # Declare the default runner by name (optional)
  runner-name:
    interpreter: bash  # String shorthand for {cmd: bash}
    # OR an inline definition:
    interpreter:
      cmd: bash  # Command tokenised (shlex) and used verbatim before the script path
      ext: .sh  # Optional temp-script extension (must start with a dot)
      preamble: |  # Optional preamble prepended to all commands
        set -euo pipefail
    # OR a reference to a named interpreter from the 'interpreters' section:
    # interpreter: { use: py }
    # OR a containerised (Docker) runner:
    # (type/engine select the concrete runner class - see "Runner Architecture")
    type: containerised  # Required alongside 'engine' for any containerised runner
    engine: docker  # Currently the only supported engine
    dockerfile: path/to/Dockerfile  # Exactly one of 'dockerfile' or 'image'
    context: build-context-dir  # With 'dockerfile' only
    # image: python:3.12-slim  # An existing image, instead of building one
    platform: linux/amd64  # Optional, for either
    volumes:
      - host_path:container_path[:ro]
    ports:
      - "host:container"
    args:
      ARG_NAME: value
    env_vars:
      ENV_VAR: value

interpreters:
  default: py  # Declare the default interpreter by name (optional); replaces the platform default (and container sh fallback) wherever no interpreter is specified
  py:  # Named interpreter, referenced via { use: py }
    cmd: python3
    ext: .py
  sh: bash  # String shorthand for { cmd: bash }

variables:
  var-name: value  # Simple string value
  var-from-env: { env: ENV_VAR, default: fallback }  # From environment
  var-from-eval: { eval: "command to run" }  # Runtime command evaluation
  var-from-file: { read: path/to/file }  # Read file contents

imports:
  - file: path/to/tasks.yaml  # Import tasks from another file
    as: namespace  # Namespace prefix for imported tasks and runners
    run_in: runner-name  # Blanket runner override for all non-pinned tasks in import
```

## Built-in Variables

Tasks have access to these built-in template variables:
- `{{ tt.project_root }}`: Root directory of the project
- `{{ tt.recipe_dir }}`: Directory containing the recipe file
- `{{ tt.task_name }}`: Name of the current task
- `{{ tt.working_dir }}`: Working directory for task execution
- `{{ tt.timestamp }}`: ISO 8601 timestamp
- `{{ tt.timestamp_unix }}`: Unix timestamp
- `{{ tt.user_home }}`: User's home directory
- `{{ tt.user_name }}`: Current username
- `{{ tt.uid }}`: Host numeric user ID (POSIX only)
- `{{ tt.gid }}`: Host numeric group ID (POSIX only)

## Key Features

### Template Substitution
Commands and paths support template substitution with multiple prefixes:
- `{{ var.name }}`: Variables defined in the `variables` section
- `{{ arg.name }}`: Task arguments passed on command line
- `{{ env.NAME }}`: Environment variables
- `{{ tt.* }}`: Built-in variables (see above)
- `{{ dep.task_name.outputs.output_name }}`: Outputs from dependency tasks
- `{{ self.inputs.input_name }}`: Named inputs of the current task
- `{{ self.outputs.output_name }}`: Named outputs of the current task

### Parameterized Dependencies
Tasks can pass arguments to their dependencies:
```yaml
tasks:
  caller:
    deps:
      - dependency: [value1, "{{ arg.mode }}"]  # Positional args
      - dependency: { key: "{{ var.name }}" }  # Named args
```

### Runner Architecture

Runners are modelled as a polymorphic class hierarchy in `parser.py`, not a
single flag-carrying struct. The runner's **class encodes its classification**;
there is no stored `type`/`engine` field on the object.

```
Runner (abstract)                    name, interpreter, working_dir, hash_fields()
├── HostRunner                       executes tasks directly on the host
└── ContainerisedRunner (abstract)   args, volumes, ports, env_vars, run_as_root, platform
    ├── DockerRunner                 dockerfile, context (Docker engine)
    └── DockerImageRunner            image (Docker engine)
```

- **Field ownership follows the hierarchy.** Host runners structurally cannot
  hold container configuration — a `HostRunner` has no `volumes`/`dockerfile`
  attributes at all. Adding a docker-only field to a non-containerised runner is
  therefore impossible to construct, not just validated against.
- **A two-level factory is the only sanctioned constructor**, mirroring the two
  discriminator axes. `runner_from_config(name, config, *, interpreter=None)`
  takes the runner's definition dict and branches solely on `type` (no `type` →
  `HostRunner`; `type: containerised` → dispatch). It knows nothing engine-specific.
  `containerised_runner_from_config(name, config, ...)` builds the concrete
  containerised runner (`engine: docker` is the only one the schema admits: a
  `DockerImageRunner` when the definition names an `image`, otherwise a
  `DockerRunner`). Neither function checks the shape of what it is
  given: which fields each kind may have, and their types, are stated in the
  schema, so every caller must validate first. Both the recipe parser and the
  machine-config loader do, and build runners through `runner_from_config` (the interpreter is resolved by the
  caller and passed in, since it needs the interpreters registry). `Runner` and
  `ContainerisedRunner` are abstract and raise `TypeError` if instantiated directly.
- **Dispatch is polymorphic.** Host-vs-container decisions use
  `isinstance(env, ContainerisedRunner)` rather than string checks on `type`/`engine`.
  Docker-specific behaviour lives in `docker.py`'s `DockerManager`, reached only for
  `DockerRunner` and `DockerImageRunner` instances.
- **Hashing keys on the runner class.** `hash_runner_definition` (in `hasher.py`)
  combines the class name with each runner's polymorphic `hash_fields()`
  (`ContainerisedRunner` contributes args/volumes/ports/env_vars and a set `platform`; `DockerRunner`
  adds dockerfile/context, `DockerImageRunner` adds image). Changing a runner's kind therefore invalidates cached
  task results.
- **Adding a new engine** (e.g. Podman) means adding it to the schema, adding a
  subclass and an `engine` branch in `containerised_runner_from_config`; a new *non-containerised* kind
  (e.g. a Nix runner) means a new `type` branch in `runner_from_config` — no new
  conditionals scattered across the executor. The recipe's `type` axis selects the
  intermediate (containerised vs not) and `engine` selects the leaf.

### Docker Integration
Full Docker support with:
- Dockerfile-based image building
- Volume mounts (read-only and read-write)
- Port mappings
- User mapping (run as non-root on Unix/macOS)
- Build arguments separate from shell arguments
- Environment variable injection

### Runner Override for Imported Tasks
When importing task files, the importing file can control which runner imported tasks use:

**Blanket Runner Override**: Apply a default runner to all non-pinned tasks in an import:
```yaml
imports:
  - file: "build.tasks"
    as: build
    run_in: docker  # All non-pinned tasks from build.tasks use docker runner
```

**Runner Pinning**: Tasks can lock their runner to be immune to blanket overrides:
```yaml
tasks:
  special_task:
    cmd: "echo special"
    runner: special_container
    pin_runner: true  # Ignores import-level run_in override
```

**Runner Namespacing**: Runners referenced by pinned tasks are imported and namespaced:
- If importing with `as: build`, runner `docker` becomes `build.docker`
- Prevents collisions between root and imported runner names
- Internal references in pinned tasks are automatically rewritten

**Precedence Order** (highest to lowest):
1. CLI `--runner` flag (overrides everything, including pinned runners)
2. Pinned task runner (`pin_runner: true` with `runner`)
3. Import-level blanket runner (`imports[].run_in`)
4. Task-level `runner` (unpinned; may be a name or an inline definition)
5. Default runner (`runners: default: <name>`)
6. Session default runner

**Interpreter precedence** (highest to lowest): CLI `--interpreter` > task `interpreter` > effective runner's `interpreter` > `interpreters: default:` > container `sh` fallback > session/platform default. A task-level `interpreter` under a merely *implied* containerised runner (tier 5/6 above) bypasses the container: the task runs on the host with that interpreter. Runner + interpreter resolution happens once, before task hashing (`Executor.resolve_environment`), so freshness checks, state tracking and execution always agree.

**Validation Rules**:
- Runner names cannot contain dots (reserved for namespacing)
- Pinned tasks must have `runner` specified
- Pinned runner validation is lazy (occurs at task invocation, not parse time)

### Schema Validation
The project includes JSON Schema definitions in `schema/` for validating recipe YAML files. `tasktree-script-schema.json`, for ad hoc scripts, is generated: run `tt script-schema` after changing the recipe schema. Neither may refer to anything outside itself, and `--schema` must never need network access.

## LSP Server Development

### Architecture Principles

The LSP server (`tt-lsp`) follows these key design principles:

1. **Parser Reuse**: The LSP server MUST reuse tasktree's own parser (`src/tasktree/parser.py`) for extracting identifiers. DO NOT reimplement YAML parsing or task/variable extraction logic.

2. **Thin Vertical Slices**: LSP features are implemented as end-to-end vertical slices, each with unit, integration, and e2e tests. Each slice delivers one complete, working feature (e.g., tt.* completion, var.* completion, arg.* completion).

3. **Small, Focused Modules**: The LSP implementation is split into small modules with single responsibilities:
   - `server.py` - LSP protocol handlers only
   - `parser_wrapper.py` - YAML parsing and identifier extraction only
   - `position_utils.py` - Cursor position detection only
   - `builtin_variables.py` - Constant definitions only

4. **Graceful Degradation**: The LSP server must handle incomplete/malformed YAML gracefully (common during editing). Use try/except with regex fallbacks where appropriate.

### Implementation Guidelines

**Adding New Completion Features:**

When adding a new completion prefix (e.g., `env.*`, `dep.*`, `self.*`):

1. **Parser Wrapper First**: Add extraction function to `parser_wrapper.py` (e.g., `extract_env_vars(text)`)
   - Unit test the extraction with valid YAML
   - Unit test with invalid YAML (should return empty list)
   - Include regex fallback if needed for incomplete YAML

2. **Position Detection (if context-aware)**: Add position detection to `position_utils.py` if needed
   - Unit test position detection with various YAML structures
   - Handle edge cases (multiline fields, nested blocks, etc.)

3. **Server Completion Logic**: Add completion handler to `server.py`
   - Reuse `_complete_template_variables()` helper function
   - Unit test completion filtering and context awareness
   - Unit test empty/missing identifier cases

4. **Integration Tests**: Add integration test to `tests/integration/test_lsp_completion.py`
   - Test full workflow: initialize → open → complete
   - Test document changes triggering re-parse
   - Test context awareness (if applicable)

5. **E2E Tests**: Add subprocess test to `tests/e2e/test_lsp_subprocess.py`
   - Test LSP protocol over stdio
   - Verify JSON-RPC request/response format

**Testing Strategy:**

- **Unit tests** should be the primary testing approach (fastest, most focused)
- **Integration tests** cover full LSP workflows across modules
- **E2E tests** verify subprocess execution and protocol compliance (slower, fewer tests)

**What NOT to Do:**

- DO NOT reimplement tasktree's parser or variable extraction logic
- DO NOT add completion logic directly to parser modules (keep separation of concerns)
- DO NOT skip unit tests in favor of integration/e2e tests
- DO NOT add features without comprehensive test coverage

### Current LSP Feature Status

**Implemented:**
- ✅ Server lifecycle (initialize, shutdown, exit)
- ✅ Document management (textDocument/didOpen, textDocument/didChange)
- ✅ `tt.*` completion - Built-in variables (10 variables from executor.py)
- ✅ `var.*` completion - User-defined variables (from variables section)
- ✅ `arg.*` completion - Task arguments (context-aware, scoped to current task)
- ✅ `env.*` completion - Environment variables (from current process env, sorted alphabetically, no scoping)
- ✅ `self.inputs.*` completion - Named task inputs (task-scoped, named only)
- ✅ `self.outputs.*` completion - Named task outputs (task-scoped, named only)
- ✅ Task name completion in `deps` lists - with self-exclusion and import-aware namespacing

**Not Yet Implemented:**
- ❌ `dep.*.outputs.*` completion - Dependency outputs
- ❌ Diagnostics (undefined variables, circular deps, etc.)
- ❌ Go-to-definition for task references
- ❌ Hover documentation for variables/tasks

### Common Patterns

**Extracting Identifiers from YAML:**

```python
def extract_identifiers(text: str) -> list[str]:
    """Extract identifiers from tasktree YAML text."""
    try:
        data = yaml.safe_load(text)
        if not isinstance(data, dict):
            return []

        # Extract identifiers...
        return sorted(identifier_list)
    except (yaml.YAMLError, AttributeError) as e:
        logger.debug(f"YAML parse failed: {e}")
        # Optional: Add regex fallback for incomplete YAML
        return []
```

**Reusing Completion Logic:**

The `_complete_template_variables()` helper function in `server.py` handles:
- Prefix matching (`{{ prefix.`)
- Template boundary detection (no completions after `}}`)
- Partial filtering (e.g., `{{ var.my` → only variables starting with "my")
- CompletionItem creation with appropriate detail/kind

Reuse this function for all new completion prefixes - DO NOT duplicate the logic.

### LSP Testing Examples

**Unit Test Pattern:**
```python
def test_extract_something_from_yaml(self):
    """Test extracting something from valid YAML."""
    yaml_text = "...\n"
    result = extract_something(yaml_text)
    self.assertEqual(result, ["expected", "items"])
```

**Integration Test Pattern:**
```python
def test_complete_prefix_after_document_change(self):
    """Test completion updates after document changes."""
    server = create_server()
    server.handlers["initialize"](InitializeParams(...))
    server.handlers["textDocument/didOpen"](...)
    result = server.handlers["textDocument/completion"](...)
    # Change document
    server.handlers["textDocument/didChange"](...)
    result2 = server.handlers["textDocument/completion"](...)
    # Assert result2 reflects changes
```

For complete LSP documentation, see `src/tasktree/lsp/README.md`.