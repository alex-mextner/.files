"""Run the required offline login DOM contract without silently skipping it."""

# The repository's tests directory intentionally remains a non-package.
# ruff: noqa: INP001
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sys
import tempfile
import time
import traceback
import unittest
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO


class RunLog:
    """Tee bounded diagnostic output and always retain lifecycle notices."""

    def __init__(self, console: TextIO, log: TextIO) -> None:
        """Keep explicit streams and a per-run diagnostic allowance."""
        self.console, self.log = console, log
        self.remaining = 262144
        self.truncated = False

    def notice(self, text: str) -> None:
        """Write short trusted lifecycle notices to both destinations."""
        self.console.write(text)
        self.log.write(text)
        self.flush()

    def write(self, text: str) -> int:
        """Bound fixture diagnostics while preserving the stream interface."""
        kept = text[: self.remaining]
        self.remaining -= len(kept)
        if kept:
            self.notice(kept)
        if len(kept) < len(text) and not self.truncated:
            self.truncated = True
            self.notice("\nDiagnostic output truncated at 262144 characters.\n")
        return len(text)

    def flush(self) -> None:
        """Make progress immediately visible in the terminal and private log."""
        self.console.flush()
        self.log.flush()


def run_tests(stream: RunLog) -> int:
    """Require pinned local dependencies and execute the explicit fixture set."""
    directory = Path(__file__).resolve().parent
    configured = os.environ.get("RUTRACKER_JSDOM_PATH")
    jsdom = (
        Path(configured) if configured else directory / "browser-dom/node_modules/jsdom"
    )
    manifest = jsdom / "package.json"
    if not shutil.which("node") or not manifest.is_file():
        stream.write(
            "Node and jsdom26.1.0 are required. Run: "
            "npm ci --prefix tests/browser-dom --ignore-scripts --no-audit --no-fund\n",
        )
        return 2
    if json.loads(manifest.read_text())["version"] != "26.1.0":
        stream.write("The offline DOM contract requires jsdom26.1.0\n")
        return 2
    os.environ["RUTRACKER_JSDOM_PATH"] = str(jsdom.resolve())
    suite = unittest.TestSuite()
    files = [directory / "test_pc_login_dom.py"]
    producer = directory / "test_pc_login_producer.py"
    if producer.is_file():
        files.append(producer)
    for path in files:
        spec = importlib.util.spec_from_file_location(path.stem, path)
        if spec is None or spec.loader is None:
            message = f"Cannot load required fixture {path.name}"
            raise RuntimeError(message)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        suite.addTests(unittest.defaultTestLoader.loadTestsFromModule(module))
    if not suite.countTestCases():
        stream.write("No required offline login tests were collected\n")
        return 2
    result = unittest.TextTestRunner(verbosity=2, stream=stream).run(suite)
    if result.skipped:
        stream.write("Required offline login tests must not skip\n")
        return 1
    return 0 if result.wasSuccessful() else 1


def main() -> int:
    """Initialize a private log before dependency checks and preserve real failure."""
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    descriptor, path = tempfile.mkstemp(
        prefix=f"ub187-pc-login-dom-{stamp}-",
        suffix=".log",
        dir="/tmp",
    )
    started, result = time.monotonic(), 1
    with os.fdopen(descriptor, "w", encoding="utf-8") as log:
        os.fchmod(log.fileno(), 0o600)
        stream = RunLog(sys.stderr, log)
        stream.notice(f"{stamp} stage=start log={path}\n")
        try:
            result = run_tests(stream)
        finally:
            failure = sys.exc_info()
            if failure[0] is not None:
                traceback.print_exception(*failure, file=stream)
            elapsed = time.monotonic() - started
            ended = datetime.now(UTC).isoformat()
            stream.notice(
                f"{ended} stage=finished result={result} "
                f"elapsed={elapsed:.3f}s log={path}\n",
            )

    return result


if __name__ == "__main__":
    raise SystemExit(main())
