#!/usr/bin/env python3
"""Exercise zle and concurrent real interactive zsh history in isolated PTYs."""
import os
import pathlib
import pty
import select
import subprocess
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
PROMPT = "__HYPER_SHELL_TEST__ "

class Shell:
    def __init__(self, home):
        self.master, slave = pty.openpty()
        env = {**os.environ, "HOME": str(home), "ZDOTDIR": str(home),
               "HISTFILE": str(home / "history"), "TERM": "xterm"}
        self.proc = subprocess.Popen(["zsh", "-fi"], stdin=slave, stdout=slave,
                                     stderr=slave, env=env, start_new_session=True)
        os.close(slave)
        self.send(f"PS1='{PROMPT}'; RPS1=''; source '{ROOT / 'keybindings.zsh'}'; "
                  f"source '{ROOT / 'history.zsh'}'; _files_bind_history_arrows; "
                  "print -r -- __HYPER_INITIALIZED__\n")
        self.read_until(b"\r\n__HYPER_INITIALIZED__\r\n")

    def send(self, text):
        os.write(self.master, text.encode())

    def read_until(self, needle):
        output = b""
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            ready, _, _ = select.select([self.master], [], [], max(0, deadline-time.monotonic()))
            if not ready:
                break
            output += os.read(self.master, 65536)
            if needle in output:
                # Drain the current prompt as well, so later commands cannot
                # accidentally match a prior command's output.
                while select.select([self.master], [], [], 0.025)[0]:
                    output += os.read(self.master, 65536)
                return output
        raise AssertionError(f"synthetic PTY missing {needle!r}: {output!r}")

    def command(self, cmd, result):
        self.send(cmd + "\n")
        self.read_until(b"\r\n" + result.encode() + b"\r\n")

    def close(self):
        if self.proc.poll() is None:
            self.send("exit\n")
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        os.close(self.master)

class RealHistory(unittest.TestCase):
    def test_two_cursor_protocols_and_parallel_sessions(self):
        with tempfile.TemporaryDirectory() as temp:
            home = pathlib.Path(temp)
            a, b = Shell(home), Shell(home)
            try:
                a.command("print -r -- HYPER_PROBE_FIRST", "HYPER_PROBE_FIRST")
                a.command("print -r -- HYPER_PROBE_OTHER", "HYPER_PROBE_OTHER")
                # Prefix matching must work with both CSI and SS3 arrows.
                for sequence in ("\x1b[A", "\x1bOA"):
                    a.send("print -r -- HYPER_PROBE_F" + sequence + "\n")
                    a.read_until(b"\r\nHYPER_PROBE_FIRST\r\n")
                for i in range(20):
                    # Send to two active zsh processes before waiting for either.
                    for shell, label in ((a, "A"), (b, "B")):
                        shell.send(f"print -r -- HYPER_CONCURRENT_{label}_{i:02}\n")
                    for shell, label in ((a, "A"), (b, "B")):
                        shell.read_until(f"\r\nHYPER_CONCURRENT_{label}_{i:02}\r\n".encode())
            finally:
                a.close()
                b.close()
            saved = (home / "history").read_text()
            for label in ("A", "B"):
                for i in range(20):
                    self.assertEqual(saved.count(f";print -r -- HYPER_CONCURRENT_{label}_{i:02}\n"), 1)

if __name__ == "__main__":
    unittest.main()

