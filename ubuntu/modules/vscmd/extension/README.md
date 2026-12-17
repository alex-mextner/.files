# hyperide.window-control

Companion extension for the `vscmd` CLI (the dotfiles repository's `bin/vscmd`). It lets an agent
reload this VS Code window and read its diagnostics, without any OS-level input: no keystroke
synthesis, no clipboard, no screenshots. Tested on Linux; macOS uses the same unix sockets and is
untested.

It is deliberately separate from HyperIDE: when a broken HyperIDE build is what needs
reloading, this extension must still be alive to do it. It activates on startup (`*`).

## How it works

- The extension binds one unix socket per workspace folder of the window, named
  `<sha256(realpath(folder))[:16]>.<extension host pid>.sock`, in `$XDG_RUNTIME_DIR/vscmd`
  (`/tmp/vscmd-<uid>` without it). The directory is `0700` and must be a real directory owned by
  the user (the extension refuses to bind anywhere else), the sockets are `0600`: file permissions
  are the only authentication. Both sides must see the same `XDG_RUNTIME_DIR`.
- The sockets follow the folder set: "Add Folder to Workspace" and "Remove Folder from Workspace"
  bind and close the matching sockets without a reload.
- The pid in the name makes a socket belong to one window process: a reload or a second window on
  the same folder never fights over a path. The extension deletes only its own sockets (closing the
  window does it); the CLI removes any socket nothing listens on (the connection is refused), whatever
  its pid says, so a pid number reused by an unrelated process cannot make a leftover permanent. A
  window in another pid namespace still answers, so it is never taken for stale. Exit 5 of the CLI is
  something else: a listener accepted the connection and stayed silent (a busy or starting host).
- One JSON-RPC request per connection: `ping`, `info`, `getDiagnostics`, `runCommand`. The request ends where
  the client half-closes its side (shutdown of the write end): a client that waits for the answer without it
  gets silence until the idle timeout. The idle
  timeout guards reading the request only, so a command may take as long as it needs; a request over
  1 MiB is answered with an error.
- `runCommand` enforces an allow-list: the window, extension-host and webview reloads, the Problems
  view and every `hypercanvas.*` command. Anything else is refused with exit code 3. Arguments are
  accepted only for the exact-listed workbench commands; a `hypercanvas.*` command gets none, so the
  prefix never forwards caller-chosen data into HyperIDE's command surface, and in an untrusted
  workspace (Restricted Mode) a `hypercanvas.*` command is refused altogether. The CLI refuses an
  off-list command itself, before any window is asked.
- `workbench.action.reloadWindow` and `workbench.action.restartExtensionHost` tear down the extension
  host that is answering, so they are answered first (`{"scheduled":true}`) and executed ~50 ms later.
  The result of a reload is visible only as a new extension host `pid` in `info`.
- `getDiagnostics` returns the Problems of every file and the tail of the `HyperIDE Diagnostics` and
  `HyperIDE Dev Server` output channels of THIS extension host, read from the extension-host log files
  on disk (`<logs>/window<N>/exthost/output_logging_<start>/<n>-<channel>.log`; a session directory
  older than the host is the previous host's and is ignored). Read-only.
- `info` reports the window id (`<session>/window<N>`: stable across reloads), the workspace
  folders, the extension-host pid (the number that changes on a reload), the VS Code and HyperIDE
  versions and the logs directory.

The CLI side lives in the same repository and loads `src/core.js` from here, so socket naming and the
allow-list have exactly one definition. A frozen extension host cannot answer: the socket lives in it.

## Permissions

The owner explicitly authorized agents to reload his window through this CLI (Telegram order of
2026-12-16). Use it sparingly: reload only when the owner's test needs it or he asked. Never type
into windows; this extension only runs allow-listed commands.

## Rebuilding the VSIX

`ubuntu/modules/vscmd/build-vsix.sh` packages `extension/` into
`ubuntu/modules/vscmd/dist/hyperide.window-control-<version>.vsix` (needs npm network access once,
for the pinned `@vscode/vsce`). Commit the VSIX with the sources and bump `version` in `package.json`
when they change: the module installs from that committed file, with no network, and a test fails
when the VSIX and the sources differ. The install module also records the sha256 of the VSIX it
installed, so a rebuild that forgot the bump is still installed.
