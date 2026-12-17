// vscmd core — the portable half shared by the companion extension and the bin/vscmd shim: the
// command allow-list, socket naming, socket-directory rules, JSON-RPC framing and exit-code mapping.
// Pure code (crypto only): there is exactly one definition of the protocol.
'use strict';

const crypto = require('node:crypto');

// The only workbench commands an agent may trigger. Window/host/webview reloads (the dev-loop
// need) plus one read-only Problems view command. Everything else — anything that writes files,
// runs git, opens dialogs or types into the UI — is refused server-side with exit code 3.
const ALLOWED_EXACT = new Set([
  'workbench.action.reloadWindow',
  'workbench.action.restartExtensionHost',
  'workbench.action.webview.reloadWebviewAction',
  'developer.reloadWebviews',
  'workbench.actions.view.problems',
]);
// Every command of the HyperIDE extension is allowed: it owns its own surface.
const ALLOWED_PREFIXES = new Set(['hypercanvas.']);

// These commands tear down the extension host that is answering the socket, so the answer must go out BEFORE
// they are dispatched: a reply sent after the reload never arrives. (The webview reloads leave the host alive:
// they are awaited like any other command, and a failure reaches the caller.)
const REPLY_FIRST = new Set(['workbench.action.reloadWindow', 'workbench.action.restartExtensionHost']);

function isCommandAllowed(commandId) {
  if (typeof commandId !== 'string' || commandId === '') return false;
  if (ALLOWED_EXACT.has(commandId)) return true;
  for (const prefix of ALLOWED_PREFIXES) {
    if (commandId.startsWith(prefix)) return true;
  }
  return false;
}

// Arguments are caller-chosen JSON. The hypercanvas. prefix trusts HyperIDE's whole command surface, present
// and future, so it never receives any; only the exact-listed workbench commands may.
function allowsArgs(commandId) {
  return ALLOWED_EXACT.has(commandId);
}

// One socket per window PROCESS: <16 hex of sha256(workspace real path)>.<extension host pid>.sock.
// The folder part lets `vscmd -p <folder>` find its window; the pid part means a reload or a second
// window on the same folder never fights over a path.
function socketPrefix(workspaceFolder) {
  return crypto.createHash('sha256').update(workspaceFolder).digest('hex').slice(0, 16) + '.';
}

function socketName(workspaceFolder, pid) {
  return socketPrefix(workspaceFolder) + pid + '.sock';
}

const SOCKET_NAME = /^([0-9a-f]{16})\.(\d+)\.sock$/;

function parseSocketName(name) {
  const match = SOCKET_NAME.exec(name);
  return match ? { hash: match[1], pid: Number(match[2]) } : null;
}

function socketDir(env, uid) {
  const runtime = env && env.XDG_RUNTIME_DIR;
  return runtime ? String(runtime).replace(/\/+$/, '') + '/vscmd' : '/tmp/vscmd-' + uid;
}

// Where the CLI looks. The extension binds in socketDir(); an agent shell WITHOUT XDG_RUNTIME_DIR (cron, a
// bare unit) must still find a window whose VS Code had one, so it also tries the systemd per-user dir. An
// explicit XDG_RUNTIME_DIR is exclusive: a private one never reaches into the user's real windows.
function candidateSocketDirs(env, uid) {
  const primary = socketDir(env, uid);
  return env && env.XDG_RUNTIME_DIR ? [primary] : [primary, '/run/user/' + uid + '/vscmd'];
}

// Directory rule behind "file permissions are the auth": a real directory, ours, closed to group and world.
function isSafeSocketDir(stat, uid) {
  return stat.isDirectory() && !stat.isSymbolicLink() && stat.uid === uid && (stat.mode & 0o077) === 0;
}

// The server refuses with data.exitCode 3; every other failure is a generic error (exit 1).
// Exit 2 (ambiguous window) and 4 (no socket) are client-side decisions: there is no server to ask.
function exitCodeFor(err) {
  return err && err.data && err.data.exitCode === 3 ? 3 : 1;
}

function makeRequest(id, method, params) {
  return { jsonrpc: '2.0', id, method, params };
}

function parseRequest(text) {
  try {
    const msg = JSON.parse(text);
    if (msg && msg.jsonrpc === '2.0' && typeof msg.id !== 'undefined' && typeof msg.method === 'string') return msg;
  } catch {
    /* junk input becomes a parse error response */
  }
  return null;
}

function makeResult(id, result) {
  return { jsonrpc: '2.0', id, result };
}

function makeError(id, code, message, data) {
  const msg = { jsonrpc: '2.0', id, error: { code, message } };
  if (data) msg.error.data = data;
  return msg;
}

module.exports = {
  ALLOWED_EXACT,
  ALLOWED_PREFIXES,
  REPLY_FIRST,
  isCommandAllowed,
  allowsArgs,
  socketPrefix,
  socketName,
  parseSocketName,
  socketDir,
  candidateSocketDirs,
  isSafeSocketDir,
  exitCodeFor,
  makeRequest,
  parseRequest,
  makeResult,
  makeError,
};
