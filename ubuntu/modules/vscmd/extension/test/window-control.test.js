// The WindowControl port over a fake vscode API: allow-list refusal, command execution, reply-first
// scheduling, diagnostics shaping and the HyperIDE output-channel dump. No sockets, no VS Code.
// Run: bun test --isolate test/window-control.test.js
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { createWindowControl, WindowControlError } = require('../src/window-control');

function fakeVscode(opts = {}) {
  const executed = [];
  return {
    executed,
    vscode: {
      env: { sessionId: opts.sessionId || 'sess-1', appRoot: '/opt/code/resources/app' },
      version: '1.124.2',
      commands: {
        executeCommand: async (id, ...args) => {
          executed.push({ id, args });
          if (opts.execError) throw new Error(opts.execError);
          return opts.execResult === undefined ? 'ok' : opts.execResult;
        },
      },
      workspace: { workspaceFolders: (opts.folders || []).map((f) => ({ uri: { fsPath: f } })), isTrusted: !opts.untrusted },
      languages: {
        // the real API: no argument -> [uri, Diagnostic[]] pairs; one resource -> the bare Diagnostic[]
        getDiagnostics: (uri) => {
          if (opts.diagCalls) opts.diagCalls.push(uri);
          const items = [
            { range: { start: { line: 0, character: 1 }, end: { line: 0, character: 2 } }, severity: 0, message: 'unexpected any', source: 'eslint', code: 12 },
            { range: { start: { line: 4, character: 0 }, end: { line: 4, character: 3 } }, severity: 1, message: 'no source or code' },
          ];
          return uri ? items : [[{ fsPath: '/w/src/a.ts' }, items]];
        },
      },
      extensions: { getExtension: (id) => (id === 'hyperide.hypercanvas-preview' && !opts.noHyperide ? { packageJSON: { version: '0.1.84' } } : undefined) },
      Uri: { file: (p) => ({ fsPath: p, scheme: 'file' }) },
    },
  };
}

describe('WindowControl port', () => {
  let root;
  let exthost; // <logs>/window1/exthost
  let context;
  beforeEach(() => {
    root = fs.mkdtempSync(path.join(os.tmpdir(), 'vscmd-wc-')); // stands for <logs>/<session>
    exthost = path.join(root, 'window1', 'exthost');
    fs.mkdirSync(exthost, { recursive: true });
    // VS Code gives an extension a log dir NAMED BY ITS ID inside the exthost logs dir
    context = { logUri: { fsPath: path.join(exthost, 'hyperide.window-control') } };
  });
  afterEach(() => fs.rmSync(root, { recursive: true, force: true }));

  const make = (opts = {}, extra = {}) => {
    const fake = fakeVscode(opts);
    const scheduled = [];
    const control = createWindowControl({ vscode: fake.vscode, context, schedule: (fn, ms) => scheduled.push({ fn, ms }), hostStartedAt: 0, ...extra });
    return { ...fake, control, scheduled };
  };

  test('ping answers', () => {
    expect(make().control.ping()).toEqual({ pong: true });
  });

  test('info reports the window, its extension host and the exthost logs dir', () => {
    const { control } = make({ folders: ['/w'], sessionId: 'win-A' });
    expect(control.info()).toEqual({
      windowId: path.basename(root) + '/window1',
      workspaceFolders: ['/w'],
      pid: process.pid,
      vscodeVersion: '1.124.2',
      appRoot: '/opt/code/resources/app',
      hyperideVersion: '0.1.84',
      logsDir: exthost,
    });
  });

  // vscode.env.sessionId is the constant "someValue.sessionId" when telemetry is off (seen on the pinned
  // VS Code), so it cannot name a window; the window's own log directory can, and a reload keeps it.
  test('the window id comes from the window log directory, not from env.sessionId', () => {
    expect(make({ sessionId: 'someValue.sessionId' }).control.info().windowId).toBe(path.basename(root) + '/window1');
  });

  test('without the VS Code log layout the window id falls back to env.sessionId', () => {
    const fake = fakeVscode({ sessionId: 'win-fallback' });
    const control = createWindowControl({ vscode: fake.vscode, context: { logUri: { fsPath: path.join(root, 'flat', 'hyperide.window-control') } } });
    expect(control.info().windowId).toBe('win-fallback');
  });

  test('info says null for HyperIDE when it is not installed', () => {
    expect(make({ noHyperide: true }).control.info().hyperideVersion).toBe(null);
  });

  test('getDiagnostics shapes ranges, severity, source and code', () => {
    const { control } = make();
    const { diagnostics } = control.getDiagnostics();
    expect(diagnostics).toEqual([
      {
        uri: '/w/src/a.ts',
        items: [
          { range: '0:1-0:2', severity: 0, message: 'unexpected any', source: 'eslint', code: '12' },
          { range: '4:0-4:3', severity: 1, message: 'no source or code', source: null, code: null },
        ],
      },
    ]);
  });

  test('getDiagnostics(uri) narrows to that file and keeps the same shape', () => {
    const diagCalls = [];
    const narrowed = make({ diagCalls }).control.getDiagnostics('/w/src/a.ts').diagnostics;
    expect(diagCalls).toEqual([{ fsPath: '/w/src/a.ts', scheme: 'file' }]);
    expect(narrowed).toEqual(make().control.getDiagnostics().diagnostics);
    const none = [];
    make({ diagCalls: none }).control.getDiagnostics();
    expect(none).toEqual([undefined]);
  });

  test('a diagnostic code that is a { value, target } object is reported by its value', () => {
    const fake = fakeVscode();
    fake.vscode.languages.getDiagnostics = () => [
      [{ fsPath: '/w/a.ts' }, [{ range: { start: { line: 0, character: 0 }, end: { line: 0, character: 1 } }, severity: 0, message: 'm', code: { value: 'TS2322', target: { fsPath: 'x' } } }]],
    ];
    const control = createWindowControl({ vscode: fake.vscode, context, hostStartedAt: 0 });
    expect(control.getDiagnostics().diagnostics[0].items[0].code).toBe('TS2322');
  });

  describe('HyperIDE output channels from the logs on disk', () => {
    const channel = (dir, n, name, text) => {
      fs.mkdirSync(path.join(exthost, dir), { recursive: true });
      fs.writeFileSync(path.join(exthost, dir, `${n}-${name}.log`), text);
    };

    test('only the newest extension-host session is read, only HyperIDE channels, keyed by channel name', () => {
      channel('output_logging_20261214T215005', 2, 'HyperIDE Dev Server', 'OLD host session');
      channel('output_logging_20261216T125430', 1, 'HyperIDE Diagnostics', 'diag line');
      channel('output_logging_20261216T125430', 2, 'HyperIDE Dev Server', 'vite ready on 5173');
      channel('output_logging_20261216T125430', 3, 'Git', 'not ours');
      const result = make().control.getDiagnostics();
      expect(result.hyperideLogs).toEqual({
        'HyperIDE Diagnostics': 'diag line',
        'HyperIDE Dev Server': 'vite ready on 5173',
      });
      expect(result.hyperideLogsSession).toBe('output_logging_20261216T125430'); // which host's logs these are
    });

    test('a session directory last written before this extension host started is the previous host\'s and is ignored', () => {
      // judged by the directory's mtime (an epoch): a time zone or a DST change in the directory NAME cannot hide the current host
      const at = (dir, when) => fs.utimesSync(path.join(exthost, dir), when, when);
      channel('output_logging_20261216T125430', 2, 'HyperIDE Dev Server', 'previous host');
      at('output_logging_20261216T125430', new Date(2026, 11, 16, 12, 54, 30));
      const hostStartedAt = new Date(2026, 11, 16, 13, 0, 0).getTime(); // the reloaded host started at 13:00:00
      const before = make({}, { hostStartedAt }).control.getDiagnostics();
      expect(before.hyperideLogs).toEqual({});
      expect(before.hyperideLogsSession).toBe(null);
      // an intermediate host that lived and died 3 s before this one started (a quick second reload) is not this host's
      channel('output_logging_20261216T125957', 2, 'HyperIDE Dev Server', 'the host before');
      at('output_logging_20261216T125957', new Date(2026, 11, 16, 12, 59, 57));
      expect(make({}, { hostStartedAt }).control.getDiagnostics().hyperideLogs).toEqual({});
      channel('output_logging_20261216T130012', 2, 'HyperIDE Dev Server', 'this host');
      at('output_logging_20261216T130012', new Date(2026, 11, 16, 13, 0, 12));
      const after = make({}, { hostStartedAt }).control.getDiagnostics();
      expect(after.hyperideLogs).toEqual({ 'HyperIDE Dev Server': 'this host' });
      expect(after.hyperideLogsSession).toBe('output_logging_20261216T130012');
    });

    test('a directory name in another time zone does not hide the current host', () => {
      channel('output_logging_20261216T040012', 2, 'HyperIDE Dev Server', 'named in UTC, written now');
      const hostStartedAt = Date.now() - 60 * 1000;
      expect(make({}, { hostStartedAt }).control.getDiagnostics().hyperideLogs).toEqual({ 'HyperIDE Dev Server': 'named in UTC, written now' });
    });

    test('no logs yet is an empty object, not an error', () => {
      expect(make().control.getDiagnostics().hyperideLogs).toEqual({});
      fs.rmSync(exthost, { recursive: true, force: true });
      expect(make().control.getDiagnostics().hyperideLogs).toEqual({});
    });

    test('a huge log is cut to its tail on a line boundary', () => {
      const lines = Array.from({ length: 20000 }, (_, i) => `line-${i}`);
      channel('output_logging_1', 2, 'HyperIDE Dev Server', lines.join('\n'));
      const tail = make().control.getDiagnostics().hyperideLogs['HyperIDE Dev Server'];
      expect(tail.length).toBeLessThanOrEqual(64 * 1024);
      expect(tail.endsWith('line-19999')).toBe(true);
      expect(tail.startsWith('line-')).toBe(true); // never starts mid-line
    });
  });

  describe('runCommand', () => {
    test('an allowed command runs with its args and returns the result', async () => {
      const { control, executed } = make({ execResult: { n: 1 } });
      expect(await control.runCommand('workbench.actions.view.problems', [1, 'x'])).toEqual({ executed: true, result: { n: 1 } });
      expect(executed).toEqual([{ id: 'workbench.actions.view.problems', args: [1, 'x'] }]);
    });

    test('a hypercanvas.* command runs without arguments but is refused with any (exit 3)', async () => {
      const { control, executed } = make();
      expect(await control.runCommand('hypercanvas.startDevServer')).toEqual({ executed: true, result: 'ok' });
      const err = await control.runCommand('hypercanvas.startDevServer', ['--anything']).catch((e) => e);
      expect(err).toBeInstanceOf(WindowControlError);
      expect(err.exitCode).toBe(3);
      expect(err.message).toContain('arguments');
      expect(executed.length).toBe(1); // only the argument-less call ran
    });

    test('args default to none', async () => {
      const { control, executed } = make();
      await control.runCommand('hypercanvas.x');
      expect(executed[0].args).toEqual([]);
    });

    test('in an untrusted workspace a hypercanvas.* command is refused (exit 3) while reloads still work', async () => {
      const { control, executed, scheduled } = make({ untrusted: true });
      const err = await control.runCommand('hypercanvas.startDevServer').catch((e) => e);
      expect(err).toBeInstanceOf(WindowControlError);
      expect(err.exitCode).toBe(3);
      expect(err.message).toContain('trust');
      expect(executed).toEqual([]);
      expect(await control.runCommand('workbench.action.reloadWindow')).toEqual({ scheduled: true });
      expect(scheduled.length).toBe(1);
    });

    test('a command off the allow-list is refused with exit code 3 and never reaches vscode', async () => {
      const { control, executed } = make();
      const err = await control.runCommand('workbench.action.files.saveAll').catch((e) => e);
      expect(err).toBeInstanceOf(WindowControlError);
      expect(err.exitCode).toBe(3);
      expect(err.message).toContain('workbench.action.files.saveAll');
      expect(executed).toEqual([]);
    });

    test('a failing allowed command is a command error (exit 1), not a refusal', async () => {
      const { control } = make({ execError: "command 'x' not found" });
      const err = await control.runCommand('hypercanvas.nope').catch((e) => e);
      expect(err).toBeInstanceOf(WindowControlError);
      expect(err.exitCode).toBe(1);
      expect(err.message).toContain("command 'x' not found");
    });

    test('a reload is only SCHEDULED: the answer goes out first, the command runs after a flush delay', async () => {
      const { control, executed, scheduled } = make();
      // "scheduled", not "executed": what happens next is visible only as a new extension host pid
      expect(await control.runCommand('workbench.action.reloadWindow')).toEqual({ scheduled: true });
      expect(executed).toEqual([]); // not yet: the reload would kill the host that is answering
      expect(scheduled.length).toBe(1);
      expect(scheduled[0].ms).toBeGreaterThanOrEqual(25);
      scheduled[0].fn();
      await new Promise((r) => setTimeout(r, 0));
      expect(executed).toEqual([{ id: 'workbench.action.reloadWindow', args: [] }]);
    });

    test('a failure of the scheduled reload is swallowed: the caller already has its answer', async () => {
      const { control, scheduled } = make({ execError: 'boom' });
      await control.runCommand('workbench.action.restartExtensionHost');
      expect(() => scheduled[0].fn()).not.toThrow();
      await new Promise((r) => setTimeout(r, 0)); // no unhandled rejection
    });
  });
});
