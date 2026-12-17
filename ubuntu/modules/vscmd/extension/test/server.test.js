// The socket server (transport only) over a fake vscode API: socket permissions and naming,
// stale-socket takeover, framing, error mapping, reply-before-reload, safe stop.
// Run: bun test --isolate test/server.test.js
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const net = require('node:net');
const { startWindowControlServer } = require('../src/server');
const { socketDir, socketName } = require('../src/core');

function rpc(sockPath, method, params, raw) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    const sock = net.connect(sockPath);
    sock.on('error', reject);
    sock.on('data', (c) => chunks.push(c));
    sock.on('end', () => {
      try {
        resolve(JSON.parse(Buffer.concat(chunks).toString('utf8')));
      } catch (e) {
        reject(e);
      }
    });
    sock.end(raw !== undefined ? raw : JSON.stringify({ jsonrpc: '2.0', id: 1, method, params: params || {} }));
  });
}

function fakeVscode(opts) {
  const executed = [];
  const listeners = [];
  const folders = opts.folders || []; // mutable on purpose: tests add and remove folders later
  return {
    executed,
    folders,
    listeners,
    vscode: {
      env: { sessionId: opts.sessionId || 'sess-1' },
      version: '1.124.2',
      commands: {
        executeCommand: async (id, ...args) => {
          if (opts.execDelayMs) await new Promise((r) => setTimeout(r, opts.execDelayMs));
          executed.push({ id, args, at: Date.now() });
          if (opts.execError) throw new Error(opts.execError);
          return 'ok';
        },
      },
      workspace: {
        get workspaceFolders() {
          return folders.map((f) => ({ uri: { fsPath: f } }));
        },
        onDidChangeWorkspaceFolders: (listener) => {
          listeners.push(listener);
          return { dispose: () => listeners.splice(listeners.indexOf(listener), 1) };
        },
      },
      languages: { getDiagnostics: () => [[{ fsPath: '/w/a.ts' }, [{ range: { start: { line: 0, character: 1 }, end: { line: 0, character: 2 } }, severity: 0, message: 'm', source: 's', code: 1 }]]] },
      extensions: { getExtension: () => ({ packageJSON: { version: '0.1.83' } }) },
      Uri: { file: (p) => ({ fsPath: p }) },
    },
  };
}

describe('window control server', () => {
  let runtime;
  let stops = [];
  const folders = [];

  const mkFolder = () => {
    const f = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'vscmd-ws-')));
    folders.push(f);
    return f;
  };

  beforeEach(() => {
    runtime = fs.mkdtempSync(path.join(os.tmpdir(), 'vscmd-test-'));
    stops = [];
  });

  afterEach(async () => {
    for (const stop of stops) await stop();
    fs.rmSync(runtime, { recursive: true, force: true });
    for (const f of folders.splice(0)) fs.rmSync(f, { recursive: true, force: true });
  });

  async function start(fake, extra) {
    const server = startWindowControlServer({
      vscode: fake.vscode,
      context: { logUri: { fsPath: path.join(runtime, 'exthost', 'hyperide.window-control') } },
      env: { XDG_RUNTIME_DIR: runtime },
      uid: process.getuid(),
      ...extra,
    });
    stops.push(() => server.stop());
    await server.ready;
    return server;
  }

  const dirOf = () => socketDir({ XDG_RUNTIME_DIR: runtime }, process.getuid());

  test('creates a 0700 socket dir and a 0600 socket keyed by the workspace folder', async () => {
    const ws = mkFolder();
    const server = await start(fakeVscode({ folders: [ws] }));
    const sock = path.join(dirOf(), socketName(ws, process.pid));
    expect(server.socketPaths).toEqual([sock]);
    expect(fs.statSync(dirOf()).mode & 0o777).toBe(0o700);
    expect(fs.statSync(sock).mode & 0o777).toBe(0o600);
  });

  test('a symlinked workspace folder is keyed by its real path (the CLI realpaths -p)', async () => {
    const ws = mkFolder();
    const link = path.join(runtime, 'link-to-ws');
    fs.symlinkSync(ws, link);
    const server = await start(fakeVscode({ folders: [link] }));
    expect(server.socketPaths).toEqual([path.join(dirOf(), socketName(ws, process.pid))]);
  });

  test('startup never touches files it did not create (the CLI alone decides what is stale)', async () => {
    const ws = mkFolder();
    fs.mkdirSync(dirOf(), { recursive: true, mode: 0o700 });
    // a dead pid may still be a live window of ANOTHER pid namespace (flatpak, a container): not ours to judge
    const files = [socketName(ws, 2147483646), socketName(ws, process.ppid), 'vscode-notours.sock'].map((n) => path.join(dirOf(), n));
    for (const f of files) fs.writeFileSync(f, '');
    await start(fakeVscode({ folders: [ws] }));
    for (const f of files) expect(fs.existsSync(f)).toBe(true);
  });

  test('an empty workspace still exposes one socket so `vscmd list` sees the window', async () => {
    const server = await start(fakeVscode({ folders: [], sessionId: 'win-empty' }));
    expect(server.socketPaths.length).toBe(1);
    const info = (await rpc(server.socketPaths[0], 'info')).result;
    expect(info.workspaceFolders).toEqual([]);
    expect(info.windowId).toBe('win-empty');
  });

  test('a multi-root workspace gets one socket per folder, all answering for the same window', async () => {
    const a = mkFolder();
    const b = mkFolder();
    const server = await start(fakeVscode({ folders: [a, b], sessionId: 'win-multi' }));
    expect(new Set(server.socketPaths)).toEqual(new Set([path.join(dirOf(), socketName(a, process.pid)), path.join(dirOf(), socketName(b, process.pid))]));
    for (const p of server.socketPaths) expect((await rpc(p, 'info')).result.windowId).toBe('win-multi');
  });

  test('each method answers over the socket: ping, info, getDiagnostics, runCommand', async () => {
    const ws = mkFolder();
    const fake = fakeVscode({ folders: [ws], sessionId: 'win-A' });
    const sock = (await start(fake)).socketPaths[0];
    expect((await rpc(sock, 'ping')).result).toEqual({ pong: true });
    expect((await rpc(sock, 'info')).result.windowId).toBe('win-A');
    expect((await rpc(sock, 'getDiagnostics')).result.diagnostics[0].items[0].message).toBe('m');
    const run = await rpc(sock, 'runCommand', { commandId: 'hypercanvas.startDevServer' });
    expect(run.result).toEqual({ executed: true, result: 'ok' });
    expect(fake.executed.map((e) => [e.id, e.args])).toEqual([['hypercanvas.startDevServer', []]]);
  });

  test('a refusal travels as a JSON-RPC error carrying exitCode 3', async () => {
    const ws = mkFolder();
    const fake = fakeVscode({ folders: [ws] });
    const sock = (await start(fake)).socketPaths[0];
    const res = await rpc(sock, 'runCommand', { commandId: 'workbench.action.files.saveAll' });
    expect(res.error.data.exitCode).toBe(3);
    expect(res.error.message).toContain('workbench.action.files.saveAll');
    expect(fake.executed).toEqual([]);
  });

  test('a failing allowed command travels as exitCode 1', async () => {
    const ws = mkFolder();
    const sock = (await start(fakeVscode({ folders: [ws], execError: "command 'x' not found" }))).socketPaths[0];
    const res = await rpc(sock, 'runCommand', { commandId: 'hypercanvas.nope' });
    expect(res.error.data.exitCode).toBe(1);
    expect(res.error.message).toContain("command 'x' not found");
  });

  test('unknown methods and unparsable requests are JSON-RPC errors', async () => {
    const ws = mkFolder();
    const sock = (await start(fakeVscode({ folders: [ws] }))).socketPaths[0];
    expect((await rpc(sock, 'bogus')).error.code).toBe(-32601);
    expect((await rpc(sock, null, null, 'not json')).error.code).toBe(-32700);
  });

  test('reloadWindow is answered BEFORE the command executes (the reload kills the answering host)', async () => {
    const ws = mkFolder();
    const fake = fakeVscode({ folders: [ws] });
    const sock = (await start(fake)).socketPaths[0];
    const repliedAt = await new Promise((resolve, reject) => {
      const c = net.connect(sock);
      c.on('error', reject);
      c.on('data', () => resolve(Date.now()));
      c.end(JSON.stringify({ jsonrpc: '2.0', id: 5, method: 'runCommand', params: { commandId: 'workbench.action.reloadWindow' } }));
    });
    expect(fake.executed).toEqual([]); // not before the reply went out
    await new Promise((r) => setTimeout(r, 300));
    expect(fake.executed.map((e) => e.id)).toEqual(['workbench.action.reloadWindow']);
    expect(repliedAt).toBeLessThan(fake.executed[0].at);
  });

  test('a command that outlives the request timeout still gets its answer (the timeout guards reading only)', async () => {
    const ws = mkFolder();
    const server = await start(fakeVscode({ folders: [ws], execDelayMs: 250 }), { requestTimeoutMs: 60 });
    const res = await rpc(server.socketPaths[0], 'runCommand', { commandId: 'workbench.actions.view.problems' });
    expect(res.result).toEqual({ executed: true, result: 'ok' });
  });

  test('a client that connects and sends nothing is dropped after the request timeout', async () => {
    const ws = mkFolder();
    const server = await start(fakeVscode({ folders: [ws] }), { requestTimeoutMs: 60 });
    const closedAfter = await new Promise((resolve, reject) => {
      const started = Date.now();
      const c = net.connect(server.socketPaths[0]);
      c.on('error', reject);
      c.on('close', () => resolve(Date.now() - started));
    });
    expect(closedAfter).toBeLessThan(1000);
  });

  test('folders added or removed later gain or lose their socket', async () => {
    const a = mkFolder();
    const b = mkFolder();
    const fake = fakeVscode({ folders: [a] });
    const server = await start(fake);
    const pathOf = (f) => path.join(dirOf(), socketName(f, process.pid));
    expect(server.socketPaths).toEqual([pathOf(a)]);
    fake.folders.push(b);
    await server.refresh();
    expect(new Set(server.socketPaths)).toEqual(new Set([pathOf(a), pathOf(b)]));
    expect((await rpc(pathOf(b), 'info')).result.workspaceFolders).toEqual([a, b]);
    fake.folders.splice(0, 1); // "Remove Folder from Workspace"
    await server.refresh();
    expect(server.socketPaths).toEqual([pathOf(b)]);
    expect(fs.existsSync(pathOf(a))).toBe(false);
    await server.refresh(); // idempotent
    expect(server.socketPaths).toEqual([pathOf(b)]);
  });

  test('the workspace-folders event refreshes the sockets by itself and stop unsubscribes', async () => {
    const a = mkFolder();
    const b = mkFolder();
    const fake = fakeVscode({ folders: [a] });
    const server = await start(fake);
    expect(fake.listeners.length).toBe(1);
    fake.folders.push(b);
    fake.listeners[0]({ added: [], removed: [] });
    for (let i = 0; i < 40 && server.socketPaths.length < 2; i++) await new Promise((r) => setTimeout(r, 25));
    expect(server.socketPaths.length).toBe(2);
    await server.stop();
    expect(fake.listeners.length).toBe(0);
  });

  test('a request over the size limit is answered with a JSON-RPC error, not silently dropped', async () => {
    const ws = mkFolder();
    const server = await start(fakeVscode({ folders: [ws] }));
    const huge = JSON.stringify({ jsonrpc: '2.0', id: 1, method: 'runCommand', params: { commandId: 'workbench.actions.view.problems', args: ['x'.repeat(1100 * 1024)] } });
    const res = await rpc(server.socketPaths[0], null, null, huge);
    expect(res.error.code).toBe(-32600);
    expect(res.error.message).toContain('too large');
    expect((await rpc(server.socketPaths[0], 'ping')).result).toEqual({ pong: true }); // the server is fine afterwards
  });

  test('a request still in flight on a removed folder does not hold up the next folder change', async () => {
    const a = mkFolder();
    const b = mkFolder();
    const fake = fakeVscode({ folders: [a, b], execDelayMs: 600 });
    const server = await start(fake);
    const pathOf = (f) => path.join(dirOf(), socketName(f, process.pid));
    const slow = rpc(pathOf(b), 'runCommand', { commandId: 'workbench.actions.view.problems' }).catch(() => 'dropped');
    await new Promise((r) => setTimeout(r, 100)); // the command is now running
    fake.folders.splice(1, 1); // remove b while its request is in flight
    const started = Date.now();
    await server.refresh();
    expect(Date.now() - started).toBeLessThan(300);
    expect(server.socketPaths).toEqual([pathOf(a)]);
    await slow;
  });

  test('stop closes and removes its sockets', async () => {
    const ws = mkFolder();
    const server = await start(fakeVscode({ folders: [ws] }));
    const sock = server.socketPaths[0];
    await server.stop();
    expect(fs.existsSync(sock)).toBe(false);
    await expect(rpc(sock, 'ping')).rejects.toBeTruthy();
  });

  test('two windows on one folder get distinct sockets; stopping one leaves the other reachable', async () => {
    const ws = mkFolder();
    const first = await start(fakeVscode({ folders: [ws], sessionId: 'one' }), { pid: process.pid });
    const second = await start(fakeVscode({ folders: [ws], sessionId: 'two' }), { pid: process.ppid });
    expect(second.socketPaths[0]).not.toBe(first.socketPaths[0]);
    await first.stop();
    expect((await rpc(second.socketPaths[0], 'info')).result.windowId).toBe('two');
  });

  test('refuses to bind inside a socket directory that is a symlink', () => {
    const elsewhere = fs.mkdtempSync(path.join(os.tmpdir(), 'vscmd-elsewhere-'));
    fs.symlinkSync(elsewhere, dirOf());
    try {
      expect(() =>
        startWindowControlServer({
          vscode: fakeVscode({ folders: [mkFolder()] }).vscode,
          context: { logUri: { fsPath: path.join(runtime, 'x') } },
          env: { XDG_RUNTIME_DIR: runtime },
          uid: process.getuid(),
        }),
      ).toThrow(/unsafe socket directory/);
      expect(fs.readdirSync(elsewhere)).toEqual([]);
    } finally {
      fs.rmSync(elsewhere, { recursive: true, force: true });
    }
  });
});
