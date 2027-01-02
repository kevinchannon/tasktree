#!/usr/bin/env bash
# Checks that the installed tt runs an ad hoc script, adds nothing to its output
# and passes on its exit code.
set -euo pipefail

# Older versions can be checked too. Search the guide, as GitHub Actions makes tt
# colour its help, which splits up the names of options. grep reads all of the
# output, without -q: tt fails if its reader stops early
if ! tt --docs | grep -e '--ad-hoc' > /dev/null; then
  echo "::notice::This version of tt does not have ad hoc scripts"
  exit 0
fi

folder=$(mktemp -d)
cat > "$folder/greet" <<'SCRIPT'
#!/usr/bin/env -S tt -a
args:
  - name: { default: world }
cmd: |
  echo hello {{ arg.name }}
  exit 3
SCRIPT
chmod +x "$folder/greet"

check() {
  local output code=0
  output=$("$@" --name=Ann 2>&1) || code=$?
  output=${output//$'\r'/}
  if [[ "$output" != "hello Ann" || $code -ne 3 ]]; then
    echo "::error::'$*' gave exit code $code, and this output: $output"
    exit 1
  fi
}

check tt -a "$folder/greet"
# Windows does not use a script's first line
if [[ "$OSTYPE" != msys* ]]; then
  check "$folder/greet"
fi
echo "✓ tt runs ad hoc scripts"
