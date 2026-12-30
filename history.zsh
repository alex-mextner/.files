# history.zsh: zsh command history. Sourced by .zshrc (interactive only).

## Command history configuration
if [ -z "$HISTFILE" ]; then
    HISTFILE=$HOME/.zsh_history
fi

# Keep headroom for pruning rather than dropping entries on every command.
# Users can opt into a larger bounded zsh history; the future terminal store is separate.
SAVEHIST=${FILES_ZSH_SAVEHIST:-100000}
HISTSIZE=$(( SAVEHIST + SAVEHIST / 5 ))

# Show history
case $HIST_STAMPS in
  "mm/dd/yyyy") alias history='fc -fl 1' ;;
  "dd.mm.yyyy") alias history='fc -El 1' ;;
  "yyyy-mm-dd") alias history='fc -il 1' ;;
  *) alias history='fc -l 1' ;;
esac

setopt append_history
setopt extended_history
setopt hist_expire_dups_first
#setopt hist_ignore_dups # ignore duplication command history list
setopt hist_ignore_space
setopt hist_verify
# SHARE_HISTORY both appends and imports other shells' entries; do not combine
# it with INC_APPEND_HISTORY/INC_APPEND_HISTORY_TIME (see zshoptions(1)).
unsetopt inc_append_history inc_append_history_time
setopt hist_fcntl_lock hist_save_by_copy
setopt share_history # share command history data
