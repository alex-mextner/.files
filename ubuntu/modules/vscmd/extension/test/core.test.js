// Pure unit tests of the vscmd core: allow-list, socket naming, exit-code mapping, JSON-RPC shape.
// No vscode, no network, no real sockets. Run: bun test --isolate test/core.test.js
const {
  isCommandAllowed,
  allowsArgs,
  ALLOWED_EXACT,
  ALLOWED_PREFIXES,
  REPLY_FIRST,
  socketName,
  socketPrefix,
  parseSocketName,
  socketDir,
  candidateSocketDirs,
  isSafeSocketDir,
  exitCodeFor,
  makeRequest,
  parseRequest,
  makeResult,
  makeError,
} = require('../src/core');

describe('allow-list', () => {
  test('window and host reload commands are allowed', () => {
    expect(isCommandAllowed('workbench.action.reloadWindow')).toBe(true);
    expect(isCommandAllowed('workbench.action.restartExtensionHost')).toBe(true);
    expect(isCommandAllowed('workbench.action.webview.reloadWebviewAction')).toBe(true);
    expect(isCommandAllowed('developer.reloadWebviews')).toBe(true);
  });

  test('read-only workbench commands are allowed', () => {
    expect(isCommandAllowed('workbench.actions.view.problems')).toBe(true);
  });

  test('every HyperIDE command is allowed by prefix', () => {
    expect(isCommandAllowed('hypercanvas.startDevServer')).toBe(true);
    expect(isCommandAllowed('hypercanvas.anything.else')).toBe(true);
  });

  test('anything else is refused', () => {
    expect(isCommandAllowed('workbench.action.files.saveAll')).toBe(false); // writes files
    expect(isCommandAllowed('git.commit')).toBe(false);
    expect(isCommandAllowed('workbench.action.openSettings')).toBe(false);
    expect(isCommandAllowed('workbench.action.reloadWebviews')).toBe(false); // not a VS Code command id
    expect(isCommandAllowed('')).toBe(false);
    expect(isCommandAllowed(null)).toBe(false);
    expect(isCommandAllowed('hypercanvasX.foo')).toBe(false); // prefix is not a substring match
    expect(isCommandAllowed('Hypercanvas.foo')).toBe(false); // case-sensitive
  });

  test('host-killing commands reply before executing', () => {
    expect(REPLY_FIRST.has('workbench.action.reloadWindow')).toBe(true);
    expect(REPLY_FIRST.has('workbench.action.restartExtensionHost')).toBe(true);
    // webview reloads leave the extension host alive: they are awaited, so a failure is reported to the caller
    expect(REPLY_FIRST.has('workbench.action.webview.reloadWebviewAction')).toBe(false);
    expect(REPLY_FIRST.has('developer.reloadWebviews')).toBe(false);
    // a command that cannot kill the answering host is awaited normally
    expect(REPLY_FIRST.has('workbench.actions.view.problems')).toBe(false);
    expect(REPLY_FIRST.has('hypercanvas.startDevServer')).toBe(false);
  });

  test('the allow-list is exactly the documented set', () => {
    // guards against accidental widening: nothing generic like "workbench.*" may sneak in
    for (const id of ALLOWED_EXACT) expect(id.startsWith('workbench.') || id.startsWith('developer.')).toBe(true);
    expect([...ALLOWED_PREFIXES].sort()).toEqual(['hypercanvas.']);
  });
});

describe('socket naming', () => {
  // One socket per window PROCESS (the extension host pid is part of the name): a reload or a second
  // window on the same folder never fights over a path, and a dead pid proves a socket stale.
  test('names are <16 hex of the folder hash>.<pid>.sock and stable', () => {
    const name = socketName('/home/ultra/work/proj', 4242);
    expect(name).toMatch(/^[0-9a-f]{16}\.4242\.sock$/);
    expect(socketName('/home/ultra/work/proj', 4242)).toBe(name);
    expect(socketName('/home/ultra/work/proj2', 4242)).not.toBe(name);
    expect(socketName('/home/ultra/work/proj', 4243)).not.toBe(name);
  });

  test('the folder part is addressable without knowing the pid', () => {
    expect(socketPrefix('/home/ultra/work/proj')).toBe(socketName('/home/ultra/work/proj', 1).split('.')[0] + '.');
    expect(socketName('/p', 77).startsWith(socketPrefix('/p'))).toBe(true);
    expect(socketName('/pp', 77).startsWith(socketPrefix('/p'))).toBe(false);
  });

  test('parseSocketName recovers the pid and rejects anything else', () => {
    expect(parseSocketName(socketName('/p', 99))).toEqual({ hash: expect.stringMatching(/^[0-9a-f]{16}$/), pid: 99 });
    expect(parseSocketName('abc.sock')).toBe(null);
    expect(parseSocketName('0123456789abcdef.notapid.sock')).toBe(null);
    expect(parseSocketName('0123456789abcdef.12.txt')).toBe(null);
    expect(parseSocketName('vscode-1234-main.sock')).toBe(null);
  });

  test('the sockets directory follows XDG_RUNTIME_DIR with a per-uid fallback', () => {
    expect(socketDir({ XDG_RUNTIME_DIR: '/run/user/1000' }, 1000)).toBe('/run/user/1000/vscmd');
    expect(socketDir({}, 1001)).toBe('/tmp/vscmd-1001');
    expect(socketDir({ XDG_RUNTIME_DIR: '' }, 1000)).toBe('/tmp/vscmd-1000');
  });
});

describe('exit codes', () => {
  test('a refused command maps to exit 3', () => {
    expect(exitCodeFor({ code: 4000, data: { exitCode: 3 } })).toBe(3);
  });
  test('anything else maps to 1', () => {
    expect(exitCodeFor({ code: -32601 })).toBe(1);
    expect(exitCodeFor({ code: 5000, data: { exitCode: 9 } })).toBe(1);
    expect(exitCodeFor({})).toBe(1);
  });
});

describe('JSON-RPC framing', () => {
  test('requests carry an id, a method and params', () => {
    expect(makeRequest(7, 'runCommand', { commandId: 'x' })).toEqual({
      jsonrpc: '2.0',
      id: 7,
      method: 'runCommand',
      params: { commandId: 'x' },
    });
  });

  test('parseRequest accepts a valid request and rejects junk', () => {
    expect(parseRequest(JSON.stringify(makeRequest(1, 'ping', {}))).method).toBe('ping');
    expect(parseRequest('not json')).toBe(null);
    expect(parseRequest(JSON.stringify({ jsonrpc: '2.0', method: 'ping' }))).toBe(null); // no id: not a request
  });

  test('responses keep the id and are result or error, never both', () => {
    const ok = makeResult(3, { pong: true });
    expect(ok).toEqual({ jsonrpc: '2.0', id: 3, result: { pong: true } });
    const err = makeError(3, 4000, 'refused', { exitCode: 3 });
    expect(err.error.code).toBe(4000);
    expect(err.error.data.exitCode).toBe(3);
    expect(err.result).toBeUndefined();
  });
});

describe('socket directory candidates', () => {
  // The extension (inside VS Code) and the CLI (in an agent shell) must find each other even when the
  // shell has no XDG_RUNTIME_DIR (cron, a bare unit) but VS Code had one. An explicit XDG_RUNTIME_DIR is
  // exclusive: a private one (a test, a sandbox) must never reach into the user's real windows.
  test('an explicit XDG_RUNTIME_DIR is the only candidate', () => {
    expect(candidateSocketDirs({ XDG_RUNTIME_DIR: '/x' }, 1000)).toEqual(['/x/vscmd']);
    expect(candidateSocketDirs({ XDG_RUNTIME_DIR: '/run/user/1000' }, 1000)).toEqual(['/run/user/1000/vscmd']);
  });
  test('without one, the /tmp fallback and the systemd per-user dir are tried', () => {
    expect(candidateSocketDirs({}, 1000)).toEqual(['/tmp/vscmd-1000', '/run/user/1000/vscmd']);
    expect(candidateSocketDirs({ XDG_RUNTIME_DIR: '' }, 1000)).toEqual(['/tmp/vscmd-1000', '/run/user/1000/vscmd']);
  });
});

describe('socket directory safety', () => {
  const dirStat = (over) => ({ isDirectory: () => true, isSymbolicLink: () => false, uid: 1000, mode: 0o40700, ...over });
  test('a private directory owned by us is safe', () => {
    expect(isSafeSocketDir(dirStat({}), 1000)).toBe(true);
  });
  test('another owner, a symlink, a non-directory or group/world access is unsafe', () => {
    expect(isSafeSocketDir(dirStat({ uid: 0 }), 1000)).toBe(false);
    expect(isSafeSocketDir(dirStat({ isSymbolicLink: () => true }), 1000)).toBe(false);
    expect(isSafeSocketDir(dirStat({ isDirectory: () => false }), 1000)).toBe(false);
    expect(isSafeSocketDir(dirStat({ mode: 0o40750 }), 1000)).toBe(false);
    expect(isSafeSocketDir(dirStat({ mode: 0o40705 }), 1000)).toBe(false);
  });
});

describe('arguments', () => {
  // The hypercanvas. prefix trusts HyperIDE's whole command surface, present and future: it never gets
  // caller-chosen arguments. Exact-listed workbench commands may take them.
  test('only exact-listed commands accept arguments', () => {
    expect(allowsArgs('workbench.action.reloadWindow')).toBe(true);
    expect(allowsArgs('workbench.actions.view.problems')).toBe(true);
    expect(allowsArgs('hypercanvas.startDevServer')).toBe(false);
    expect(allowsArgs('git.commit')).toBe(false);
    expect(allowsArgs(undefined)).toBe(false);
  });
});
