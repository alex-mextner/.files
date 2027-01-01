#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export FILES_TEST_ROOT=$root FILES_TEST_TMP=$tmp
zsh -f <<'ZSH'
set -e
HISTFILE=$FILES_TEST_TMP/history
source "$FILES_TEST_ROOT/keybindings.zsh"
source "$FILES_TEST_ROOT/history.zsh"
# Inject the same public widget names provided by zsh-history-substring-search.
function _files_test_history() { : }
zle -N history-substring-search-up _files_test_history
zle -N history-substring-search-down _files_test_history
_files_bind_history_arrows
for map in emacs viins vicmd; do
  for seq in $'\e[A' $'\eOA'; do
    [[ $(bindkey -M "$map" "$seq") == *' history-substring-search-up' ]]
  done
  for seq in $'\e[B' $'\eOB'; do
    [[ $(bindkey -M "$map" "$seq") == *' history-substring-search-down' ]]
  done
done
[[ -o SHARE_HISTORY && -o HIST_FCNTL_LOCK && ! -o INC_APPEND_HISTORY && ! -o INC_APPEND_HISTORY_TIME ]]
(( HISTSIZE > SAVEHIST && SAVEHIST >= 100000 ))
unset HISTFILE
print -r -- 'ok: all 12 arrow bindings, history lock and capacity'
ZSH
