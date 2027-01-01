// The socket server (transport only): one unix socket per workspace folder of this window, in a
// private directory (0700, socket 0600 — file permissions are the auth), one JSON-RPC request per
// connection, answered by the WindowControl port. The vscode API arrives as an argument.
'use strict';

const net = require('node:net');
const fs = require('node:fs');
const path = require('node:path');
const core = require('./core');
const { createWindowControl, WindowControlError } = require('./window-control');

const MAX_REQUEST_BYTES = 1 << 20;
const REQUEST_TIMEOUT_MS = 10000;

function ensureSocketDir(dir, uid) {
  fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
  let stat = fs.lstatSync(dir);
  if (stat.isDirectory() && !stat.isSymbolicLink() && stat.uid === uid && (stat.mode & 0o077) !== 0) {
    fs.chmodSync(dir, 0o700); // ours but too open (created under a lax umask): close it
    stat = fs.lstatSync(dir);
  }
  if (!core.isSafeSocketDir(stat, uid)) {
    throw new Error('unsafe socket directory ' + dir + ' (it must be a real directory owned by uid ' + uid + ' with mode 0700)');
  }
}

function startWindowControlServer({ vscode, context, env, uid, pid, schedule, requestTimeoutMs }) {
  const owner = uid === undefined ? process.getuid() : uid;
  const processId = pid === undefined ? process.pid : pid;
  const requestTimeout = requestTimeoutMs === undefined ? REQUEST_TIMEOUT_MS : requestTimeoutMs;
  const dir = core.socketDir(env || process.env, owner);
  ensureSocketDir(dir, owner);

  const control = createWindowControl({ vscode, context, schedule });

  const dispatch = async (method, params) => {
    switch (method) {
      case 'ping':
        return control.ping();
      case 'info':
        return control.info();
      case 'getDiagnostics':
        return control.getDiagnostics(params.uri);
      case 'runCommand':
        return control.runCommand(params.commandId, params.args);
      default:
        throw new WindowControlError('method not found: ' + method, -32601, 1);
    }
  };

  const respond = async (text) => {
    const msg = core.parseRequest(text);
    if (!msg) return core.makeError(null, -32700, 'parse error');
    try {
      return core.makeResult(msg.id, await dispatch(msg.method, msg.params || {}));
    } catch (err) {
      if (err instanceof WindowControlError) return core.makeError(msg.id, err.code, err.message, { exitCode: err.exitCode });
      return core.makeError(msg.id, -32603, String((err && err.message) || err));
    }
  };

  const open = new Set();
  const handleConnection = (sock) => {
    open.add(sock);
    sock.on('close', () => open.delete(sock));
    sock.setTimeout(requestTimeout, () => sock.destroy());
    const chunks = [];
    let size = 0;
    let tooLarge = false;
    sock.on('data', (chunk) => {
      if (tooLarge) return; // the client is still sending: discard, so closing never resets the connection under its answer
      size += chunk.length;
      if (size <= MAX_REQUEST_BYTES) return void chunks.push(chunk);
      tooLarge = true;
      chunks.length = 0;
      sock.end(JSON.stringify(core.makeError(null, -32600, 'request too large (limit ' + MAX_REQUEST_BYTES + ' bytes)')) + '\n');
    });
    sock.on('error', () => {
      /* the client hung up: nothing to answer */
    });
    sock.on('end', async () => {
      if (tooLarge) return;
      sock.setTimeout(0); // the timeout guards READING the request; a command may take as long as it needs
      const response = await respond(Buffer.concat(chunks).toString('utf8'));
      sock.end(JSON.stringify(response) + '\n');
    });
  };

  // One socket per workspace folder; an empty workspace still gets one (keyed by the session id) so
  // `vscmd list` sees the window.
  const wantedKeys = () => {
    const folders = control.workspaceFolders();
    return new Set(folders.length ? folders : ['empty:' + vscode.env.sessionId]);
  };

  const sockets = new Map(); // key -> { server, path, listening }
  const bind = (key) => {
    const socketPath = path.join(dir, core.socketName(key, processId));
    try {
      fs.unlinkSync(socketPath); // only a leftover of an earlier process with this very pid can be here
    } catch {
      /* normal first bind */
    }
    // allowHalfOpen: the answer is written after an await inside the 'end' handler. With the default
    // (false) Node ends the writable side as soon as the 'end' listeners return, and the answer would
    // be dropped as a write-after-end.
    const server = net.createServer({ allowHalfOpen: true }, handleConnection);
    const listening = new Promise((resolve, reject) => {
      server.once('error', reject);
      server.listen(socketPath, () => {
        server.removeListener('error', reject);
        server.on('error', () => {
          /* a later socket error must never crash the extension host */
        });
        try {
          fs.chmodSync(socketPath, 0o600);
        } catch (err) {
          reject(err); // a rejected bind, not an uncaught exception in the extension host
          return;
        }
        resolve();
      });
    });
    const entry = { server, path: socketPath, listening };
    sockets.set(key, entry);
    listening.catch(() => {
      if (sockets.get(key) === entry) sockets.delete(key); // a failed bind is retried by the next refresh
    });
    return listening;
  };
  const unbind = async (entry) => {
    await entry.listening.catch(() => {});
    // an old Node waits in close() for connections still open: a request in flight must not hold up the refresh queue
    for (const sock of open) if (sock.server === entry.server) sock.destroy();
    // closing a unix-socket server also unlinks its path
    if (entry.server.listening) await new Promise((resolve) => entry.server.close(() => resolve()));
  };

  // Refreshes run one at a time: a folder removed and added again must not have its old close() unlink the
  // path the new bind just took.
  let stopped = false;
  let queue = Promise.resolve();
  const sync = async () => {
    if (stopped) return;
    const wanted = wantedKeys();
    const jobs = [];
    for (const key of wanted) if (!sockets.has(key)) jobs.push(bind(key));
    for (const [key, entry] of [...sockets]) {
      if (wanted.has(key)) continue;
      sockets.delete(key);
      jobs.push(unbind(entry));
    }
    await Promise.all(jobs);
  };
  const refresh = () => {
    const run = queue.then(sync, sync);
    queue = run.catch(() => {});
    return run;
  };

  // "Add Folder to Workspace" does not restart the extension host: follow the folder set.
  const subscription =
    vscode.workspace && vscode.workspace.onDidChangeWorkspaceFolders
      ? vscode.workspace.onDidChangeWorkspaceFolders(() => {
          refresh().catch((err) => {
            console.error('[window-control] could not follow the workspace folders: ' + ((err && err.message) || err));
          });
        })
      : null;

  return {
    get socketPaths() {
      return [...sockets.values()].map((entry) => entry.path);
    },
    ready: refresh(),
    refresh,
    stop: async () => {
      stopped = true;
      if (subscription && subscription.dispose) subscription.dispose();
      for (const sock of open) sock.destroy();
      await queue;
      const entries = [...sockets.values()];
      sockets.clear();
      await Promise.all(entries.map(unbind));
    },
  };
}

module.exports = { startWindowControlServer };
