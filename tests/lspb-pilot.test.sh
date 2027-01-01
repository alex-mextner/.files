#!/usr/bin/env bash
# Focused tests for the opt-in adapter; execution is isolated in a temporary directory.
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd -P)
adapter="$repo/bin/lspb"
t=$(mktemp -d "${TMPDIR:-/tmp}/lspb-pilot.XXXXXX")
# macOS TMPDIR can contain a symlink (/var -> /private/var) and a trailing slash.
t=$(cd "$t" && pwd -P)
trap 'rm -rf "$t"' EXIT
export LOG="$t/runtime.log"
runtime="$t/Hyper App"
cat > "$runtime" <<'SH'
#!/bin/sh
printf '%s\n' "$#" "$@" >> "$LOG"
case "$1" in
  --version) printf '%s\n' 'HyperIDE App 0.0.1-alpha.2';;
  --doctor) printf '%s\n' 'pinned worker doctor';;
  ast) printf '%s\n' '{"type":"Program"}';;
  format-preview) printf '%s\n' 'export const value = 1;';;
  --lsp) cat;;
  *) exit 99;;
esac
SH
chmod +x "$runtime"
digest() {
  if command -v sha256sum >/dev/null 2>&1; then sha256sum < "$1"; else shasum -a 256 < "$1"; fi | awk '{print $1}'
}
export LSPB_HYPER_BIN="$runtime" LSPB_HYPER_SHA256
LSPB_HYPER_SHA256=$(digest "$runtime")
run() {
  local name=$1
  shift
  "$@" > "$t/out" 2> "$t/err"
  printf 'ok: %s\n' "$name"
}
reject() {
  local name=$1
  shift
  : > "$LOG"
  if "$@" > "$t/out" 2> "$t/err"; then
    printf 'FAIL: %s succeeded unexpectedly\n' "$name" >&2; return 1
  fi
  if [[ -s "$t/out" || ! -s "$t/err" || -s "$LOG" ]]; then
    printf 'FAIL: %s did not fail before invoking the runtime\n' "$name" >&2; return 1
  fi
  printf 'ok: %s\n' "$name"
}
# Even a missing runtime must not activate a UI or search PATH.
run "help does not need an installed binary" env -u LSPB_HYPER_BIN -u LSPB_HYPER_SHA256 "$adapter" --help
grep -q 'Usage:' "$t/out"
reject "no opt-in runtime" env -u LSPB_HYPER_BIN "$adapter" doctor
reject "no expected digest" env -u LSPB_HYPER_SHA256 "$adapter" doctor
reject "non-absolute runtime" env LSPB_HYPER_BIN="./hyper" "$adapter" doctor
reject "missing runtime" env LSPB_HYPER_BIN="$t/missing" "$adapter" doctor
reject "malformed digest" env LSPB_HYPER_SHA256=bad "$adapter" doctor
reject "mismatched digest" env LSPB_HYPER_SHA256="$(printf '%064d' 0)" "$adapter" doctor
reject "unknown subcommand" "$adapter" --agent-login
reject "unaccepted mutating subcommand" "$adapter" format
reject "extra server arguments" "$adapter" serve --stdio
reject "missing AST filename" "$adapter" ast
reject "directory input" "$adapter" ast "$t"
printf '%s\n' 'hello' > "$t/input.json"
reject "unsupported JSON parser capability" "$adapter" ast "$t/input.json"
reject "nonexistent TSX" "$adapter" ast "$t/missing.tsx"
src="$t/- space ; [*].tsx"
printf '%s\n' 'export const value=<span />;' > "$src"
src_hash=$(digest "$src")
: > "$LOG"
(
  cd "$t"
  run "read-only AST with literal relative filename" "$adapter" ast "$(basename "$src")"
)
grep -Fxq '{"type":"Program"}' "$t/out"
printf '%s\n' 1 --version 2 ast "$src" > "$t/expected"
cmp "$t/expected" "$LOG"
: > "$LOG"
run "formatter is preview-only" "$adapter" format-preview "$src"
grep -Fxq 'export const value = 1;' "$t/out"
test "$(digest "$src")" = "$src_hash"
printf '%s\n' 1 --version 2 format-preview "$src" > "$t/expected"
cmp "$t/expected" "$LOG"
: > "$LOG"
run "stdio LSP passes stdin, stdout and exact dispatch" "$adapter" serve <<< 'probe'
grep -Fxq probe "$t/out"
test ! -s "$t/err"
printf '%s\n' 1 --version 1 --lsp > "$t/expected"
cmp "$t/expected" "$LOG"
: > "$LOG"
run "doctor is the exact alpha runtime probe" "$adapter" doctor
grep -Fxq 'pinned worker doctor' "$t/out"
printf '%s\n' 1 --version 1 --doctor > "$t/expected"
cmp "$t/expected" "$LOG"
run "version is the alpha runtime version" "$adapter" --version
grep -Fxq 'HyperIDE App 0.0.1-alpha.2' "$t/out"

# Alpha.2 must refuse newly added operations after a successful version probe.
for cmd in capabilities check-syntax; do
  : > "$LOG"
  legacy_request() {
    if [[ "$cmd" = check-syntax ]]; then "$adapter" "$cmd" "$src"; else "$adapter" "$cmd"; fi
  }
  if legacy_request > "$t/out" 2> "$t/err"; then
    printf 'FAIL: legacy alpha.2 dispatched %s\n' "$cmd" >&2; exit 1
  fi
  printf '%s\n' 1 --version > "$t/expected"
  cmp "$t/expected" "$LOG"
  test ! -s "$t/out"
  grep -q 'alpha.2' "$t/err"
  printf 'ok: alpha.2 refuses %s after the version probe\n' "$cmd"
done

alpha3="$t/Hyper alpha.3"
cat > "$alpha3" <<'SH'
#!/bin/sh
printf '%s\n' "$#" "$@" >> "$LOG"
if [ "$1" = --version ]; then printf '%s\n' 'HyperIDE App 0.0.1-alpha.3'; exit 0; fi
[ "$1" = lspb ] || exit 99
shift
case "$1" in
  capabilities) printf '%s\n' '{"schema":1,"name":"lspb","mutations":false}';;
  doctor) printf '%s\n' 'alpha.3 doctor';;
  ast) printf '%s\n' '{"type":"Program"}';;
  check-syntax)
    case "$2" in *bad.tsx) printf '%s\n' 'syntax error' >&2; exit 1 ;; esac
    ;;
  format-preview) printf '%s\n' 'export const value = 1;';;
  serve) cat;;
  *) exit 99;;
esac
SH
chmod +x "$alpha3"
export LSPB_HYPER_BIN="$alpha3"
LSPB_HYPER_SHA256=$(digest "$alpha3")
for cmd in ast check-syntax format-preview; do
  : > "$LOG"
  run "alpha.3 canonical $cmd with literal filename" "$adapter" "$cmd" "$src"
  printf '%s\n' 1 --version 3 lspb "$cmd" "$src" > "$t/expected"
  cmp "$t/expected" "$LOG"
  test "$(digest "$src")" = "$src_hash"
done
: > "$LOG"
printf 'export const = ;\n' > "$t/bad.tsx"
set +e
"$adapter" check-syntax "$t/bad.tsx" > "$t/out" 2> "$t/err"
rc=$?
set -e
test "$rc" -eq 1
test ! -s "$t/out"
grep -Fxq 'syntax error' "$t/err"
printf '%s\n' 1 --version 3 lspb check-syntax "$t/bad.tsx" > "$t/expected"
cmp "$t/expected" "$LOG"
echo 'ok: alpha.3 forwards syntax checker error status and stderr'
: > "$LOG"
run "alpha.3 canonical capabilities" "$adapter" capabilities
grep -Fq '"mutations":false' "$t/out"
printf '%s\n' 1 --version 2 lspb capabilities > "$t/expected"
cmp "$t/expected" "$LOG"
: > "$LOG"
run "alpha.3 canonical serve" "$adapter" serve <<< probe
grep -Fxq probe "$t/out"
test ! -s "$t/err"
printf '%s\n' 1 --version 2 lspb serve > "$t/expected"
cmp "$t/expected" "$LOG"
: > "$LOG"
run "alpha.3 canonical doctor (Rig probe compatible)" "$adapter" doctor
grep -Fxq 'alpha.3 doctor' "$t/out"
printf '%s\n' 1 --version 2 lspb doctor > "$t/expected"
cmp "$t/expected" "$LOG"
run "alpha.3 version" "$adapter" --version
grep -Fxq 'HyperIDE App 0.0.1-alpha.3' "$t/out"

# Short CLI aliases are explicitly read-only and still validate before dispatch.
reject "format with write intent" "$adapter" format --write "$src"
reject "format without dry-run" "$adapter" format "$src"
reject "format with trailing arguments" "$adapter" format --dry-run "$src" --write
reject "AST query not implemented" "$adapter" ast query "$src"
reject "semantic lint not implemented" "$adapter" lint "$src"
reject "check with invalid subcommand" "$adapter" check types "$src"
reject "check with unsupported JSON" "$adapter" check syntax "$t/input.json"

# Old runtimes still work through the short aliases with the old dispatch contract.
: > "$LOG"
run "alpha.3 short AST uses legacy dispatch" "$adapter" ast dump "$src"
printf '%s\n' 1 --version 3 lspb ast "$src" > "$t/expected"
cmp "$t/expected" "$LOG"
: > "$LOG"
run "alpha.3 short formatter uses preview dispatch" "$adapter" format --dry-run "$src"
printf '%s\n' 1 --version 3 lspb format-preview "$src" > "$t/expected"
cmp "$t/expected" "$LOG"
: > "$LOG"
run "alpha.3 short check uses legacy dispatch" "$adapter" check syntax "$src"
printf '%s\n' 1 --version 3 lspb check-syntax "$src" > "$t/expected"
cmp "$t/expected" "$LOG"

for version in 4 5 6 7 8 9 10; do
  modern="$t/Hyper alpha.$version"
  cat > "$modern" <<'SH'
#!/bin/sh
printf '%s\n' "$#" "$@" >> "$LOG"
if [ "$1" = --version ]; then printf '%s\n' 'HyperIDE App 0.0.1-alpha.VERSION'; exit 0; fi
[ "$1" = lspb ] || exit 99
shift
case "$1 $2" in
  'ast dump') printf '%s\n' '{"type":"Program"}';;
  'check syntax') case "$3" in *bad.tsx) printf '%s\n' 'syntax error' >&2; exit 1 ;; esac;;
  'format --dry-run') printf '%s\n' 'export const value = 1;';;
  'capabilities ') printf '%s\n' '{"schema":1,"name":"lspb","mutations":false}';;
  'doctor ') printf '%s\n' 'modern doctor';;
  'serve ') cat;;
  *) exit 99;;
esac
SH
  sed "s/alpha.VERSION/alpha.$version/" "$modern" > "$modern.tmp"
  mv "$modern.tmp" "$modern"
  chmod +x "$modern"
  export LSPB_HYPER_BIN="$modern"
  LSPB_HYPER_SHA256=$(digest "$modern")
  : > "$LOG"
  run "alpha.$version AST dump" "$adapter" ast dump "$src"
  printf '%s\n' 1 --version 4 lspb ast dump "$src" > "$t/expected"
  cmp "$t/expected" "$LOG"
  : > "$LOG"
  run "alpha.$version AST legacy alias" "$adapter" ast "$src"
  cmp "$t/expected" "$LOG"
  : > "$LOG"
  run "alpha.$version check syntax" "$adapter" check syntax "$src"
  printf '%s\n' 1 --version 4 lspb check syntax "$src" > "$t/expected"
  cmp "$t/expected" "$LOG"
  : > "$LOG"
  run "alpha.$version check legacy alias" "$adapter" check-syntax "$src"
  cmp "$t/expected" "$LOG"
  : > "$LOG"
  run "alpha.$version check short alias" "$adapter" check "$src"
  cmp "$t/expected" "$LOG"
  : > "$LOG"
  run "alpha.$version format dry-run" "$adapter" format --dry-run "$src"
  printf '%s\n' 1 --version 4 lspb format --dry-run "$src" > "$t/expected"
  cmp "$t/expected" "$LOG"
  : > "$LOG"
  run "alpha.$version format legacy alias" "$adapter" format-preview "$src"
  cmp "$t/expected" "$LOG"
  test "$(digest "$src")" = "$src_hash"
  : > "$LOG"
  run "alpha.$version capabilities" "$adapter" capabilities
  grep -Fq '"mutations":false' "$t/out"
  printf '%s\n' 1 --version 2 lspb capabilities > "$t/expected"
  cmp "$t/expected" "$LOG"
  : > "$LOG"
  run "alpha.$version doctor" "$adapter" doctor
  printf '%s\n' 1 --version 2 lspb doctor > "$t/expected"
  cmp "$t/expected" "$LOG"
  : > "$LOG"
  run "alpha.$version serve" "$adapter" serve <<< probe
  grep -Fxq probe "$t/out"
  printf '%s\n' 1 --version 2 lspb serve > "$t/expected"
  cmp "$t/expected" "$LOG"
  : > "$LOG"
  set +e
  "$adapter" check syntax "$t/bad.tsx" > "$t/out" 2> "$t/err"
  rc=$?
  set -e
  test "$rc" -eq 1
  test ! -s "$t/out"
  grep -Fxq 'syntax error' "$t/err"
  printf '%s\n' 1 --version 4 lspb check syntax "$t/bad.tsx" > "$t/expected"
  cmp "$t/expected" "$LOG"
  echo "ok: alpha.$version forwards syntax error status and stderr"
done

# A correctly hashed different runtime is not accepted by the compatibility adapter.
sed 's/0.0.1-alpha.2/0.0.1-alpha.11/' "$runtime" > "$t/new-runtime"
chmod +x "$t/new-runtime"
: > "$LOG"
if env LSPB_HYPER_BIN="$t/new-runtime" LSPB_HYPER_SHA256="$(digest "$t/new-runtime")" "$adapter" ast "$src" > "$t/out" 2> "$t/err"; then
  echo 'FAIL: a version without a verified legacy CLI contract was accepted' >&2; exit 1
fi
printf '%s\n' 1 --version > "$t/expected"
cmp "$t/expected" "$LOG"
test ! -s "$t/out"
test -s "$t/err"
echo 'ok: unknown runtime version was not dispatched'
echo 'PASS: LSPB pilot adapter'
