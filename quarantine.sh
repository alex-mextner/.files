# quarantine.sh: interactive bash and zsh ask before a package manager starts somebody else's project, and find the
# tools of the user's own project by name. Sourced last, by harness-wrappers.sh.
# Does NOT belong here: the decision whose project a folder is (agent-tools, agent-hooks/quarantine-gate/owner-shell.sh).
#
# `./node_modules/.bin` used to be an entry of PATH, so a project could bring its own `git` and have any program that
# runs in its folder start it, the prompt included. Now only absolute entries stay, and node_modules/.bin of the
# current folder is added when the folder is the user's own. Without agent-tools nothing is added.
[ -n "${BASH_VERSION-}${ZSH_VERSION-}" ] || return 0
case $- in *i*) ;; *) return 0 ;; esac

# The agent-tools checkout rig uses on this machine (`agent_tools_source` in its global config)
_files_agent_tools=
if [ -r "$HOME/.config/rig/config.yaml" ]; then
  while IFS= read -r _files_line; do
    case $_files_line in
      "agent_tools_source: "*) _files_agent_tools=${_files_line#*: }; break ;;
    esac
  done < "$HOME/.config/rig/config.yaml"
  unset _files_line
fi
case $_files_agent_tools in "~/"*) _files_agent_tools=$HOME/${_files_agent_tools#??} ;; esac
if [ -n "$_files_agent_tools" ] && [ -r "$_files_agent_tools/agent-hooks/quarantine-gate/owner-shell.sh" ]; then
  . "$_files_agent_tools/agent-hooks/quarantine-gate/owner-shell.sh"
else
  _files_agent_tools=
fi

_files_own_project() {
  [ -n "$_files_agent_tools" ] || return 1
  rig_quarantine_own . || rig_quarantine_ask "$_files_agent_tools" quiet npm run x
}

_files_project_bin() {
  local code=$? rest="$PATH:" entry new=
  while [ -n "$rest" ]; do
    entry=${rest%%:*} rest=${rest#*:}
    case $entry in "${_FILES_PROJECT_BIN:--}") ;; /*) new=$new:$entry ;; esac
  done
  new=${new#:}
  _FILES_PROJECT_BIN=
  if [ -d node_modules/.bin ] && _files_own_project; then
    _FILES_PROJECT_BIN=${PWD%/}/node_modules/.bin
    new=$_FILES_PROJECT_BIN:$new
  fi
  export _FILES_PROJECT_BIN
  [ "$new" = "$PATH" ] || PATH=$new
  return $code
}

# zsh: at every change of folder and, for a folder installed just now, before the prompt. bash has only the prompt.
if [ -n "${ZSH_VERSION-}" ]; then
  autoload -Uz add-zsh-hook
  add-zsh-hook chpwd _files_project_bin
  add-zsh-hook precmd _files_project_bin
else
  case ";${PROMPT_COMMAND-};" in
    *_files_project_bin*) ;;
    *) PROMPT_COMMAND="_files_project_bin${PROMPT_COMMAND:+;$PROMPT_COMMAND}" ;;
  esac
fi
_files_project_bin
