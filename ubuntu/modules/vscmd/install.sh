#!/usr/bin/env bash
# vscmd profile module (user level, never root): the portable `vscmd` CLI of this repository and the
# hyperide.window-control companion VS Code extension it talks to, so agents can reload the owner's
# window and read its diagnostics on Linux (owner order tg#34507, 2026-12-16).
#
#   install.sh           make every fact below true (no network: the extension comes from the committed VSIX)
#   install.sh --plan    read-only: what install is going to do
#   install.sh --check   read-only: exit 0 = all facts hold, 3 = drift (one line each), 1 = the check broke
#
# Exit codes (the ubuntu-tweak system-module protocol): 0 ok, 3 drift (--check), 10 needs a manual
# step (the last output line says which), anything else is a failure.
#
# Facts, in order:
#   1. <repo>/bin/vscmd and the legacy macOS driver <module>/libexec/vscmd-mac-fallback (kept off PATH) are executable
#   2. ~/.local/bin/vscmd links to <repo>/bin/vscmd (~/.files/bin is on PATH too, but not in every
#      environment: a systemd user unit's PATH has ~/.local/bin only). An existing file that is not that
#      link is never replaced.
#   3. node is on PATH: bin/vscmd is a node script (a machine with no VS Code needs neither node nor the rest)
#   4. the companion extension hyperide.window-control <version of extension/package.json> is installed for
#      the user's VS Code, from dist/hyperide.window-control-<version>.vsix (built by build-vsix.sh and
#      committed, so installing needs neither npm nor the network), and it is THAT VSIX: its sha256 is
#      recorded in ~/.local/state/vscmd/installed-vsix.sha256 at install time, so a rebuild that forgot the
#      version bump is still installed. A machine with no VS Code CLI at all skips this fact (the module is
#      inert there); a CLI that exists but does not run is a manual step.
#
# In an already-open window the extension activates after ONE manual reload (Developer: Reload
# Window); from then on agents reload it themselves with `vscmd`.
#
# Options ([modules.vscmd] of profile.toml / machine.toml, JSON in UBUNTU_TWEAK_MODULE_CONFIG):
#   code_bin   absolute path of the VS Code CLI to use, and the ONLY one tried: when it is not an executable
#              that answers --version the module says so (manual step / drift) instead of using another CLI.
#              Without it, the first that answers --version: /snap/code/<revision>/usr/share/code/bin/code
#              newest first (the /snap/bin/code wrapper is broken on some machines), `code` on PATH,
#              ~/.vscode/bin/code.
# Test seam: VSCMD_SNAP_ROOT (default /snap/code) moves the snap lookup.
set -euo pipefail

usage() { sed -n '2,/^set -euo pipefail/{/^set -euo pipefail/!p}' "$0" | sed 's/^# \{0,1\}//'; }   # the header, up to the first code line

mode=install
case "${1:-}" in
  --check) mode=check ;;
  --plan) mode=plan ;;
  "") ;;
  -h|--help) usage; exit 0 ;;
  *) echo "usage: $0 [--plan|--check]" >&2; exit 2 ;;
esac

# the user's own tool directory first (python3 and node may live there): an engine run or a systemd timer starts with a thin PATH
export PATH="$HOME/.local/bin:$PATH"

if ! command -v python3 >/dev/null; then
  [ "$mode" = check ] && { echo "python3 is not installed: the check cannot decide" >&2; exit 1; }
  echo "needs manual: python3 is not installed" >&2; exit 10
fi

opt() { python3 -B -c 'import json, os, sys
print(json.loads(os.environ.get("UBUNTU_TWEAK_MODULE_CONFIG") or "{}").get(sys.argv[1], sys.argv[2]))' "$1" "$2"; }
bad=$(python3 -B -c 'import json, os
table = json.loads(os.environ.get("UBUNTU_TWEAK_MODULE_CONFIG") or "{}")
problems = [f"unknown option {key}" for key in sorted(set(table) - {"code_bin"})]
if "code_bin" in table and (not isinstance(table["code_bin"], str) or not table["code_bin"].startswith("/")):
    problems.append("code_bin must be an absolute path")
print("; ".join(problems))')
[ -z "$bad" ] || { echo "[modules.vscmd] $bad" >&2; exit 1; }
code_bin_opt=$(opt code_bin "")

module_dir=$(cd "$(dirname "$(readlink -f "$0")")" && pwd -P)
repo_dir=$(cd "$module_dir/../../.." && pwd -P)
shim="$repo_dir/bin/vscmd"
mac_shim="$module_dir/libexec/vscmd-mac-fallback"
bin_dir="$HOME/.local/bin"
snap_root=${VSCMD_SNAP_ROOT:-/snap/code}
stamp_file="${XDG_STATE_HOME:-$HOME/.local/state}/vscmd/installed-vsix.sha256"
version=$(python3 -B -c 'import json,sys; print(json.load(open(sys.argv[1]))["version"])' "$module_dir/extension/package.json")
ext_id=hyperide.window-control
vsix="$module_dir/dist/$ext_id-$version.vsix"

shims_ok() { [ -x "$shim" ] && [ -x "$mac_shim" ]; }
link_ok() { [ -L "$bin_dir/vscmd" ] && [ "$(readlink -f "$bin_dir/vscmd")" = "$(readlink -f "$shim")" ]; }
# a link into a checkout that is gone (a removed worktree) is named like the shim and leads nowhere: ours to repair
link_dangling() { [ -L "$bin_dir/vscmd" ] && [ ! -e "$bin_dir/vscmd" ] && case "$(readlink "$bin_dir/vscmd")" in */bin/vscmd) return 0 ;; esac; return 1; }
link_foreign() { link_dangling && return 1; [ -e "$bin_dir/vscmd" ] || [ -L "$bin_dir/vscmd" ]; }
node_ok() { command -v node >/dev/null 2>&1; }
stamp_ok() { [ "$(cat "$stamp_file" 2>/dev/null)" = "$(sha256sum "$vsix" | cut -d' ' -f1)" ]; }

# Every VS Code CLI this machine might have, best first (only existing executables are printed). A configured
# code_bin is the only candidate.
candidates() {
  local cand
  if [ -n "$code_bin_opt" ]; then printf '%s\n' "$code_bin_opt"; return 0; fi
  { { for cand in "$snap_root"/[0-9]*/usr/share/code/bin/code; do [ -e "$cand" ] && printf '%s\n' "$cand"; done | sort -V -r; } || true
    command -v code 2>/dev/null || true
    printf '%s\n' "$HOME/.vscode/bin/code"
  } | while IFS= read -r cand; do [ -n "$cand" ] && [ -x "$cand" ] && printf '%s\n' "$cand"; done
  return 0
}
code_bin=""
code_problem=""
# 0: code_bin is the CLI to use; 1: this machine has none; 2: one exists (or was configured) but does not run,
# code_problem says why
resolve_code() {
  local cand tried=""
  while IFS= read -r cand; do
    if [ ! -x "$cand" ]; then code_problem="the configured code_bin $cand is not an executable file"; continue; fi
    if timeout 60 "$cand" --version >/dev/null 2>&1; then code_bin=$cand; return 0; fi
    tried="$tried $cand"
    code_problem="a VS Code CLI exists but does not answer --version:$tried"
  done < <(candidates)
  [ -z "$code_problem" ] && return 1
  return 2
}

installed_version() { # '' when not installed; fails when the CLI cannot list
  timeout 120 "$code_bin" --list-extensions --show-versions 2>/dev/null | awk -F'@' -v id="$ext_id" '$1 == id {print $2}'
}

manual() { echo "needs manual: $1" >&2; exit 10; }

# -- --check: read-only ------------------------------------------------------------------------
if [ "$mode" = check ]; then
  problems=()
  shims_ok || problems+=("$shim or $mac_shim is not executable")
  if ! link_ok; then
    if link_foreign; then problems+=("$bin_dir/vscmd exists and is not a link to $shim (install will ask you to move it)")
    else problems+=("$bin_dir/vscmd is missing"); fi
  fi
  [ -f "$vsix" ] || problems+=("$vsix is missing (run $module_dir/build-vsix.sh and commit the VSIX)")
  summary="vscmd is on PATH from $shim"
  rc=0; resolve_code || rc=$?
  if [ "$rc" -ne 1 ] && ! node_ok; then problems+=("node is not on PATH: $shim is a node script and cannot run without it"); fi
  case "$rc" in
    0)
      have=$(installed_version) || { echo "$code_bin --list-extensions failed: the check cannot decide" >&2; exit 1; }
      if [ "$have" != "$version" ]; then
        if [ -n "$have" ]; then problems+=("$ext_id is installed as $have, wanted $version for $code_bin")
        else problems+=("$ext_id is not installed for $code_bin"); fi
      elif [ -f "$vsix" ] && ! stamp_ok; then
        problems+=("the installed $ext_id $version is not the committed VSIX (rebuilt without a version bump, or installed by hand): install reinstalls it")
      fi
      summary="$summary and $ext_id $version is installed for $code_bin" ;;
    1) summary="$summary; no VS Code CLI on this machine, so the companion extension is skipped" ;;
    *) problems+=("$code_problem") ;;
  esac
  if [ ${#problems[@]} -gt 0 ]; then
    printf 'drift: %s\n' "${problems[@]}"
    exit 3
  fi
  echo "$summary"
  exit 0
fi

# -- --plan: read-only -------------------------------------------------------------------------
if [ "$mode" = plan ]; then
  shims_ok && echo "shims: already executable" || echo "chmod +x $shim $mac_shim"
  if link_ok; then echo "link: $bin_dir/vscmd already points at $shim"
  elif link_foreign; then echo "link: $bin_dir/vscmd exists and is not a link to $shim: needs manual"
  else echo "ln -s $shim $bin_dir/vscmd"; fi
  rc=0; resolve_code || rc=$?
  if [ "$rc" -ne 1 ]; then node_ok && echo "node: on PATH" || echo "node: not on PATH: needs manual (the shim is a node script)"; fi
  case "$rc" in
    0)
      have=$(installed_version) || have=unknown
      if [ "$have" = "$version" ] && [ -f "$vsix" ] && stamp_ok; then echo "extension: $ext_id $version already installed for $code_bin"
      else echo "$code_bin --install-extension $vsix --force   # ${have:-not installed} -> $version; open windows need one manual reload"; fi ;;
    1) echo "extension: no VS Code CLI on this machine: skipped" ;;
    *) echo "extension: $code_problem: needs manual" ;;
  esac
  exit 0
fi

# -- install -----------------------------------------------------------------------------------
shims_ok || chmod +x "$shim" "$mac_shim"

if ! link_ok; then
  if link_foreign; then manual "$bin_dir/vscmd exists and is not a link to $shim; move it away, then run apply again"; fi
  mkdir -p "$bin_dir"
  ln -sfT "$shim" "$bin_dir/vscmd" || manual "cannot link $bin_dir/vscmd to $shim"
  echo "linked $bin_dir/vscmd -> $shim"
fi

# the facts below are all attempted; a manual step found on the way is reported once, at the end
pending_manual=""
rc=0; resolve_code || rc=$?
if [ "$rc" -ne 1 ] && ! node_ok; then
  pending_manual="node is not on PATH: $shim is a node script and cannot run without it; install node, then run apply again"
fi
case "$rc" in
  1) echo "no VS Code CLI on this machine: the companion extension is skipped" ;;
  2) manual "$code_problem: fix VS Code or [modules.vscmd] code_bin, then run apply again" ;;
  0)
    [ -f "$vsix" ] || manual "$vsix is missing: run $module_dir/build-vsix.sh, commit the VSIX, then run apply again"
    have=$(installed_version) || have=""
    if [ "$have" = "$version" ] && stamp_ok; then
      echo "$ext_id $version already installed for $code_bin"
    else
      timeout 300 "$code_bin" --install-extension "$vsix" --force
      [ "$(installed_version || true)" = "$version" ] || { echo "install finished but $ext_id is not at $version afterwards" >&2; exit 1; }
      mkdir -p "$(dirname "$stamp_file")"
      sha256sum "$vsix" | cut -d' ' -f1 > "$stamp_file.tmp"
      mv -f "$stamp_file.tmp" "$stamp_file"
      echo "installed $ext_id $version for $code_bin; open windows activate it after ONE manual reload (Developer: Reload Window)"
    fi ;;
esac
[ -z "$pending_manual" ] || manual "$pending_manual"
