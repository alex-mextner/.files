// Socket round-trip: the real bin/vscmd shim (node) against the real server with a fake vscode.
// No VS Code involved. Run: bun test --isolate test/roundtrip.test.js
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { execFile } = require('node:child_process');
const net = require('node:net');
const { startWindowControlServer } = require('../src/server');
const { socketDir, socketName } = require('../src/core');

const SHIM = path.resolve(__dirname, '../../../../..', 'bin', 'vscmd'); // <repo>/bin/vscmd

function runShim(env, args) {
  return new Promise((resolve) => {
    execFile(
      SHIM,
      args,
      { env: { ...process.env, ...env }, timeout: 15000 },
      (error, stdout, stderr) => resolve({ code: error ? error.code : 0, stdout, stderr }),
    );
  });
}

function fakeVscode(opts) {
  return {
    env: { sessionId: opts.sessionId },
    version: '1.124.2',
    commands: {
      executeCommand: async (id, ...args) => {
        if (opts.execDelayMs) await new Promise((r) => setTimeout(r, opts.execDelayMs));
        (opts.executed = opts.executed || []).push(id);
        (opts.calls = opts.calls || []).push([id, args]);
        return 'ok';
      },
    },
    workspace: { workspaceFolders: opts.folders.map((f) => ({ uri: { fsPath: f } })) },
    languages: {
      getDiagnostics: () => {
        const item = (i) => ({ range: { start: { line: i, character: 0 }, end: { line: i, character: 5 } }, severity: 1, message: 'bad hook ' + 'x'.repeat(opts.bigDiagnostics ? 120 : 0) + i, source: 'tsc', code: 2769 });
        const items = opts.bigDiagnostics ? Array.from({ length: opts.bigDiagnostics }, (_, i) => item(i)) : [item(2)];
        return [[{ fsPath: path.join(opts.folders[0], 'src/a.ts') }, items]];
      },
    },
    extensions: { getExtension: () => ({ packageJSON: { version: '0.1.83' } }) },
    Uri: { file: (p) => ({ fsPath: p }) },
  };
}

describe('vscmd shim against a live server', () => {
  let runtime;
  const servers = [];

  beforeEach(() => {
    runtime = fs.mkdtempSync(path.join(os.tmpdir(), 'vscmd-shim-'));
  });

  const folders = [];
  const mkFolder = () => {
    const f = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'vscmd-ws-')));
    folders.push(f);
    return f;
  };
  const silents = [];
  // a window whose extension host is busy: the socket accepts and never answers
  function silentSocket(folder, pid) {
    const dir = socketDir({ XDG_RUNTIME_DIR: runtime }, process.getuid());
    fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
    const file = path.join(dir, socketName(folder, pid));
    const server = net.createServer({ allowHalfOpen: true }, (sock) => {
      silents.push(sock);
      sock.on('error', () => {});
    });
    return new Promise((resolve) => {
      server.listen(file, () => {
        silents.push({ destroy: () => server.close() });
        resolve(file);
      });
    });
  }

  afterEach(async () => {
    for (const f of folders.splice(0)) fs.rmSync(f, { recursive: true, force: true });
    for (const s of silents.splice(0)) s.destroy();
    for (const s of servers.splice(0)) await s.stop();
    fs.rmSync(runtime, { recursive: true, force: true });
  });

  async function startWindow(opts) {
    const server = startWindowControlServer({
      vscode: fakeVscode(opts),
      context: { logUri: { fsPath: path.join(runtime, 'exthost', 'hyperide.window-control') } },
      env: { XDG_RUNTIME_DIR: runtime },
      uid: process.getuid(),
      pid: opts.pid,
    });
    servers.push(server);
    await server.ready;
    return server;
  }

  test('list reports the live window as JSON and cleans nothing away', async () => {
    const ws = mkFolder();
    await startWindow({ sessionId: 'win-A', folders: [ws] });
    const { code, stdout } = await runShim({ XDG_RUNTIME_DIR: runtime }, ['list']);
    expect(code).toBe(0);
    const windows = JSON.parse(stdout);
    expect(windows.length).toBe(1);
    expect(windows[0].windowId).toBe('win-A');
    expect(windows[0].workspaceFolders).toEqual([ws]);
    fs.rmSync(ws, { recursive: true, force: true });
  });

  test('list is [] and exit 0 when nothing is live', async () => {
    const { code, stdout } = await runShim({ XDG_RUNTIME_DIR: runtime }, ['list']);
    expect(code).toBe(0);
    expect(JSON.parse(stdout)).toEqual([]);
  });

  test('info -p targets the window whose workspace folder matches', async () => {
    const ws = mkFolder();
    await startWindow({ sessionId: 'win-B', folders: [ws] });
    const { code, stdout } = await runShim({ XDG_RUNTIME_DIR: runtime }, ['info', '-p', ws]);
    expect(code).toBe(0);
    expect(JSON.parse(stdout).windowId).toBe('win-B');
    fs.rmSync(ws, { recursive: true, force: true });
  });

  test('ping and diagnostics subcommands round-trip', async () => {
    const ws = mkFolder();
    await startWindow({ sessionId: 'win-C', folders: [ws] });
    const env = { XDG_RUNTIME_DIR: runtime };
    const ping = await runShim(env, ['ping', '-p', ws]);
    expect(ping.code).toBe(0);
    expect(JSON.parse(ping.stdout)).toEqual({ pong: true });
    const diag = await runShim(env, ['diagnostics', '-p', ws]);
    expect(diag.code).toBe(0);
    const parsed = JSON.parse(diag.stdout);
    expect(parsed.diagnostics[0].uri).toBe(path.join(ws, 'src/a.ts'));
    expect(parsed.diagnostics[0].items[0].range).toBe('2:0-2:5');
    fs.rmSync(ws, { recursive: true, force: true });
  });

  test('a refused command exits 3 and says so on stderr', async () => {
    const ws = mkFolder();
    const opts = { sessionId: 'win-D', folders: [ws] };
    await startWindow(opts);
    const { code, stderr } = await runShim({ XDG_RUNTIME_DIR: runtime }, ['git.commit', '-p', ws]);
    expect(code).toBe(3);
    expect(stderr).toContain('git.commit');
    expect(opts.executed).toBeUndefined(); // never reached vscode
    fs.rmSync(ws, { recursive: true, force: true });
  });

  test('reloadWindow exits 0 and the command was dispatched', async () => {
    const ws = mkFolder();
    const opts = { sessionId: 'win-E', folders: [ws] };
    await startWindow(opts);
    const { code, stdout } = await runShim({ XDG_RUNTIME_DIR: runtime }, ['workbench.action.reloadWindow', '-p', ws]);
    expect(code).toBe(0);
    expect(JSON.parse(stdout)).toEqual({ scheduled: true });
    for (let i = 0; i < 40 && !opts.executed; i++) await new Promise((r) => setTimeout(r, 25)); // runs after the reply
    expect(opts.executed).toContain('workbench.action.reloadWindow');
    fs.rmSync(ws, { recursive: true, force: true });
  });

  test('no socket for the target exits 4', async () => {
    const { code, stderr } = await runShim({ XDG_RUNTIME_DIR: runtime }, ['info', '-p', '/definitely/not/open']);
    expect(code).toBe(4);
    expect(stderr).toContain('/definitely/not/open');
  });

  test('a socket of a dead process is removed and reported as no socket (exit 4)', async () => {
    const { socketDir, socketName } = require('../src/core');
    const dir = socketDir({ XDG_RUNTIME_DIR: runtime }, process.getuid());
    fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
    const dead = path.join(dir, socketName('/definitely/not/open-either', 2147483646));
    fs.writeFileSync(dead, '');
    const { code } = await runShim({ XDG_RUNTIME_DIR: runtime }, ['info', '-p', '/definitely/not/open-either']);
    expect(code).toBe(4);
    expect(fs.existsSync(dead)).toBe(false);
  });

  test('a socket named for a dead pid that still ANSWERS is a live window (another pid namespace) and is kept', async () => {
    const ws = mkFolder();
    const server = await startWindow({ sessionId: 'win-ns', folders: [ws], pid: 2147483646 });
    const { code, stdout } = await runShim({ XDG_RUNTIME_DIR: runtime }, ['info', '-p', ws]);
    expect(code).toBe(0);
    expect(JSON.parse(stdout).windowId).toBe('win-ns');
    expect(fs.existsSync(server.socketPaths[0])).toBe(true);
    fs.rmSync(ws, { recursive: true, force: true });
  });

  test('a socket file nothing listens on is removed whatever its pid says (a reused pid must not block forever)', async () => {
    const { socketDir, socketName } = require('../src/core');
    const dir = socketDir({ XDG_RUNTIME_DIR: runtime }, process.getuid());
    fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
    const reused = path.join(dir, socketName('/some/folder', process.ppid)); // the pid is alive: some unrelated process got the number
    fs.writeFileSync(reused, '');
    const probe = await runShim({ XDG_RUNTIME_DIR: runtime }, ['info', '-p', '/some/folder']);
    expect(probe.code).toBe(4);
    expect(fs.existsSync(reused)).toBe(false);
    fs.writeFileSync(reused, '');
    const list = await runShim({ XDG_RUNTIME_DIR: runtime }, ['list']);
    expect(JSON.parse(list.stdout)).toEqual([]);
    expect(list.stderr).toBe(''); // no warning about a stale file
    expect(fs.existsSync(reused)).toBe(false);
  });

  test('two windows on the same folder: -p is ambiguous (exit 2) and names both', async () => {
    const ws = mkFolder();
    await startWindow({ sessionId: 'win-X', folders: [ws], pid: process.pid });
    await startWindow({ sessionId: 'win-Y', folders: [ws], pid: process.ppid });
    const { code, stderr } = await runShim({ XDG_RUNTIME_DIR: runtime }, ['ping', '-p', ws]);
    expect(code).toBe(2);
    expect(stderr).toContain('win-X');
    expect(stderr).toContain('win-Y');
    fs.rmSync(ws, { recursive: true, force: true });
  });

  test('two live windows without -p refuse with exit 2 and name them', async () => {
    const a = mkFolder();
    const b = mkFolder();
    await startWindow({ sessionId: 'win-F', folders: [a] });
    await startWindow({ sessionId: 'win-G', folders: [b] });
    const { code, stdout, stderr } = await runShim({ XDG_RUNTIME_DIR: runtime }, ['ping']);
    expect(code).toBe(2);
    expect(stderr).toContain('win-F');
    expect(stderr).toContain('win-G');
    expect(stdout.trim()).toBe(''); // stdout carries no fake success
    fs.rmSync(a, { recursive: true, force: true });
    fs.rmSync(b, { recursive: true, force: true });
  });

  test('exactly one live window works without -p', async () => {
    const ws = mkFolder();
    await startWindow({ sessionId: 'win-H', folders: [ws] });
    const { code, stdout } = await runShim({ XDG_RUNTIME_DIR: runtime }, ['ping']);
    expect(JSON.parse(stdout)).toEqual({ pong: true });
    fs.rmSync(ws, { recursive: true, force: true });
  });

  test('--version prints the version declared by the companion package.json', async () => {
    const declared = JSON.parse(fs.readFileSync(path.resolve(__dirname, '../package.json'), 'utf8')).version;
    const { code, stdout } = await runShim({ XDG_RUNTIME_DIR: runtime }, ['--version']);
    expect(code).toBe(0);
    expect(stdout.trim()).toBe('vscmd ' + declared);
  });

  test('--help documents the commands and every exit code', async () => {
    const { code, stdout } = await runShim({ XDG_RUNTIME_DIR: runtime }, ['--help']);
    expect(code).toBe(0);
    for (const word of ['vscmd <commandId>', 'diagnostics', 'list', '-p', '--timeout', '0 ', '1 ', '2 ', '3 ', '4 ', '5 ']) expect(stdout).toContain(word);
    expect(stdout).toContain('allow-list');
  });

  test('a multi-root window is ONE window: list shows it once and no -p still resolves', async () => {
    const a = mkFolder();
    const b = mkFolder();
    await startWindow({ sessionId: 'win-multi', folders: [a, b] });
    const env = { XDG_RUNTIME_DIR: runtime };
    const windows = JSON.parse((await runShim(env, ['list'])).stdout);
    expect(windows.length).toBe(1);
    expect(windows[0].workspaceFolders).toEqual([a, b]);
    expect((await runShim(env, ['ping'])).code).toBe(0); // not "2 windows are live"
    expect((await runShim(env, ['ping', '-p', b])).code).toBe(0); // each folder still addresses the window
    fs.rmSync(a, { recursive: true, force: true });
    fs.rmSync(b, { recursive: true, force: true });
  });

  test('a large Problems list arrives whole through the pipe (the CLI must not exit before stdout drains)', async () => {
    const ws = mkFolder();
    await startWindow({ sessionId: 'win-big', folders: [ws], bigDiagnostics: 4000 });
    const { code, stdout } = await runShim({ XDG_RUNTIME_DIR: runtime }, ['diagnostics', '-p', ws]);
    expect(code).toBe(0);
    expect(stdout.length).toBeGreaterThan(600 * 1024);
    expect(JSON.parse(stdout).diagnostics[0].items.length).toBe(4000);
    fs.rmSync(ws, { recursive: true, force: true });
  });

  test('--arg values reach an allowed command through the shim', async () => {
    const ws = mkFolder();
    const opts = { sessionId: 'win-args', folders: [ws] };
    await startWindow(opts);
    const { code } = await runShim({ XDG_RUNTIME_DIR: runtime }, ['workbench.actions.view.problems', '--arg', '1', '--arg', '"x"', '-p', ws]);
    expect(code).toBe(0);
    expect(opts.calls).toEqual([['workbench.actions.view.problems', [1, 'x']]]);
    fs.rmSync(ws, { recursive: true, force: true });
  });

  test('a --arg that is not JSON is a usage error, and arguments for hypercanvas.* are refused (exit 3)', async () => {
    const ws = mkFolder();
    const opts = { sessionId: 'win-args2', folders: [ws] };
    await startWindow(opts);
    const env = { XDG_RUNTIME_DIR: runtime };
    const bad = await runShim(env, ['workbench.actions.view.problems', '--arg', '{nope', '-p', ws]);
    expect(bad.code).toBe(1);
    expect(bad.stderr).toContain('--arg');
    const refused = await runShim(env, ['hypercanvas.startDevServer', '--arg', '1', '-p', ws]);
    expect(refused.code).toBe(3);
    expect(refused.stderr).toContain('arguments');
    expect(opts.calls).toBeUndefined();
    fs.rmSync(ws, { recursive: true, force: true });
  });

  test('inherited Object.prototype names are refused like any unknown command, not "parse error"', async () => {
    const ws = mkFolder();
    await startWindow({ sessionId: 'win-proto', folders: [ws] });
    for (const name of ['constructor', 'toString', 'hasOwnProperty', '__proto__']) {
      const { code, stderr } = await runShim({ XDG_RUNTIME_DIR: runtime }, [name, '-p', ws]);
      expect({ name, code }).toEqual({ name, code: 3 });
      expect(stderr).toContain('allow-list');
    }
    fs.rmSync(ws, { recursive: true, force: true });
  });

  test('a busy window (socket accepts, never answers) is exit 5, never "no window" and never typed around', async () => {
    const ws = mkFolder();
    await silentSocket(ws, process.ppid);
    const { code, stderr } = await runShim({ XDG_RUNTIME_DIR: runtime }, ['workbench.action.reloadWindow', '-p', ws]);
    expect(code).toBe(5);
    expect(stderr).toContain('did not answer');
    expect(stderr).toContain('retry');
    fs.rmSync(ws, { recursive: true, force: true });
  });

  test('one live window plus one busy: a state-changing command without -p is refused (exit 2), a probe goes on with a warning', async () => {
    const live = mkFolder();
    const busy = mkFolder();
    const opts = { sessionId: 'win-live', folders: [live] };
    await startWindow(opts);
    await silentSocket(busy, process.ppid);
    const env = { XDG_RUNTIME_DIR: runtime };
    const reload = await runShim(env, ['workbench.action.reloadWindow']);
    expect(reload.code).toBe(2);
    expect(reload.stderr).toContain('did not answer');
    expect(opts.executed).toBeUndefined(); // the live window was NOT reloaded behind the busy one's back
    const ping = await runShim(env, ['ping']);
    expect(ping.code).toBe(0);
    expect(ping.stderr).toContain('did not answer');
    expect((await runShim(env, ['workbench.action.reloadWindow', '-p', live])).code).toBe(0); // -p names the target
    fs.rmSync(live, { recursive: true, force: true });
    fs.rmSync(busy, { recursive: true, force: true });
  });

  test('--timeout bounds the wait for a slow command and says it may still be running', async () => {
    const ws = mkFolder();
    const opts = { sessionId: 'win-slow', folders: [ws], execDelayMs: 700 };
    await startWindow(opts);
    const env = { XDG_RUNTIME_DIR: runtime };
    const impatient = await runShim(env, ['workbench.actions.view.problems', '-p', ws, '--timeout', '0.2']);
    expect(impatient.code).toBe(1);
    expect(impatient.stderr).toContain('still running');
    const patient = await runShim(env, ['workbench.actions.view.problems', '-p', ws, '--timeout', '5']);
    expect(patient.code).toBe(0);
    expect((await runShim(env, ['ping', '--timeout', 'soon'])).code).toBe(1);
    fs.rmSync(ws, { recursive: true, force: true });
  });

  test('the ambiguity message shows every folder of a multi-root window, and tells you to close one of two same-folder windows', async () => {
    const a = mkFolder();
    const b = mkFolder();
    const c = mkFolder();
    await startWindow({ sessionId: 'win-multi', folders: [a, b] });
    await startWindow({ sessionId: 'win-single', folders: [c] });
    const env = { XDG_RUNTIME_DIR: runtime };
    const none = await runShim(env, ['ping']);
    expect(none.code).toBe(2);
    for (const folder of [a, b, c]) expect(none.stderr).toContain(folder);
    // the same folder open twice cannot be told apart by -p: closing one is the only way out
    await startWindow({ sessionId: 'win-dup', folders: [c], pid: process.ppid });
    const dup = await runShim(env, ['ping', '-p', c]);
    expect(dup.code).toBe(2);
    expect(dup.stderr).toContain('close');
    for (const f of [a, b, c]) fs.rmSync(f, { recursive: true, force: true });
  });

  test('--timeout must be a finite number of seconds Node can wait for (not a 1 ms timer in disguise)', async () => {
    const env = { XDG_RUNTIME_DIR: runtime };
    for (const bad of ['Infinity', '1e309', '2147484', '0', '-3']) {
      const res = await runShim(env, ['ping', '--timeout', bad]);
      expect({ bad, code: res.code }).toEqual({ bad, code: 1 });
      expect(res.stderr).toContain('--timeout');
    }
  });

  test('a command off the allow-list is refused (exit 3) even before any window is looked for', async () => {
    const env = { XDG_RUNTIME_DIR: runtime };
    const refused = await runShim(env, ['git.commit', '-p', '/nowhere/at/all']);
    expect(refused.code).toBe(3);
    expect(refused.stderr).toContain('allow-list');
    // an allowed command with no window is still "no socket"
    expect((await runShim(env, ['workbench.action.reloadWindow', '-p', '/nowhere/at/all'])).code).toBe(4);
  });

  test('a -p inside an open workspace folder says which folder to pass; no -p with no window says so plainly', async () => {
    const ws = mkFolder();
    fs.mkdirSync(path.join(ws, 'src', 'sub'), { recursive: true });
    await startWindow({ sessionId: 'win-parent', folders: [ws] });
    const env = { XDG_RUNTIME_DIR: runtime };
    const inside = await runShim(env, ['info', '-p', path.join(ws, 'src', 'sub')]);
    expect(inside.code).toBe(4);
    expect(inside.stderr).toContain('inside');
    expect(inside.stderr).toContain('-p ' + ws);
    fs.rmSync(ws, { recursive: true, force: true });
    for (const s of servers.splice(0)) await s.stop();
    const none = await runShim(env, ['ping']);
    expect(none.code).toBe(4);
    expect(none.stderr).toContain('no VS Code window');
    expect(none.stderr).not.toContain('open that folder');
  });

  test('with -p, a busy second window on the SAME folder makes a state-changing command ambiguous (exit 2); a probe goes on', async () => {
    const ws = mkFolder();
    const opts = { sessionId: 'win-one', folders: [ws] };
    await startWindow(opts);
    await silentSocket(ws, process.ppid); // another window with the same folder, its extension host busy
    const env = { XDG_RUNTIME_DIR: runtime };
    const reload = await runShim(env, ['workbench.action.reloadWindow', '-p', ws]);
    expect(reload.code).toBe(2);
    expect(reload.stderr).toContain('did not answer');
    expect(opts.executed).toBeUndefined(); // the answering window was NOT reloaded behind the busy one's back
    const ping = await runShim(env, ['ping', '-p', ws]);
    expect(ping.code).toBe(0);
    expect(ping.stderr).toContain('did not answer');
  });

  test('arguments for a hypercanvas.* command are refused by the CLI itself (exit 3), before any window is asked', async () => {
    const refused = await runShim({ XDG_RUNTIME_DIR: runtime }, ['hypercanvas.startDevServer', '--arg', '1', '-p', '/nowhere/at/all']);
    expect(refused.code).toBe(3);
    expect(refused.stderr).toContain('arguments');
  });

  test('an unsafe socket directory is never read or cleaned through, and the exit 4 message says it was ignored', async () => {
    const elsewhere = fs.mkdtempSync(path.join(os.tmpdir(), 'vscmd-elsewhere-'));
    const bait = path.join(elsewhere, socketName('/some/folder', 2147483646)); // shaped like a dead socket
    fs.writeFileSync(bait, '');
    fs.symlinkSync(elsewhere, path.join(runtime, 'vscmd'));
    try {
      const res = await runShim({ XDG_RUNTIME_DIR: runtime }, ['info', '-p', '/some/folder']);
      expect(res.code).toBe(4);
      expect(res.stderr).toContain('ignored');
      expect(res.stderr).toContain(path.join(runtime, 'vscmd'));
      expect(fs.existsSync(bait)).toBe(true);
    } finally {
      fs.rmSync(elsewhere, { recursive: true, force: true });
    }
  });

  describe('the legacy macOS fallback (platform and driver injected: nothing is typed anywhere)', () => {
    let driver;
    let log;
    beforeEach(() => {
      const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'vscmd-mac-'));
      folders.push(dir);
      driver = path.join(dir, 'fake-driver');
      log = path.join(dir, 'calls.log');
      fs.writeFileSync(driver, '#!/bin/sh\nprintf \'%s\\n\' "$*" >> "' + log + '"\nexit 7\n', { mode: 0o755 });
    });
    const mac = () => ({ XDG_RUNTIME_DIR: runtime, VSCMD_PLATFORM: 'darwin', VSCMD_MAC_FALLBACK: driver });
    const called = () => (fs.existsSync(log) ? fs.readFileSync(log, 'utf8').trim().split('\n') : []);

    test('with no companion socket at all, an allowed command goes to the driver (its exit code is its own) after a warning', async () => {
      const { code, stderr } = await runShim(mac(), ['workbench.action.reloadWindow', '-p', '/some/project']);
      expect(code).toBe(7);
      expect(stderr).toContain('legacy osascript');
      expect(called()).toEqual(['workbench.action.reloadWindow -p /some/project']);
    });

    test('a probe, an off-list command and --arg never reach the driver', async () => {
      expect((await runShim(mac(), ['ping'])).code).toBe(4);
      expect((await runShim(mac(), ['git.commit'])).code).toBe(3);
      const withArg = await runShim(mac(), ['workbench.action.reloadWindow', '--arg', '1']);
      expect(withArg.code).toBe(1);
      expect(withArg.stderr).toContain('--arg');
      expect(called()).toEqual([]);
    });

    test('any socket anywhere (a live window of ANOTHER folder, or a busy one) rules the driver out', async () => {
      const other = mkFolder();
      await startWindow({ sessionId: 'win-other', folders: [other] });
      const missing = await runShim(mac(), ['workbench.action.reloadWindow', '-p', '/some/project']);
      expect(missing.code).toBe(4);
      const busy = mkFolder();
      await silentSocket(busy, process.ppid);
      const silent = await runShim(mac(), ['workbench.action.reloadWindow', '-p', busy]);
      expect(silent.code).toBe(5);
      expect(called()).toEqual([]);
    });
  });

  test('usage errors exit 1', async () => {
    const { code } = await runShim({ XDG_RUNTIME_DIR: runtime }, []);
    expect(code).toBe(1);
    const flag = await runShim({ XDG_RUNTIME_DIR: runtime }, ['ping', '--bogus']);
    expect(flag.code).toBe(1);
  });
});
