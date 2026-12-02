#!/bin/sh
# solidcraft profile module (user level, never root): the SolidCraft 3D CAD AppImage from its GitHub release
# (tangency-labs/solidcraft), pinned to the version and the SHA-256 in pin.conf, plus what the AppImage writes by
# itself on its first GUI start, written here deterministically so that reconciliation reproduces it without one.
#
#   install.sh           make every fact below true (idempotent)
#   install.sh --plan    read-only: the steps
#   install.sh --check   read-only: exit 0 = all facts hold, 3 = drift (one line each), 1 = the check broke
#
# Exit codes (the ubuntu-tweak system-module protocol): 0 ok, 3 drift (--check), 10 needs a manual step,
# 75 temporary network failure (the engine retries), anything else is a failure.
#
# Facts:
#   1. ~/Applications/SolidCraft.AppImage is executable and its SHA-256 is the pinned one (downloaded from the
#      release, verified before it replaces anything, written atomically)
#   2. ~/.local/share/applications/io.tangencylabs.solidcraft.desktop is the AppImage's own launcher with Exec= the
#      AppImage path and TryExec dropped (what AppRun writes at the first start)
#   3. every icon of the AppImage's usr/share/icons/hicolor is in ~/.local/share/icons/hicolor (cmp-based; the icon
#      cache is rebuilt only when one changed, and its absence is tolerated)
#   4. ~/.local/bin/solidcraft-cli is the wrapper that starts the AppImage in command-line mode (AppRun's text)
#   5. no Chrome web-app launcher named SolidCraft is left in ~/.local/share/applications: the PWA variant was
#      removed on purpose and must not come back (it is removed here, only a chrome-*.desktop with Name=SolidCraft
#      and a --app-id= in Exec=)
#
# Nothing here starts the GUI: the launcher, icons and wrapper are read from the AppImage with its own
# --appimage-extract (no FUSE, no window) into a temporary directory. The AppImage re-writes the same files at its
# own start; an identical result means that start changes nothing.
set -eu

HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=pin.conf disable=SC2154
. "$HERE/pin.conf"

arch=$(uname -m)
case "$arch" in
x86_64) SHA256=$SHA256_x86_64 ;;
aarch64 | arm64) arch=aarch64; SHA256=$SHA256_aarch64 ;;
*) echo "install.sh: no SolidCraft AppImage for $arch" >&2; exit 1 ;;
esac
ASSET=solidcraft-$VERSION-linux-$arch.AppImage
URL=https://github.com/tangency-labs/solidcraft/releases/download/v$VERSION/$ASSET

APP=$HOME/Applications/SolidCraft.AppImage
DATA=${XDG_DATA_HOME:-$HOME/.local/share}
APPS=$DATA/applications
DESK_ID=io.tangencylabs.solidcraft
DESKTOP=$APPS/$DESK_ID.desktop
ICONS=$DATA/icons/hicolor
BIN=${XDG_BIN_HOME:-$HOME/.local/bin}
CLI=$BIN/solidcraft-cli
CLI_MARKER="# solidcraft-cli wrapper written by the SolidCraft AppImage"

# AppRun writes the path it gets from `readlink -f $APPIMAGE` into Exec= and the wrapper, so ~/Applications may be a
# symlink and the files still come out identical to what a GUI start writes. It parses Exec= on the desktop and skips a
# path with a quote, backquote, dollar, backslash, percent or a line break; so does this module.
APP_REAL=$(readlink -f "$APP" 2>/dev/null || printf '%s' "$APP")
case "$APP_REAL" in
*[\"\`\$\\%]* | *'
'*) echo "install.sh: $APP_REAL contains a character that Exec= cannot carry" >&2; exit 1 ;;
esac

tmp=""
cleanup() { [ -z "$tmp" ] || rm -rf "$tmp"; }
# a signal ends the run with a failure status (the EXIT trap still cleans up): returning from the handler would let the
# installation carry on after a cancel
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
tmp=$(mktemp -d)

app_state() { # prints ok | missing | wrong-hash | not-executable
    [ -f "$APP" ] || { echo missing; return; }
    got=$(sha256sum "$APP" | cut -d' ' -f1)
    [ "$got" = "$SHA256" ] || { echo wrong-hash; return; }
    [ -x "$APP" ] || { echo not-executable; return; }
    echo ok
}

# Read the launcher, the icons and the wrapper text the AppImage would install, from the AppImage itself.
expected() {
    mkdir -p "$tmp/x"
    ( cd "$tmp/x" && "$APP" --appimage-extract "usr/share/applications/$DESK_ID.desktop" >/dev/null 2>&1 \
        && "$APP" --appimage-extract 'usr/share/icons/*' >/dev/null 2>&1 ) \
        || { echo "install.sh: $APP cannot list its own files (--appimage-extract failed)" >&2; exit 1; }
    src=$tmp/x/squashfs-root
    [ -f "$src/usr/share/applications/$DESK_ID.desktop" ] || { echo "install.sh: the AppImage has no launcher" >&2; exit 1; }
    esc=$(printf '%s' "$APP_REAL" | sed 's/[\\&|]/\\&/g')
    sed -e "s|^Exec=.*|Exec=\"$esc\" %F|" -e '/^TryExec=/d' "$src/usr/share/applications/$DESK_ID.desktop" > "$tmp/desktop"
    printf '#!/bin/sh\n%s\nSOLIDCRAFT_APPIMAGE_CLI=1 exec "%s" "$@"\n' "$CLI_MARKER" "$APP_REAL" > "$tmp/cli"
    ICON_SRC=$src/usr/share/icons/hicolor
    ( cd "$ICON_SRC" && find . -type f | sed 's|^\./||' | sort ) > "$tmp/icons"
}

# a wrapper this module may overwrite: absent, or carrying the marker (AppRun never touches someone else's file)
cli_is_ours() { [ ! -e "$CLI" ] && [ ! -L "$CLI" ] && return 0; [ -f "$CLI" ] && [ ! -L "$CLI" ] && grep -qF "$CLI_MARKER" "$CLI"; }

is_stray() { # a Chrome web-app launcher named SolidCraft (a literal glob that matched nothing is no file)
    [ -f "$1" ] && grep -qx 'Name=SolidCraft' "$1" && grep -q '^Exec=.*--app-id=' "$1"
}

check() { # one line per problem; 0 ok, 3 drift
    bad=0
    state=$(app_state)
    case "$state" in
    ok) ;;
    missing) echo "MISSING: $APP (SolidCraft $VERSION, $URL)"; bad=1 ;;
    wrong-hash) echo "DIFFERENT: $APP is not the pinned SolidCraft $VERSION (sha256 $SHA256)"; bad=1 ;;
    not-executable) echo "DIFFERENT: $APP is not executable"; bad=1 ;;
    esac
    if [ "$state" = ok ]; then
        expected
        cmp -s "$tmp/desktop" "$DESKTOP" 2>/dev/null || { echo "MISSING: $DESKTOP (absent or different)"; bad=1; }
        if cmp -s "$tmp/cli" "$CLI" 2>/dev/null && [ -x "$CLI" ]; then :; else
            if cli_is_ours; then echo "MISSING: $CLI (absent or different)"; else echo "BLOCKED: $CLI exists and is not the SolidCraft wrapper"; fi
            bad=1
        fi
        for rel in $(cat "$tmp/icons"); do
            cmp -s "$ICON_SRC/$rel" "$ICONS/$rel" 2>/dev/null || { echo "MISSING: $ICONS/$rel (absent or different)"; bad=1; }
        done
    else
        echo "PENDING: launcher, icons and wrapper are rewritten from the new AppImage"
    fi
    for f in "$APPS"/chrome-*.desktop; do
        is_stray "$f" && { echo "STRAY: $f is the removed Chrome web-app variant of SolidCraft"; bad=1; }
    done
    [ "$bad" = 0 ] && { echo "ok: SolidCraft $VERSION at $APP"; return 0; }
    return 3
}

install_file() { # install_file SRC DEST MODE: atomic, cmp-based; returns 0 when it wrote
    cmp -s "$1" "$2" 2>/dev/null && { [ "$3" != 755 ] || [ -x "$2" ]; } && return 1
    mkdir -p "$(dirname "$2")"
    if ! { cp "$1" "$2.tmp.$$" && chmod "$3" "$2.tmp.$$" && mv -f "$2.tmp.$$" "$2"; }; then
        rm -f "$2.tmp.$$"
        echo "install.sh: cannot write $2" >&2
        exit 1
    fi
    return 0
}

download() {
    command -v curl >/dev/null || { echo "install.sh: curl not found" >&2; exit 1; }
    mkdir -p "$(dirname "$APP")"
    part=$APP.part.$$
    trap 'rm -f "$part"; cleanup' EXIT
    rc=0
    curl --fail --location --silent --show-error --retry 2 -o "$part" "$URL" || rc=$?
    if [ "$rc" != 0 ]; then
        rm -f "$part"
        # resolver / connect / timeout / TLS / interrupted transfer: temporary; an HTTP error (22) or anything else is final
        case "$rc" in 5 | 6 | 7 | 28 | 35 | 52 | 55 | 56) exit 75 ;; esac
        echo "install.sh: downloading $URL failed (curl exit $rc)" >&2
        exit 1
    fi
    got=$(sha256sum "$part" | cut -d' ' -f1)
    if [ "$got" != "$SHA256" ]; then
        rm -f "$part"
        echo "install.sh: $ASSET has sha256 $got, pinned $SHA256: nothing was replaced" >&2
        exit 1
    fi
    chmod 755 "$part"
    mv -f "$part" "$APP"
    trap cleanup EXIT
    # mv replaced $APP itself (a symlink there is gone), so the path the launcher and wrapper carry is resolved again
    APP_REAL=$(readlink -f "$APP" 2>/dev/null || printf '%s' "$APP")
    echo "installed $APP (SolidCraft $VERSION)"
}

case "${1:-}" in
--check) check; exit $? ;;
--plan)
    if check >/dev/null 2>&1; then echo "nothing to do"; exit 0; fi
    if [ "$(app_state)" != ok ]; then
        echo "download $URL, verify sha256 $SHA256, install as $APP (mode 755)"
    fi
    echo "write $DESKTOP, the icons in $ICONS and $CLI from the AppImage's own files (no GUI start)"
    echo "gtk-update-icon-cache $ICONS   (only when an icon was written)"
    for f in "$APPS"/chrome-*.desktop; do
        is_stray "$f" && echo "remove $f (the Chrome web-app variant of SolidCraft)"
    done
    exit 0 ;;
"") ;;
*) echo "usage: install.sh [--check|--plan]" >&2; exit 2 ;;
esac

[ "$(app_state)" = ok ] || download
expected

if install_file "$tmp/desktop" "$DESKTOP" 644; then
    echo "wrote $DESKTOP"
    command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$APPS" >/dev/null 2>&1 || true
fi

if cli_is_ours; then
    install_file "$tmp/cli" "$CLI" 755 && echo "wrote $CLI" || true
else
    echo "needs manual: $CLI exists and is not the SolidCraft wrapper (move it away, then run apply again)" >&2
    exit 10
fi

changed=0
for rel in $(cat "$tmp/icons"); do
    # the stale cache goes first: an install interrupted after the copy would otherwise leave a cache that hides the icon
    cmp -s "$ICON_SRC/$rel" "$ICONS/$rel" 2>/dev/null || rm -f "$ICONS/icon-theme.cache"
    if install_file "$ICON_SRC/$rel" "$ICONS/$rel" 644; then changed=1; fi
done
if [ "$changed" = 1 ]; then
    echo "installed icons in $ICONS"
    # GTK trusts an existing icon cache over the directories: one that cannot be rebuilt is removed, not left stale
    if ! { command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -f -t "$ICONS" >/dev/null 2>&1; }; then
        rm -f "$ICONS/icon-theme.cache"
        echo "install.sh: the icon cache could not be rebuilt and was removed; GTK reads the icon directories instead" >&2
    fi
fi

for f in "$APPS"/chrome-*.desktop; do
    is_stray "$f" || continue
    rm -f -- "$f"
    echo "removed $f (the Chrome web-app variant of SolidCraft)"
done
check
