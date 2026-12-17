// extension.js against a fake `vscode` module: the activation contract (start, log instead of throw, stay inert on
// Windows, stop idempotently). Run: bun test --isolate test/extension.test.js
const { mock, describe, test, expect, beforeEach, afterEach } = require('bun:test');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const net = require('node:net');

const folders = [];
mock.module('vscode', () => ({
  env: { sessionId: 'sess-ext' },
  version: '1.124.2',
  commands: { executeCommand: async () => 'ok' },
  workspace: {
    get workspaceFolders() {
      return folders.map((f) => ({ uri: { fsPath: f } }));
    },
  },
  languages: { getDiagnostics: () => [] },
  extensions: { getExtension: () => undefined },
  Uri: { file: (p) => ({ fsPath: p }) },
}));

const { activate, deactivate } = require('../src/extension');
const { socketDir, socketName } = require('../src/core');

function ping(sockPath) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    const sock = net.connect(sockPath);
    sock.on('error', reject);
    sock.on('data', (c) => chunks.push(c));
    sock.on('end', () => resolve(JSON.parse(Buffer.concat(chunks).toString('utf8'))));
    sock.end(JSON.stringify({ jsonrpc: '2.0', id: 1, method: 'ping', params: {} }));
  });
}

describe('extension activation', () => {
  let runtime;
  let ws;
  let savedXdg;
  let savedError;
  let errors;

  beforeEach(() => {
    runtime = fs.mkdtempSync(path.join(os.tmpdir(), 'vscmd-ext-'));
    ws = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'vscmd-ws-')));
    folders.splice(0, folders.length, ws);
    savedXdg = process.env.XDG_RUNTIME_DIR;
    process.env.XDG_RUNTIME_DIR = runtime;
    savedError = console.error;
    errors = [];
    console.error = (...args) => errors.push(args.join(' '));
  });

  afterEach(async () => {
    await deactivate();
    console.error = savedError;
    if (savedXdg === undefined) delete process.env.XDG_RUNTIME_DIR;
    else process.env.XDG_RUNTIME_DIR = savedXdg;
    fs.rmSync(runtime, { recursive: true, force: true });
    fs.rmSync(ws, { recursive: true, force: true });
  });

  const socketOf = () => path.join(socketDir({ XDG_RUNTIME_DIR: runtime }, process.getuid()), socketName(ws, process.pid));

  test('activate binds the window socket and registers one disposable that stops it', async () => {
    const context = { subscriptions: [], logUri: { fsPath: path.join(runtime, 'logs', 'window1', 'exthost', 'hyperide.window-control') } };
    activate(context);
    expect(context.subscriptions.length).toBe(1);
    for (let i = 0; i < 40 && !fs.existsSync(socketOf()); i++) await new Promise((r) => setTimeout(r, 25));
    expect(await ping(socketOf())).toEqual({ jsonrpc: '2.0', id: 1, result: { pong: true } });
    await context.subscriptions[0].dispose();
    expect(fs.existsSync(socketOf())).toBe(false);
  });

  test('deactivate is idempotent: VS Code calls it AND the subscription disposes', async () => {
    const context = { subscriptions: [], logUri: { fsPath: path.join(runtime, 'logs', 'window1', 'exthost', 'hyperide.window-control') } };
    activate(context);
    await deactivate();
    await deactivate();
    await context.subscriptions[0].dispose();
    expect(errors).toEqual([]);
  });

  test('a socket directory that is not safe is logged, never thrown into the extension host', () => {
    const elsewhere = fs.mkdtempSync(path.join(os.tmpdir(), 'vscmd-elsewhere-'));
    fs.symlinkSync(elsewhere, path.join(runtime, 'vscmd'));
    try {
      const context = { subscriptions: [], logUri: { fsPath: path.join(runtime, 'x') } };
      expect(() => activate(context)).not.toThrow();
      expect(context.subscriptions).toEqual([]);
      expect(errors.join('\n')).toContain('[window-control] not started: unsafe socket directory');
      expect(fs.readdirSync(elsewhere)).toEqual([]);
    } finally {
      fs.rmSync(elsewhere, { recursive: true, force: true });
    }
  });

  test('on Windows it stays inert (sockets and getuid are POSIX)', () => {
    const real = Object.getOwnPropertyDescriptor(process, 'platform');
    Object.defineProperty(process, 'platform', { value: 'win32' });
    try {
      const context = { subscriptions: [], logUri: { fsPath: path.join(runtime, 'x') } };
      activate(context);
      expect(context.subscriptions).toEqual([]);
      expect(fs.existsSync(path.join(runtime, 'vscmd'))).toBe(false);
    } finally {
      Object.defineProperty(process, 'platform', real);
    }
  });
});
