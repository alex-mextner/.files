#!/usr/bin/env bash
# Live probe of vscmd against a REAL VS Code (the pinned test build), not a fake: installs the companion
# VSIX into a throwaway profile, opens a window under Xvfb and drives it ONLY through bin/vscmd, then proves
# that a reload really happened (the extension host pid changes, a new extension-host log session appears).
#
# Heavy (an Electron window): run it under the heavy lock, one at a time:
#   flock -w 1800 /tmp/hc-heavy.lock bash ubuntu/modules/vscmd/tests/probe_real_vscode.sh
#
# Isolation: own --user-data-dir, --extensions-dir, XDG_RUNTIME_DIR (so the vscmd sockets are private too),
# a scrubbed environment (no DBus, no desktop DISPLAY, no VSCODE_* variables) and a session of its own,
# so no running VS Code can be reached and only this probe's own processes are stopped.
#
# Options (environment):
#   VSCODE_DIR      pinned VS Code tree        (default /tmp/vscode-1.124.2/VSCode-linux-x64; SKIP when absent)
#   FIXTURE_SRC     folder to copy as the opened project (default: a generated minimal project)
#   HYPERIDE_VSIX   also install this HyperIDE VSIX and check its output-channel dump and version
#   PROBE_DIR       throwaway root             (default /tmp/hc-vscmd-probe)
# Exit: 0 all checks passed (or SKIP), 1 a check failed.
set -uo pipefail

here=$(cd "$(dirname "$0")" && pwd -P)
repo=$(cd "$here/../../../.." && pwd -P)
vscmd="$repo/bin/vscmd"
module="$repo/ubuntu/modules/vscmd"
version=$(python3 -B -c 'import json,sys; print(json.load(open(sys.argv[1]))["version"])' "$module/extension/package.json")
vsix="$module/dist/hyperide.window-control-$version.vsix"
vscode_dir=${VSCODE_DIR:-/tmp/vscode-1.124.2/VSCode-linux-x64}
work=${PROBE_DIR:-/tmp/hc-vscmd-probe}
hyperide_vsix=${HYPERIDE_VSIX:-}

[ -x "$vscode_dir/code" ] && [ -x "$vscode_dir/bin/code" ] || { echo "SKIP: no pinned VS Code at $vscode_dir"; exit 0; }
[ -f "$vsix" ] || { echo "FAIL: $vsix is missing (build-vsix.sh)"; exit 1; }
command -v xvfb-run >/dev/null || { echo "SKIP: xvfb-run is not installed"; exit 0; }
[ ! -e "$work" ] || { echo "FAIL: $work exists (a previous probe left it, or another probe is running); remove it first"; exit 1; }

pgid=""
failures=0
numeric() { case "$1" in ''|*[!0-9]*) return 1 ;; *) return 0 ;; esac; }
group_alive() { numeric "$pgid" && pgrep -g "$pgid" >/dev/null 2>&1; }
leftovers() { pgrep -f -- "--user-data-dir $work/ud" 2>/dev/null; }
cleanup() {
  local pid
  if numeric "$pgid" && group_alive; then
    kill -TERM -- "-$pgid" 2>/dev/null
    for _ in $(seq 1 20); do group_alive || break; sleep 0.5; done
    group_alive && kill -KILL -- "-$pgid" 2>/dev/null
  fi
  # helpers that left the group still carry this probe's unique --user-data-dir: stop each one by its own pid
  for pid in $(leftovers); do numeric "$pid" && kill -KILL "$pid" 2>/dev/null; done
  sleep 0.5
  if [ -n "$(leftovers)" ] || group_alive; then echo "WARN: processes of this probe survived"; else echo "reaped: no process of this probe is left"; fi
  rm -rf "$work"
}
trap cleanup EXIT

pass() { echo "PASS  $1"; }
fail() { echo "FAIL  $1"; failures=$((failures + 1)); }
check() { # check <description> <command...>
  local what=$1; shift
  if "$@" >/dev/null 2>&1; then pass "$what"; else fail "$what"; fi
}
jget() { python3 -B -c 'import json,sys
try: d = json.load(sys.stdin)
except Exception: sys.exit(0)
v = d.get(sys.argv[1]); print("" if v is None else v)' "$1"; }

mkdir -p "$work/ud" "$work/ext" "$work/rt" "$work/fixture"
chmod 700 "$work/rt"
if [ -n "${FIXTURE_SRC:-}" ]; then cp -r "$FIXTURE_SRC/." "$work/fixture/"; else
  printf '{ "name": "vscmd-probe-fixture", "private": true, "version": "0.0.0" }\n' > "$work/fixture/package.json"
  printf 'export const answer = 42;\n' > "$work/fixture/index.ts"
fi
fixture=$(cd "$work/fixture" && pwd -P)

# a scrubbed environment: nothing of the desktop session leaks in
clean_env=(env -i "HOME=$HOME" "PATH=$PATH" LANG=en_US.UTF-8 "XDG_RUNTIME_DIR=$work/rt" ELECTRON_NO_SANDBOX=1)
vs() { "${clean_env[@]}" "$vscmd" "$@"; }

echo "== VS Code $("${clean_env[@]}" "$vscode_dir/bin/code" --version 2>/dev/null | head -n 1), companion $version, fixture $fixture"
cli=("${clean_env[@]}" "$vscode_dir/bin/code" --user-data-dir "$work/ud" --extensions-dir "$work/ext")
"${cli[@]}" --install-extension "$vsix" --force 2>&1 | tail -n 2
[ -z "$hyperide_vsix" ] || "${cli[@]}" --install-extension "$hyperide_vsix" --force 2>&1 | tail -n 2
listed=$("${cli[@]}" --list-extensions --show-versions 2>/dev/null)
if grep -q "^hyperide.window-control@$version\$" <<<"$listed"; then pass "the companion is installed in the throwaway profile"; else fail "the companion is not installed in the throwaway profile"; fi

# the inner shell writes its own pid: it is the session leader, so its pid is the process group to stop
# shellcheck disable=SC2016  # $$ must expand in the inner shell, not here
setsid bash -c 'echo $$ > "$1"; shift; exec "$@"' _ "$work/pgid" "${clean_env[@]}" xvfb-run -a "$vscode_dir/code" \
  --no-sandbox --disable-gpu --password-store=basic --user-data-dir "$work/ud" --extensions-dir "$work/ext" \
  --disable-workspace-trust --skip-welcome --skip-release-notes --disable-telemetry --disable-updates \
  --new-window "$fixture" >"$work/vscode.out" 2>&1 &
for _ in $(seq 1 50); do [ -s "$work/pgid" ] && break; sleep 0.1; done
pgid=$(cat "$work/pgid" 2>/dev/null)
numeric "$pgid" || { fail "could not learn the process group of the launched VS Code"; exit 1; }
echo "== launched, process group $pgid"

window_up() { vs list | python3 -B -c 'import json,sys; sys.exit(0 if any(w.get("workspaceFolders") == [sys.argv[1]] for w in json.load(sys.stdin)) else 1)' "$fixture"; }
up=1
for _ in $(seq 1 90); do window_up && { up=0; break; }; sleep 1; done
if [ "$up" -ne 0 ]; then fail "the companion socket appeared within 90 s"; echo "--- vscode.out tail"; tail -n 20 "$work/vscode.out"; exit 1; fi
pass "the companion socket appeared and \`vscmd list\` shows the window"

list_json=$(vs list); echo "list: $list_json"
info1=$(vs info -p "$fixture"); echo "info: $info1"
pid1=$(jget pid <<<"$info1"); win1=$(jget windowId <<<"$info1"); logs=$(jget logsDir <<<"$info1")
check "info reports this window's workspace, an extension host pid and VS Code 1.x" python3 -B -c 'import json,sys; d=json.loads(sys.argv[1]); assert d["workspaceFolders"]==[sys.argv[2]] and d["pid"]>1 and d["vscodeVersion"].startswith("1.")' "$info1" "$fixture"
ping_out=$(vs ping -p "$fixture")
if [ "$ping_out" = '{"pong":true}' ]; then pass "ping answers {\"pong\":true}"; else fail "ping answered: $ping_out"; fi
diag=$(vs diagnostics -p "$fixture"); echo "diagnostics: $(echo "$diag" | cut -c1-300)"
check "diagnostics answers JSON with diagnostics[] and hyperideLogs{}" python3 -B -c 'import json,sys; d=json.loads(sys.argv[1]); assert isinstance(d["diagnostics"], list) and isinstance(d["hyperideLogs"], dict)' "$diag"
check "the exthost logs dir from info exists and holds exthost.log" test -f "$logs/exthost.log"
channels_before=$(find "$logs" -maxdepth 1 -type d -name 'output_logging_*' | wc -l)
echo "logsDir: $logs ($channels_before output_logging_* dirs before any extension opened an output channel)"

vs git.commit -p "$fixture" >/dev/null 2>"$work/refused.err"; rc=$?
if [ "$rc" -eq 3 ]; then pass "a command off the allow-list is refused with exit 3"; else fail "refusal exit code was $rc, wanted 3"; fi
echo "refusal says: $(cat "$work/refused.err")"

if [ -n "$hyperide_vsix" ]; then
  hv=""; for _ in $(seq 1 60); do hv=$(vs info -p "$fixture" | jget hyperideVersion); [ -n "$hv" ] && break; sleep 1; done
  if [ -n "$hv" ]; then pass "info reports the HyperIDE version $hv"; else fail "info never reported a HyperIDE version"; fi
  keys=""; for _ in $(seq 1 60); do keys=$(vs diagnostics -p "$fixture" | python3 -B -c 'import json,sys; print(",".join(sorted(json.load(sys.stdin)["hyperideLogs"])))'); [ -n "$keys" ] && break; sleep 1; done
  session_before=$(vs diagnostics -p "$fixture" | jget hyperideLogsSession)
  echo "hyperideLogs channels: ${keys:-none} (session $session_before)"
  if [ -n "$keys" ]; then pass "diagnostics dumps the HyperIDE output channels from disk ($keys)"; else fail "diagnostics returned no HyperIDE channel"; fi
  layout=$(find "$logs" -path "$logs/output_logging_*/*-HyperIDE *.log" -printf '%f,')
  echo "on-disk channel files: ${layout:-none}"
  if [ -n "$layout" ]; then pass "HyperIDE output channels are mirrored as output_logging_<ts>/<n>-<channel>.log, the layout the dump reads"; else fail "no <n>-HyperIDE <channel>.log file under $logs/output_logging_*"; fi
  vs hypercanvas.showDevServerOutput -p "$fixture" >/dev/null 2>&1; rc=$?
  if [ "$rc" -eq 0 ]; then pass "a hypercanvas.* command is dispatched through the allow-list (exit 0)"; else fail "hypercanvas.showDevServerOutput exited $rc"; fi
fi

new_pid=""; new_win=""
reload_and_wait() { # reload_and_wait <commandId> <previous pid>: sets new_pid and new_win
  local cmd=$1 old=$2 started=$SECONDS out cur
  out=$(vs "$cmd" -p "$fixture"); rc=$?
  echo "$cmd -> rc=$rc $out"
  [ "$rc" -eq 0 ] || return 1
  new_pid=""
  for _ in $(seq 1 90); do
    cur=$(vs info -p "$fixture" 2>/dev/null | jget pid)
    if [ -n "$cur" ] && [ "$cur" != "$old" ]; then new_pid=$cur; new_win=$(vs info -p "$fixture" | jget windowId); break; fi
    sleep 1
  done
  echo "   waited $((SECONDS - started)) s for the new extension host: pid $old -> ${new_pid:-none}"
  [ -n "$new_pid" ]
}

if reload_and_wait workbench.action.restartExtensionHost "$pid1"; then pass "restartExtensionHost: the extension host pid changed ($pid1 -> $new_pid)"; else fail "restartExtensionHost did not produce a new extension host"; fi
pid2=${new_pid:-$pid1}

if reload_and_wait workbench.action.reloadWindow "$pid2"; then
  pass "reloadWindow: the extension host pid changed ($pid2 -> $new_pid), window id $win1 -> $new_win"
else fail "reloadWindow did not produce a new extension host"; fi
pid3=$new_pid
echo "exthost.log lifecycle lines:"; grep -n "Extension host with pid" "$logs/exthost.log" | sed 's/^/   /'
for host in "$pid2" "$pid3"; do
  if grep -q "Extension host with pid $host started" "$logs/exthost.log"; then pass "exthost.log records the new extension host $host starting (a new session log entry)"; else fail "exthost.log has no 'Extension host with pid $host started'"; fi
done
if [ "$new_win" = "$win1" ]; then pass "the window id $win1 survived the reloads (the pid is what changes)"; else fail "window id changed: $win1 -> $new_win"; fi

if [ -n "$hyperide_vsix" ]; then
  session_after=""
  for _ in $(seq 1 45); do
    session_after=$(vs diagnostics -p "$fixture" | jget hyperideLogsSession)
    [ -n "$session_after" ] && [ "$session_after" != "$session_before" ] && break
    sleep 1
  done
  if [ -n "$session_after" ] && [ "$session_after" != "$session_before" ]; then
    pass "after the reloads diagnostics reads the NEW host's HyperIDE channels ($session_before -> $session_after), not the previous host's"
  else fail "diagnostics still reads the previous host's session ($session_before) after the reloads: ${session_after:-none}"; fi
fi

vs workbench.actions.view.problems -p "$fixture" >/dev/null 2>&1; rc=$?
if [ "$rc" -eq 0 ]; then pass "the reloaded window still answers and runs an allowed read-only command"; else fail "problems view command exited $rc after the reload"; fi

echo "== $failures failure(s)"
[ "$failures" -eq 0 ] && echo "RESULT: PASS" || echo "RESULT: FAIL"
[ "$failures" -eq 0 ]
