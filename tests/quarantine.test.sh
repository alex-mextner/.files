#!/usr/bin/env bash
# Checks of quarantine.sh against a scratch HOME with a stand-in for agent-tools: bash tests/quarantine.test.sh
# PATH must name the tools of the user's own project and never those of somebody else's, in zsh and bash.
set -u
repo=$(cd "$(dirname "$0")/.." && pwd -P)
scratch=$(mktemp -d); trap 'rm -rf "$scratch"' EXIT
mkdir -p "$scratch/.config/rig" "$scratch/at/agent-hooks/quarantine-gate"
ln -s "$repo" "$scratch/.files"
echo 'agent_tools_source: ~/at' > "$scratch/.config/rig/config.yaml"
cat > "$scratch/at/agent-hooks/quarantine-gate/owner-shell.sh" <<'STUB'
rig_quarantine_own() { case $PWD in */own) return 0 ;; esac; return 1; }
rig_quarantine_ask() { [ "$1" = "$HOME/at" ] && [ "$2" = quiet ] && case $PWD in */asked) return 0 ;; esac; return 126; }
STUB
for p in own asked foreign; do
  mkdir -p "$scratch/$p/node_modules/.bin"
  printf '#!/bin/sh\necho tool-of-%s\n' "$p" > "$scratch/$p/node_modules/.bin/mytool"
  chmod +x "$scratch/$p/node_modules/.bin/mytool"
done
want="tool-of-own tool-of-asked none none /usr/bin:/bin"
fail=0
for sh in zsh bash; do
  command -v $sh >/dev/null || { echo "skip: no $sh"; continue; }
  rc=-f; prompt=:; [ $sh = zsh ] || { rc=--norc; prompt=_files_project_bin; }
  got=$(env -i HOME="$scratch" TERM=dumb PATH=./node_modules/.bin/:./node_modules/.bin:/usr/bin:/bin "$(command -v $sh)" $rc -i -c "
    . ~/.files/harness-wrappers.sh
    for d in own asked foreign ''; do cd ~/\$d; $prompt; mytool 2>/dev/null || echo none; done; echo \$PATH" 2>/dev/null | xargs)
  if [ "$got" = "$want" ]; then echo "ok:   $sh"; else echo "FAIL: $sh: $got"; fail=1; fi
done
env -i HOME="$scratch" PATH=/usr/bin:/bin sh -c '. ~/.files/harness-wrappers.sh' && echo "ok:   sh" || { echo "FAIL: sh"; fail=1; }
exit $fail
