// The WindowControl port and its vscode adapter. The port is four operations — ping, info,
// getDiagnostics, runCommand — that know nothing about sockets; the vscode API arrives as an argument
// so the tests drive it with a fake. Read-only except runCommand, which is gated by the allow-list.
'use strict';

const fs = require('node:fs');
const path = require('node:path');
const core = require('./core');

const REFUSED = 4000; // JSON-RPC error codes of this protocol; exit codes are what the CLI exits with
const COMMAND_FAILED = 4200;
const LOG_BUDGET = 256 * 1024; // total HyperIDE log text per getDiagnostics call
const PER_FILE_BUDGET = 64 * 1024;
// A reload kills the extension host that is answering: give the answer time to reach the socket first.
const REPLY_FLUSH_DELAY_MS = 50;
// process.uptime() and file mtimes come from different clocks: tolerate this much skew when judging a log directory's age.
// Small on purpose: an intermediate host of a quick second reload lived only a second or two before this one.
const SESSION_MTIME_SLACK_MS = 1000;

class WindowControlError extends Error {
  constructor(message, code, exitCode) {
    super(message);
    this.code = code;
    this.exitCode = exitCode;
  }
}

function realPathOf(folder) {
  // The CLI realpaths `-p` before hashing, so both sides must hash the same string even when the
  // workspace was opened through a symlink.
  try {
    return fs.realpathSync.native(folder);
  } catch {
    return folder;
  }
}

function readTail(file, maxBytes) {
  const fd = fs.openSync(file, 'r');
  try {
    const { size } = fs.fstatSync(fd);
    const length = Math.min(size, maxBytes);
    const buffer = Buffer.alloc(length);
    fs.readSync(fd, buffer, 0, length, size - length);
    const text = buffer.toString('utf8');
    if (size <= maxBytes) return text;
    const firstLine = text.indexOf('\n');
    return firstLine === -1 ? text : text.slice(firstLine + 1); // drop the cut first line (a tail with no newline stays whole)
  } finally {
    fs.closeSync(fd);
  }
}

// HyperIDE's "HyperIDE Diagnostics" and "HyperIDE Dev Server" output channels are mirrored by VS Code
// into <exthost logs>/output_logging_<start of this host>/<n>-<channel>.log. The newest such directory that
// was written since THIS extension host started belongs to it: a directory last written before the host
// started is the previous host's (right after a reload, before the new host opened a channel), never current.
// Its mtime decides, not the time stamp in its name: an epoch is immune to time zones and DST. Read-only;
// no channels and a null session when nothing is there yet. The session name says which host's logs these are.
function readHyperideLogs(exthostDir, hostStartedAt) {
  const logs = {};
  let session = null;
  try {
    const sessions = fs
      .readdirSync(exthostDir)
      .filter((name) => name.startsWith('output_logging_'))
      .filter((name) => {
        try {
          return fs.statSync(path.join(exthostDir, name)).mtimeMs >= hostStartedAt - SESSION_MTIME_SLACK_MS;
        } catch {
          return false; // vanished while listing
        }
      })
      .sort();
    const newest = sessions[sessions.length - 1];
    if (!newest) return { session, channels: logs };
    session = newest;
    let budget = LOG_BUDGET;
    for (const file of fs.readdirSync(path.join(exthostDir, newest)).sort()) {
      const channel = /^\d+-(HyperIDE .+)\.log$/.exec(file);
      if (!channel || budget <= 0) continue;
      try {
        const text = readTail(path.join(exthostDir, newest, file), Math.min(PER_FILE_BUDGET, budget));
        logs[channel[1]] = text;
        budget -= text.length;
      } catch {
        /* a log that vanished mid-read is not worth failing the call */
      }
    }
  } catch {
    /* no logs yet */
  }
  return { session, channels: logs };
}

// A diagnostic code is a string, a number or { value, target }.
function codeOf(code) {
  if (code === undefined || code === null) return null;
  return String(typeof code === 'object' ? code.value : code);
}

function shapeDiagnostic(diag) {
  const { start, end } = diag.range;
  return {
    range: start.line + ':' + start.character + '-' + end.line + ':' + end.character,
    severity: diag.severity,
    message: diag.message,
    source: diag.source === undefined ? null : diag.source,
    code: codeOf(diag.code),
  };
}

// <logs>/<session>/window<N>/exthost: the window's own log directory names the window and survives a
// reload (the pid is what changes). vscode.env.sessionId cannot serve: it is the constant
// "someValue.sessionId" when telemetry is off.
function windowIdOf(exthostDir, sessionId) {
  const windowDir = path.dirname(exthostDir);
  if (!/^window\d+$/.test(path.basename(windowDir))) return sessionId;
  return path.basename(path.dirname(windowDir)) + '/' + path.basename(windowDir);
}

function jsonSafe(value) {
  if (value === undefined) return null;
  try {
    return JSON.parse(JSON.stringify(value));
  } catch {
    return String(value);
  }
}

function createWindowControl({ vscode, context, schedule, hostStartedAt }) {
  const startedAt = hostStartedAt === undefined ? Date.now() - process.uptime() * 1000 : hostStartedAt;
  const later = schedule || ((fn, ms) => setTimeout(fn, ms));
  // The extension's own log dir is <exthost logs>/<extension id>: its parent is where exthost.log and
  // the output channels live.
  const exthostDir = path.dirname(context.logUri.fsPath);
  const workspaceFolders = () => ((vscode.workspace && vscode.workspace.workspaceFolders) || []).map((f) => realPathOf(f.uri.fsPath));

  return {
    workspaceFolders,

    ping() {
      return { pong: true };
    },

    info() {
      const hyperide = vscode.extensions.getExtension('hyperide.hypercanvas-preview');
      return {
        windowId: windowIdOf(exthostDir, vscode.env.sessionId),
        workspaceFolders: workspaceFolders(),
        pid: process.pid, // this window's extension host: it changes across a reload
        vscodeVersion: vscode.version,
        appRoot: vscode.env.appRoot === undefined ? null : vscode.env.appRoot,
        hyperideVersion: hyperide ? hyperide.packageJSON.version : null,
        logsDir: exthostDir,
      };
    },

    getDiagnostics(uri) {
      const resource = uri ? vscode.Uri.file(uri) : undefined;
      const raw = vscode.languages.getDiagnostics(resource);
      // the one-resource overload returns the bare list, the no-argument one returns [uri, list] pairs
      const entries = resource ? [[resource, raw]] : raw;
      const logs = readHyperideLogs(exthostDir, startedAt);
      return {
        diagnostics: entries.map(([entryUri, items]) => ({
          uri: entryUri.fsPath === undefined ? String(entryUri) : entryUri.fsPath,
          items: items.map(shapeDiagnostic),
        })),
        hyperideLogs: logs.channels,
        hyperideLogsSession: logs.session,
      };
    },

    async runCommand(commandId, args) {
      if (!core.isCommandAllowed(commandId)) {
        throw new WindowControlError("command '" + commandId + "' is not on the vscmd allow-list", REFUSED, 3);
      }
      // HyperIDE's commands are only as trust-aware as HyperIDE makes them: in Restricted Mode they stay shut
      if (!core.ALLOWED_EXACT.has(commandId) && vscode.workspace && vscode.workspace.isTrusted === false) {
        throw new WindowControlError("command '" + commandId + "' is refused in an untrusted workspace (trust the workspace first)", REFUSED, 3);
      }
      const commandArgs = Array.isArray(args) ? args : [];
      if (commandArgs.length > 0 && !core.allowsArgs(commandId)) {
        throw new WindowControlError("command '" + commandId + "' takes no arguments through vscmd (only the exact-listed workbench commands do)", REFUSED, 3);
      }
      if (core.REPLY_FIRST.has(commandId)) {
        later(() => {
          Promise.resolve()
            .then(() => vscode.commands.executeCommand(commandId, ...commandArgs))
            .catch(() => {
              /* the host is usually gone by now: the caller already has its answer */
            });
        }, REPLY_FLUSH_DELAY_MS);
        return { scheduled: true }; // not done: a reload shows up as a new extension host pid
      }
      try {
        const result = await vscode.commands.executeCommand(commandId, ...commandArgs);
        return { executed: true, result: jsonSafe(result) };
      } catch (err) {
        throw new WindowControlError(String((err && err.message) || err), COMMAND_FAILED, 1);
      }
    },
  };
}

module.exports = { createWindowControl, WindowControlError };
