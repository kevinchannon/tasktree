# Changelog

User-visible changes. GitHub releases list the merged pull requests; this file
says what changes for someone using `tt`.

## 1.8.0

### Before you upgrade

Some commands and recipes that worked before need to change:

- **Text that starts with `--`, or with a dash and a letter, is the name of an
  argument.** To give it as a positional value, put it after `--`, as in
  `tt test -- --verbose`, or name the argument, as in `tt test flags=--verbose`.
- **Giving an argument two values is an error.** The last one was used, and the
  others were ignored.
- **An exported argument with a hyphen in its name has an underscore in the
  environment**: `$dry-run` sets `dry_run`, not `dry-run`.
- **An argument's name can only have letters, digits, hyphens and underscores**,
  and cannot start with a hyphen. Declare `file`, not `--file`. Editors that use
  the schema point out a name that is not valid.
- **An argument cannot be called `help`**, as `--help` is for help. Give it
  another name.
- **These cannot be declared in the same task**: two arguments with the same
  name, two whose names differ only in hyphens and underscores, and `no-name`
  next to a `bool` called `name`.

A task that has an argument with a hyphen in its name may run once more after
you upgrade.

### Giving arguments to tasks

- **Arguments can be given as `--name value` or `--name=value`**, as well as
  `name=value`.
- **A `bool` argument is a flag**: `--name` sets it and `--no-name` unsets it.
- **Arguments can have short names.** Declare `f|file` to use `-f value`.
- **Arguments can have hyphens in their names.** `out-dir` is `--out-dir` on the
  command line and `{{ arg.out_dir }}` in the recipe, where it could not be used
  before. `tt --list` and error messages show the name with hyphens, even if it
  is declared as `out_dir`.

### Ad hoc scripts

- **`tt -a <script>` runs a file that has the fields of one task**, so that a
  script can have Tasktree's arguments and help without a recipe. Start it with
  `#!/usr/bin/env -S tt -a` to run it like any other program. See "Ad Hoc
  Scripts" in the user guide.

### Help for tasks

- **`tt <task> --help` shows what a task is for and the arguments it takes**, and
  runs nothing. `-h` does the same.
- **Arguments can have a description.** Add a `desc` to one to show it in the
  task's help.

### Variables

- **Each `eval:` variable runs at most once per `tt` command**, and only if
  something uses it. Recipes can now rely on this. It was already so, except that
  `tt --pull-runners` and `tt --check-runner-updates` could run one again for
  each runner if there was a mistake in any of them, or if its command failed.

### Fixes

- **A task's in-line runner can have a `dockerfile`.** Docker refused the name
  that the image was given, so it could not be built.
- **The error for a missing interpreter names it on Windows too.**

### Editor support

- **Ad hoc scripts have a schema**, so that editors can check and complete them.
  `tt -a --schema` prints it. See "Editing a Script" in the user guide.
- **Completion suggests an ad hoc script's own arguments** after `{{ arg.`.
- **Completion no longer suggests exported arguments after `{{ arg.`**, where
  they cannot be used.

## 1.7.0

### Updating runner images

- **`tt --pull-runners` pulls the images that a recipe's runners use**, and says
  what changed. Follow it with a runner's name to pull only that one.
- **`tt --check-runner-updates` reports which images have an update**, and pulls
  nothing. It needs Docker's `buildx` plugin.

### Containerised tasks

- **Checking whether a task is up to date is faster.** It starts one container
  to look up the task's files, not two. Recording the files after a task runs
  takes one instead of two as well.
- **There is no longer a limit on how many patterns a task can have on
  Windows.** They were part of a command, whose length Windows limits.
- **A changed file is no longer missed in an Ubuntu 26.04 image** if its name
  has bytes that are not valid UTF-8. Two such files could be taken for one, so
  that a task was skipped although its input had changed.

### Configuration files

- **The default runner in a configuration file can use a recipe's variables in
  every task.** A task failed with "Variable 'tag' is not defined" unless
  something else in the run used the variable too.
- **A task that uses that runner is skipped when nothing has changed.** It ran
  every time. Each such task runs once more after you upgrade.

### Python versions

- **Python 3.14 is now tested**, along with 3.11, which is still the oldest
  version that Task Tree supports.

## 1.6.0

### Before you upgrade

- **State has moved** from `.tasktree-state` to `.tasktree/state/`, with a file
  for each recipe. The first recipe that you run takes over the old file, so its
  tasks stay up to date. The tasks of any other recipe in the project run once
  more.
- **Check your `.dockerignore`.** If it lists `.tasktree-state`, add
  `.tasktree/state`. Otherwise an image built with `COPY . .` changes whenever a
  task runs, and its tasks are never up to date.
- **Your `.gitignore` needs no change.** The new folder has one of its own, and
  you can remove `.tasktree-state` from yours.

### Several recipes in one project

- **Running a recipe with `--tasks` no longer discards the state of the
  others**, which made their tasks run again although nothing had changed.
- **A task is no longer skipped because another recipe has an identical one**
  that is up to date. The two can do different things, such as when they use
  `{{ tt.recipe_dir }}`.
- **`--clean` works with `--tasks`** for a recipe in another folder. It looked
  for the state in the recipe's folder, and removed nothing.
- **`--clean` removes the state of every recipe** in the project, including a
  `.tasktree-state` from an older version.

### Installing with Nix

- **Each release can be used as a Nix flake**, to provide `tt` and `tt-lsp` in a
  project's devShell, or to run `tt` without installing it. The user guide says
  how.

## 1.5.0

### Before you upgrade

Most recipes need no changes. These are the changes that can stop a working
recipe, or make it do something else. The sections below have the details.

**Now an error:**

- Unknown or misspelled fields, in recipes and in config files. They were
  ignored.
- A value passed to a dependency that does not suit the argument's type,
  `choices`, `min` or `max`, and a list, a map or `null`.
- A dependency written as just a task's name, such as `deps: [build]`, when that
  task has an argument with no default. It was an error only if the command used
  the argument.
- Literal braces passed to a dependency, such as `{{ .Names }}`. Wrap them in a
  `{% raw %}` block.
- `{{ arg.* }}`, `{{ self.* }}` and `{{ dep.* }}` in an argument's `default` or
  `choices`. Use them in the task's `cmd` instead.
- `{{ arg.* }}` and other references to a task in an `eval:` variable, and
  `{{ arg.* }}` in a runner or an interpreter.
- An environment variable that is not set, in an input or output pattern. Give
  it a `default`.
- Python methods in templates, such as `{{ env.get('HOME') }}`. Use
  `{{ env.HOME | default('/root') }}`.

**Works differently, without an error:**

- Templates inside a file read by `read:`, the output of an `eval:` command or
  the value of an environment variable are no longer filled in.
- A `read:` path in an imported recipe is relative to that recipe, not to the
  main one.
- A runner's `working_dir` is used on the host, where it was ignored.
- A Docker runner in a config file builds from the folder holding its
  Dockerfile, not from the project root. Add `context: .` to keep the old way.
- Docker images have new tags, `tt-env-<runner>-<hash>`. The old images are left
  for you to remove.
- `tt --list` shows one row for each import. Use `tt --list <label>` to see the
  tasks inside it.
- On Windows, wildcards are case-sensitive.
- `--force` and `--only` also force the `tt` calls in a task's command, so these
  runs can take longer.

**Many tasks run once more** the first time, because Task Tree now tracks more of
what they depend on.

### Built-in documentation

- **`tt --docs` prints the user guide** for the installed version, with a short
  note for AI agents at each end.
- **`tt --schema` prints the JSON schema** for recipe files.

### Running an existing image

- **A containerised runner can name an `image`** instead of a `dockerfile`. It
  is pulled by Docker when missing, from whichever registry its name gives.
- **`platform`** sets the `os/arch` of either kind of Docker runner.

### Docker images

- **Projects no longer overwrite each other's images.** Each image's tag now
  ends with a code for its project: `tt-env-<runner>-<hash>` instead of
  `tt-env-<runner>`. Scripts that use the old tag need to change, and images
  under the old tags are left for you to remove.
- **A change to an image's settings now re-runs its tasks**, such as an `ENV`
  line in a Dockerfile. Only changes to its files used to count.
- **A Docker runner in a config file now gets the documented default
  `context`**, which is the folder holding the Dockerfile. It was the project
  root. If a build relies on that, add `context: .` to the config file.
- **Each containerised task re-runs once** after upgrading, because the image
  is now recorded in a different way.

### Templates

- **Templates now work in the arguments passed to a dependency.** Only
  `{{ arg.name }}`, written exactly like that, was filled in; anything else was
  passed on as written. `arg.*`, `var.*`, `env.*` and most of `tt.*` can be
  used. The [user guide](src/tasktree/README.md#parameterized-dependencies)
  says which cannot, and why.
- **Literal braces passed to a dependency now need a `{% raw %}` block**, such
  as `{{ .Names }}` for `docker ps --format`.
- **`default` and `is defined` now work on an environment variable that is not
  set**, as in `{{ env.NAME | default('x') }}`, which was an error.
- **A misspelled `arg.*` or `tt.*` name is explained**, with a list of the
  names that exist.
- **An argument called `items`, `values` or the like now gets its own value.**
  It was filled in with a description of a Python method.
- **The methods of a Python dictionary cannot be called on a namespace**, as in
  `{{ env.get('HOME') }}`. Use `{{ env.HOME | default('/root') }}` instead.
- **Filters and conditionals now work on `var.*` in runners**, as in
  `{{ var.mode | upper }}`. Only `{{ var.mode }}`, written exactly like that,
  was filled in.
- **`var.*` now works in every interpreter**: those in the `interpreters`
  section, and those written inside a task. It reached the shell as written.
- **A misspelled `var.*` name in a runner is reported when the task runs**, as
  in a command, so the task's dependencies run first.
- **A task whose runner uses `var.*` re-runs once** after upgrading.
- **Templates now work in a runner's `dockerfile`, `context`, `flake` and
  `devshell`.** A path with a template in it was never found. Mistakes in these
  fields are still reported before any task runs.
- **Templates now work in a `str` argument's `choices`**, and in the `default` beside
  them. The default was compared with the choices before either was filled in,
  so the recipe was rejected.
- **`--list`, `--show` and `--tree` no longer fail when a Dockerfile or a flake
  is missing.** They only print, so they do not need it.

### Variables

- **The command of an `eval:` variable is filled in before it runs.** It can use
  `{{ var.* }}`, `{{ env.* }}` and the `{{ tt.* }}` that do not depend on a
  task, such as `cat {{ var.path }}`. The shell was given the braces as they
  were written, so this worked only for a command that printed them. Using
  `{{ arg.* }}`, `{{ tt.task_name }}` or anything else that belongs to a task is
  now an error, because no task is running yet. Any other braces, such as a Go
  template, are left for the command.
- **Filters and other expressions work on variables used in variables**, such as
  `"{{ var.name | upper }}"`. They were left as they were written.
- **A variable that uses `env.*`, `tt.*`, `arg.*`, `self.*` or `dep.*` works
  wherever those do**, such as in a runner, in the arguments passed to a
  dependency and with a filter. Before, some places used its text as written.
- **Filters work on the outputs of dependencies**, as in
  `{{ dep.build.outputs.app | upper }}`.
- **A task that uses such a variable, or the output of a dependency, runs once
  more** after upgrading.
- **Text from outside a recipe is no longer a template (breaking).** The contents
  of a `read:` file, the output of an `eval:` command and the value of an
  environment variable are used exactly as they are. `{{ env.SECRET }}` in a file
  was replaced with the value of `SECRET`. If you relied on this, put the
  reference in the recipe, next to the variable: `"{{ var.text }}-{{ var.name }}"`.
- **A `read:` path in an imported recipe is relative to that recipe.** It was
  relative to the main recipe, so a recipe in another folder could not read its
  own files. If you wrote such a path to suit the main recipe, change it to be
  relative to the file that it is in.

### Arguments

- **The error for a missing argument shows its `choices`**, on the command line
  and for a dependency. Only a wrong value used to show them.
- **`tt --list` shows the `choices` of arguments**, as in
  `environment:str {dev|staging|prod}`.
- **Arguments of type `path`, `datetime`, `email`, `hostname`, `ip`, `ipv4` and
  `ipv6` can have a `default`.** Any default was refused, including the user
  guide's own example, `{ type: path, default: "." }`.
- **Those arguments can have `choices` too.** Values are compared as the
  argument's type: `2026-01-01` matches `2026-01-01T00:00:00`, and the case of an
  `email` or a `hostname` does not matter. The task is given the value as it was
  typed.
- **A `float` argument's `default`, `choices`, `min` and `max` can be whole
  numbers**, as in `{ type: float, default: 1 }`.
- **`{{ arg.* }}`, `{{ self.* }}` and `{{ dep.* }}` in an argument's `default` or
  `choices` are now an error (breaking).** Arguments are settled before the task
  starts, so these were usually left as they were written, and the task's command
  was given the braces. `self.*` and `dep.*` did work in the `default` of a
  dependency that was passed one of its other arguments. If you relied on that,
  use them in the task's `cmd` instead.

### Arguments of dependencies

- **Values passed to a dependency are checked against the type, `choices`, `min`
  and `max` of its arguments (breaking).** `deps: [{build: [nope]}]` ran `build`
  with a value that `tt build nope` refuses, and a value written without quotes
  could be outside the range or of the wrong type, such as `1.5` for an `int`.
  Such a recipe now stops with an error before any task runs.
- **`deps: [build]` is an error if `build` has an argument with no default
  (breaking)**, as `deps: [{build: {}}]` already was. The error names the
  argument, shows its `choices` and comes before any task runs. It came from the
  command of `build`, and only if that used the argument. Pass a value, or give
  the argument a default.
- **Only text, numbers and true/false can be passed to a dependency (breaking).**
  For a list, a map or `null`, the command was given Python's text for it, such
  as `None`. A date without quotes caused a crash; the error now says to put it
  in quotes.
- **A value of the wrong type for a dependency is explained**, naming the tasks
  and the argument. It was reported as a mistake in how `tt` was called.

### Working directories

- **A runner's `working_dir` now works on the host.** It was accepted and then
  ignored, except in containers. It is relative to the project, and a task's own
  `working_dir` is relative to it. If a runner in one of your recipes or config
  files sets `working_dir` and is not containerised, its tasks now run in that
  folder, and their `inputs` and `outputs` are looked for there. To keep them
  where they were, remove the runner's `working_dir`. The
  [user guide](src/tasktree/README.md#execution-runners) now describes it.
- **A task whose `working_dir` holds a template notices changes to its files.**
  They were looked for in a folder with the template's own text as its name, so
  a task with only inputs was skipped when they changed, and one with outputs
  ran every time.
- **A task notices changes to the outputs of a dependency that has a different
  `working_dir`.** They were looked for in the task's own folder, so the
  dependency ran again but the task that uses its outputs did not.
- **A task's `working_dir` can be a folder that only the container has**, when its
  runner has a `working_dir` too. The task failed unless the project had a folder
  of the same name.

### Mistakes in recipes

- **A mistake in a config file is reported once.** The warning was repeated many
  times in each run.
- **A working directory that does not exist is named as the problem.** The
  message was "Command not found", or was about a temporary script.
- **A dependency on a task that does not exist is reported in one line**, with
  the task that names it. It printed a Python traceback.
- **A dependency loop is reported in one line**, showing the loop. It printed a
  Python traceback too.
- **Circular imports, and tasks that call themselves, are reported on every
  terminal.** Where the output's encoding had no `→`, as is common on Windows
  when output is redirected, the message was replaced by a Python traceback.
- **A `tasks:` section that is not a mapping is explained**, with the file that
  it is in. `tasks: []` is now an error like any other list, where it counted as
  having no tasks. A `tasks:` with nothing after it is still allowed.

### Input and output patterns

- **Patterns mean the same thing in every runner.** They used to depend on the
  Python version on the host and on the image's shell in a container. The
  [user guide](src/tasktree/README.md#glob-patterns) has the full syntax.
- **`{a,b}` now works.** It was documented but matched nothing. In `outputs`,
  there must be a file for each alternative.
- **In containers, `**` now finds files at any depth.** It used to look exactly
  one directory down, so deeper changes went unnoticed. It does not go through
  links to directories.
- **In containers, hidden files now match, and a pattern can contain spaces.**
- **On the host, `foo/**` now finds every file below `foo`** on every version of
  Python. Before 3.13 it found nothing.
- **On Windows, wildcards are now case-sensitive**, as on other platforms. A
  pattern such as `src/*.C` no longer finds `main.c`.
- **Tasks may re-run once after upgrading**, because they now track files that
  they used to miss.
- **A containerised task no longer fails after its command succeeds** because
  one of its patterns matches nothing.
- **An output with `[` in its name no longer makes its task run every time.**
- **An image without `sh`, `find` or `stat` can be used.** Its tasks run every
  time, with a warning naming what is missing.

### Listing imported tasks

- **`tt --list` no longer expands imports.** Each import gets one row, above
  your own tasks. `tt --list <label>` lists what is inside it, with dots for
  nested imports (`tt --list build.docker`).
- **A recipe file can have a top-level `description`,** shown on its import's
  row in place of `<label>-related tasks`.
- **`tt -T <file>`, with no task, now prints what `tt --list` prints** instead
  of a plain list of task names.
- **An import label given where a task is expected lists that import.** A task
  of the same name wins. `--force`, `--only`, `--runner` and `--interpreter`
  are errors when given with a label.
- **A name that is neither a task nor a label** prints an error followed by the
  top-level list.

### Forced runs

- **`--force` and `--only` now reach the `tt` calls in a task's command.** They
  skipped tasks that were up to date, so a forced run could leave out most of
  the work. `--only` still skips the dependencies of the task you name, but not
  those of the tasks that its command calls. The
  [user guide](src/tasktree/README.md#forcing-nested-calls) says how to leave a
  call out.

### Schema validation

- **Unknown or misspelled fields are now errors.** Previously ignored, so a
  typo meant a task quietly did the wrong thing. This includes the runner in a
  user, machine or project config file.
- **Some error messages for a malformed definition are plainer.** They name the
  file, the location and the rule, without the old worked examples.
- **Templates are rejected in `private`, `pin_runner` and `task_output`.**
  They never worked; they were silently accepted.
- **Every task that references a `var.*` or `env.*` value re-runs once** after
  upgrade, because those values are now part of its hash. One-time.
- **A change to a referenced environment variable now re-runs a task.** It used
  to go unnoticed. Only variables that the recipe refers to count; a change to
  any other does not re-run a task. Referring to a value that changes every run,
  such as `{{ env.CI_JOB_ID }}`, makes the task run every time. To avoid that,
  read the value inside the command instead, as `$CI_JOB_ID`.
- **A task with a variable in an output path re-runs once** after upgrade: its
  hash now holds the unrendered template plus the value behind it.
- **A dependency named as a bare string now gets its argument defaults**, so
  such a task re-runs once as its cache key gains the arguments it should
  always have had. It also stops running twice when reached both directly and
  as a dependency.
- **Filters and conditionals now work in task fields** — input and output
  patterns, argument defaults, descriptions — not only in `cmd`.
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
  other `{{ }}` text, and `{{ arg.* }}` in a runner or interpreter definition.
- **`--list`, `--show` and `--tree` print what they cannot evaluate** as
  written, in red, instead of failing, and do not fail on a schema error.
- **A variable whose value holds other braces**, such as a Go template passed
  to `docker --format`, now works in a command.
- **`jsonschema` is now a runtime dependency.**
