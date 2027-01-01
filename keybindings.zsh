# keybindings.zsh: zle key bindings. Sourced by .zshrc (interactive only).

# Use emacs key bindings: ^A, ^E
bindkey -e

# fix Alt-left/right (also have to use iterm2 key preset named 'Natural...')
bindkey '^[f' forward-word
bindkey '^[b' backward-word

# [Ctrl-r] - Search backward incrementally for a specified string. The string may begin with ^ to anchor the search to the beginning of the line.
bindkey '^r' history-incremental-search-backward

# Bind both normal and application cursor sequences after plugins have loaded.
# Terminal emulators can switch DECCKM when an application enters/exits full screen.
# Explicit ZLE maps avoid losing history search when the user switches keyboard modes.
_files_bind_history_arrows() {
  local map seq up=history-beginning-search-backward down=history-beginning-search-forward
  if (( ${+widgets[history-substring-search-up]} && ${+widgets[history-substring-search-down]} )); then
    up=history-substring-search-up
    down=history-substring-search-down
  fi
  for map in emacs viins vicmd; do
    for seq in $'\e[A' $'\eOA'; do
      bindkey -M "$map" "$seq" "$up"
    done
    for seq in $'\e[B' $'\eOB'; do
      bindkey -M "$map" "$seq" "$down"
    done
  done
  if zmodload -i zsh/terminfo 2>/dev/null; then
    for map in emacs viins vicmd; do
      [[ -n ${terminfo[kcuu1]-} ]] && bindkey -M "$map" "$terminfo[kcuu1]" "$up"
      [[ -n ${terminfo[kcud1]-} ]] && bindkey -M "$map" "$terminfo[kcud1]" "$down"
    done
  fi
  return 0
}
