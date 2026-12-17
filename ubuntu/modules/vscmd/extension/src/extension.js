// hyperide.window-control — the vscmd companion extension.
// Deliberately separate from HyperIDE: it must keep working (and be reloadable) when a broken HyperIDE
// build is what needs reloading. It only starts the WindowControl socket server.
'use strict';

const vscode = require('vscode');
const { startWindowControlServer } = require('./server');

let server = null;

function activate(context) {
  // sockets and process.getuid() are POSIX: a Settings Sync install on Windows stays inert
  if (process.platform === 'win32') return;
  try {
    server = startWindowControlServer({ vscode, context });
  } catch (err) {
    console.error('[window-control] not started: ' + (err && err.message ? err.message : err));
    return;
  }
  server.ready.catch((err) => console.error('[window-control] could not bind a socket: ' + (err && err.message ? err.message : err)));
  context.subscriptions.push({ dispose: deactivate });
}

function deactivate() {
  const running = server;
  server = null;
  return running ? running.stop() : undefined;
}

module.exports = { activate, deactivate };
