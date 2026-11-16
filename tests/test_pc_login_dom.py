"""Run actual login scripts in pinned, network-free synthetic DOM fixtures."""

# Preserve standalone discovery and concrete stdlib unittest assertions.
# ruff: noqa: INP001, PT009, PT027
from __future__ import annotations

import copy
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import unittest
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
LOGIN_URL = "https://rutracker.org/forum/login.php"
FORUM_URL = "https://rutracker.org/forum/index.php"
USERNAME = "FixtureUser"
PASSWORD = "synthetic-test-password"  # noqa: S105 - synthetic DOM input, never an account credential.
FORM = """<!doctype html><title>Fixture login</title><form>
<input name="login_username"><input name="login_password" type="password">
<button type="submit">Log in</button></form>"""
MARKER = """<!doctype html><title>Fixture forum</title>
<span id="logged-in-username">FixtureUser</span><img onclick="return false">"""
LEGACY = """<!doctype html><title>Fixture forum</title>
<a href="login.php?logout=1">Log out</a>"""
NODE_DOM = r"""
const fs = require('node:fs');
const { JSDOM, VirtualConsole } = require(process.env.RUTRACKER_JSDOM_PATH);
const data = JSON.parse(fs.readFileSync(0, 'utf8'));
const dom = new JSDOM(data.html, {
  url: data.url, runScripts: 'outside-only', virtualConsole: new VirtualConsole()
});
const window = dom.window;
const events = [];
const clicks = [];
let submitted = 0;
window.fetch = () => { throw new Error('fixture network forbidden'); };
window.XMLHttpRequest = function () { throw new Error('fixture network forbidden'); };
for (const type of ['input', 'change']) {
  window.document.addEventListener(type, event => {
    events.push({ type, name: event.target.name, value: event.target.value });
  });
}
window.document.addEventListener('click', event => {
  clicks.push({ id: event.target.id, form: event.target.form?.id });
});
window.document.addEventListener('submit', event => {
  event.preventDefault();
  submitted += 1;
});
window.HTMLFormElement.prototype.submit = function () { submitted += 1; };
const result = window.eval(data.script);
const inputs = Object.fromEntries([...window.document.querySelectorAll('input')]
  .map(input => [input.name, input.value]));
process.stdout.write(JSON.stringify({ result, inputs, events, clicks, submitted }));
window.close();
"""


@lru_cache(maxsize=256)
def evaluate_dom(
    script: str,
    html: str,
    url: str,
    node: str,
    jsdom: str,
) -> dict[str, Any]:
    """Evaluate cached fixture HTML without fetching resources or starting a browser."""
    environment = {**os.environ, "RUTRACKER_JSDOM_PATH": jsdom}
    try:
        result = subprocess.run(  # noqa: S603 - fixed Node source; inputs travel only on stdin.
            [node, "-e", NODE_DOM],
            input=json.dumps({"script": script, "html": html, "url": url}),
            text=True,
            capture_output=True,
            check=True,
            timeout=10,
            env=environment,
        )
    except subprocess.TimeoutExpired as error:
        message = "synthetic DOM runtime timed out"
        raise AssertionError(message) from error
    return json.loads(result.stdout)


@dataclass(frozen=True)
class Page:
    """An explicit synthetic document or a failed evaluation response."""

    html: str
    url: str = LOGIN_URL
    elapsed: float = 0
    failed: bool = False
    timed_out: bool = False


DEFAULT_LOGIN_PAGE = Page(FORM)
DEFAULT_LOGIN_EVIDENCE = (Page(MARKER, url=FORUM_URL),)


class Clock:
    """Advance producer deadlines without real sleeps."""

    def __init__(self) -> None:
        """Initialize isolated clock and browser state."""
        self.now = 1000.0

    def monotonic(self) -> float:
        """Return only fixture time."""
        return self.now

    def sleep(self, seconds: float) -> None:
        """Make polling advance deterministically."""
        self.now += seconds


class Browser:
    """Model agent-browser transport while executing every supplied DOM script."""

    def __init__(
        self,
        test: LoginDomTests,
        initial: Page,
        states: tuple[Page, ...],
        clock: Clock,
    ) -> None:
        """Initialize isolated clock and browser state."""
        self.test, self.initial, self.states, self.clock = test, initial, states, clock
        self.calls: list[list[str]] = []
        self.evaluations: list[dict[str, Any]] = []
        self.eval_index = 0
        self.cookie_reads = 0
        self.cookies_fail = False
        self.reenter = False
        self.reentered = False
        self.nested: dict[str, Any] | None = None
        self.status_evaluations = 0
        self.timed_out_evaluations: list[float] = []

    @staticmethod
    def reply(
        data: object,
        *,
        failed: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        """Use the real agent-browser JSON envelope without real session data."""
        return subprocess.CompletedProcess(
            ["fixture-agent-browser"],
            int(failed),
            json.dumps(data),
            "",
        )

    def open(self) -> subprocess.CompletedProcess[str]:
        """Exercise a second valid login inside the first one's browser call."""
        if self.reenter and not self.reentered:
            self.reentered = True
            self.nested = self.test.producer.rutracker_browser_login(self.test.payload)
        self.eval_index = 0
        return self.reply({"ok": True})

    def evaluate(
        self,
        script: str | None,
        timeout: float,
    ) -> subprocess.CompletedProcess[str]:
        """Evaluate submission and status scripts against the chosen actual DOM."""
        self.test.assertIsInstance(script, str)
        if self.eval_index == 0:
            page = self.initial
        else:
            page = self.states[min(self.eval_index - 1, len(self.states) - 1)]
            self.status_evaluations += 1
        self.eval_index += 1
        if page.timed_out:
            self.clock.sleep(timeout)
            self.timed_out_evaluations.append(timeout)
            raise subprocess.TimeoutExpired(["fixture-agent-browser", "eval"], timeout)
        self.clock.sleep(page.elapsed)
        if page.failed:
            return self.reply({}, failed=True)
        observed = copy.deepcopy(
            evaluate_dom(script, page.html, page.url, self.test.node, self.test.jsdom),
        )
        self.evaluations.append(observed)
        return self.reply({"success": True, "data": {"result": observed["result"]}})

    def call(
        self,
        args: list[str],
        timeout: float = 30,
        input_data: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """Accept only the producer's offline browser protocol."""
        self.test.assertGreater(timeout, 0)
        self.calls.append(list(args))
        if args[0] == "open":
            self.test.assertEqual(args[1], LOGIN_URL)
            return self.open()
        if args == ["--json", "eval", "--stdin"]:
            return self.evaluate(input_data, timeout)
        if args == ["--json", "cookies", "get"]:
            self.cookie_reads += 1
            return self.reply(
                {
                    "data": {
                        "cookies": [
                            {
                                "name": "bb_session",
                                "value": "synthetic-cookie",
                                "domain": ".rutracker.org",
                            },
                        ],
                    },
                },
                failed=self.cookies_fail,
            )
        if args[0] == "wait":
            self.clock.sleep(float(args[1]) / 1000)
            return self.reply({})
        if args == ["get", "url"]:
            return subprocess.CompletedProcess(args, 0, LOGIN_URL, "")
        if args == ["get", "title"]:
            return subprocess.CompletedProcess(args, 0, "Fixture forum", "")
        message = f"unexpected browser command: {args}"
        raise AssertionError(message)


class LoginDomTests(unittest.TestCase):
    """Prove DOM identity, submission, deadline and serialization boundaries."""

    @classmethod
    def setUpClass(cls) -> None:
        """Load the repository producer and the pinned local DOM runtime."""
        configured = os.environ.get("RUTRACKER_JSDOM_PATH") or str(
            ROOT / "tests/browser-dom/node_modules/jsdom",
        )
        cls.node = shutil.which("node")
        directory = Path(configured)
        if not cls.node or not (directory / "package.json").is_file():
            message = (
                "Install Node.js, run `npm ci --prefix tests/browser-dom "
                "--ignore-scripts --no-audit --no-fund`, then "
                "`python3 tests/run_pc_login_dom.py`; an existing pinned "
                "RUTRACKER_JSDOM_PATH is also supported"
            )
            raise RuntimeError(message)
        version = json.loads((directory / "package.json").read_text())["version"]
        if version != "26.1.0":
            message = "Fixture requires pinned jsdom26.1.0"
            raise RuntimeError(message)
        cls.jsdom = str(directory.resolve())
        pc = ROOT / "ubuntu/machines/ubuntu-pc/files/.local/bin/ha-host-actions.py"
        default = pc if pc.is_file() else ROOT / "scripts/host/ha-host-actions.py"
        source = Path(os.environ.get("RUTRACKER_LOGIN_PRODUCER", str(default)))
        spec = importlib.util.spec_from_file_location("pc_login_dom_producer", source)
        cls.producer = importlib.util.module_from_spec(spec)
        with (
            patch.object(sys, "path", [str(source.parent), *sys.path]),
            patch.dict(sys.modules),
        ):
            sys.modules.pop("ha_rutracker_browser_auth", None)
            spec.loader.exec_module(cls.producer)

    def setUp(self) -> None:
        """Use synthetic credentials for each isolated request."""
        self.payload = {"username": USERNAME, "password": PASSWORD}

    def login(
        self,
        initial: Page = DEFAULT_LOGIN_PAGE,
        states: tuple[Page, ...] = DEFAULT_LOGIN_EVIDENCE,
        *,
        reentrant: bool = False,
        cookies_fail: bool = False,
    ) -> tuple[dict[str, Any], Browser]:
        """Call the real producer with only transport and clock replaced."""
        clock = Clock()
        browser = Browser(self, initial, states, clock)
        browser.reenter, browser.cookies_fail = reentrant, cookies_fail
        fake_time = SimpleNamespace(monotonic=clock.monotonic, sleep=clock.sleep)
        with (
            patch.object(self.producer, "agent_browser", side_effect=browser.call),
            patch.object(self.producer, "time", fake_time),
            patch.object(self.producer, "RUTRACKER_LOGIN_URL", LOGIN_URL),
        ):
            result = self.producer.rutracker_browser_login(self.payload)
        return result, browser

    def test_actual_account_marker_with_image_logout_confirms_login(self) -> None:
        """Accept the authenticated profile marker without a logout anchor."""
        result, browser = self.login()
        self.assertIs(result.get("ok"), expr2=True)
        self.assertIs(result.get("authenticated"), expr2=True)
        self.assertEqual(browser.cookie_reads, 1)
        self.assertEqual(browser.evaluations[0]["submitted"], 1)
        self.assertEqual(
            browser.evaluations[0]["inputs"],
            {
                "login_username": USERNAME,
                "login_password": PASSWORD,
            },
        )

    def test_false_submit_never_exports_later_positive_cookies(self) -> None:
        """Reject unsuccessful form submission before cookie export."""
        for html in (
            "<title>No form</title><p>Missing login fields</p>",
            MARKER.replace(USERNAME, "OtherUser"),
        ):
            with self.subTest(html=html):
                result, browser = self.login(Page(html), (Page(LEGACY, url=FORUM_URL),))
                self.assertIs(result.get("ok"), expr2=False)
                self.assertEqual(browser.cookie_reads, 0)
                self.assertIs(browser.evaluations[0]["result"]["ok"], expr2=False)

    def test_existing_same_user_session_reuses_only_matching_identity(self) -> None:
        """Reuse only the already authenticated requested account."""
        result, browser = self.login(Page(MARKER, url=FORUM_URL))
        self.assertIs(result.get("ok"), expr2=True)
        self.assertEqual(browser.cookie_reads, 1)
        self.assertEqual(browser.evaluations[0]["submitted"], 0)
        self.assertEqual(browser.evaluations[0]["inputs"], {})

    def test_challenge_title_beats_a_matching_account_marker(self) -> None:
        """Let an observed access challenge prevent cookie export."""
        page = MARKER.replace("Fixture forum", "Just a moment")
        result, browser = self.login(states=(Page(page, url=FORUM_URL),))
        self.assertIs(result.get("ok"), expr2=False)
        self.assertEqual(result.get("error"), "challenge_required")
        self.assertEqual(browser.cookie_reads, 0)

    def test_transient_evaluation_error_can_be_followed_by_real_success(self) -> None:
        """Poll after a transient DOM evaluation failure within the deadline."""
        result, browser = self.login(
            states=(
                Page(MARKER, failed=True, url=FORUM_URL),
                Page(MARKER, url=FORUM_URL),
            ),
        )
        self.assertIs(result.get("ok"), expr2=True)
        self.assertGreaterEqual(browser.status_evaluations, 2)
        self.assertEqual(browser.cookie_reads, 1)

    def test_mismatching_identity_cannot_export_a_logout_session(self) -> None:
        """Reject another account even when a logout control is present."""
        page = MARKER.replace(USERNAME, "OtherUser") + LEGACY
        result, browser = self.login(states=(Page(page, url=FORUM_URL),))
        self.assertIs(result.get("ok"), expr2=False)
        self.assertEqual(browser.cookie_reads, 0)

    def test_reentrant_valid_login_is_busy_before_a_second_browser_call(self) -> None:
        """Refuse a competing request before it touches the shared browser."""
        result, browser = self.login(
            states=(Page(LEGACY, url=FORUM_URL),),
            reentrant=True,
        )
        self.assertIs(result.get("ok"), expr2=True)
        self.assertEqual(browser.nested.get("error"), "login_in_progress")
        self.assertIs(browser.nested.get("authenticated"), expr2=False)
        self.assertEqual(sum(args[0] == "open" for args in browser.calls), 1)
        self.assertEqual(browser.cookie_reads, 1)

    def test_late_positive_evidence_cannot_export_after_total_deadline(self) -> None:
        """Stop before cookie access when positive evidence arrives too late."""
        result, browser = self.login(states=(Page(LEGACY, elapsed=91, url=FORUM_URL),))
        self.assertIs(browser.evaluations[-1]["result"]["authenticated"], expr2=True)
        self.assertIs(result.get("ok"), expr2=False)
        self.assertEqual(browser.cookie_reads, 0)

    def test_wrong_origin_submit_does_not_fill_or_export_credentials(self) -> None:
        """Leave unrelated-origin fields untouched."""
        result, browser = self.login(
            Page(FORM, url="https://unrelated.invalid/login"),
            (Page(LEGACY, url=FORUM_URL),),
        )
        self.assertEqual(
            browser.evaluations[0]["inputs"],
            {
                "login_username": "",
                "login_password": "",
            },
        )
        self.assertEqual(browser.evaluations[0]["events"], [])
        self.assertEqual(browser.evaluations[0]["submitted"], 0)
        self.assertIs(result.get("ok"), expr2=False)
        self.assertEqual(browser.cookie_reads, 0)

    def test_legacy_logout_indicator_remains_a_positive_control(self) -> None:
        """Retain the supported logout-control evidence path."""
        result, browser = self.login(states=(Page(LEGACY, url=FORUM_URL),))
        self.assertIs(result.get("ok"), expr2=True)
        self.assertIs(result.get("authenticated"), expr2=True)
        self.assertEqual(browser.cookie_reads, 1)

    def test_failed_cookie_command_never_exports_its_partial_body(self) -> None:
        """Reject partial cookie output from a failed command."""
        result, browser = self.login(
            states=(Page(LEGACY, url=FORUM_URL),),
            cookies_fail=True,
        )
        self.assertEqual(browser.cookie_reads, 1)
        self.assertIs(result.get("ok"), expr2=False)
        self.assertNotIn("cookie_header", result)

    def test_initial_challenge_is_reported_before_filling_or_submission(self) -> None:
        """Classify a challenge at open, including a page that still has a form."""
        for html in (
            "<!doctype html><title>Just a moment</title><p>Checking access</p>",
            FORM.replace("Fixture login", "Just a moment"),
        ):
            with self.subTest(html=html):
                result, browser = self.login(Page(html))
                self.assertIs(result.get("ok"), expr2=False)
                self.assertEqual(result.get("error"), "challenge_required")
                self.assertEqual(browser.cookie_reads, 0)
                self.assertEqual(browser.status_evaluations, 0)
                self.assertEqual(browser.evaluations[0]["events"], [])
                self.assertEqual(browser.evaluations[0]["submitted"], 0)
                self.assertTrue(
                    all(
                        not value for value in browser.evaluations[0]["inputs"].values()
                    ),
                )

    def test_initial_other_account_is_reported_without_a_form(self) -> None:
        """Report the actual initial account conflict before another page is polled."""
        result, browser = self.login(
            Page(MARKER.replace(USERNAME, "OtherUser"), url=FORUM_URL),
        )
        self.assertIs(result.get("ok"), expr2=False)
        self.assertEqual(result.get("error"), "different_account_active")
        self.assertEqual(browser.cookie_reads, 0)
        self.assertEqual(browser.status_evaluations, 0)
        self.assertEqual(browser.evaluations[0]["inputs"], {})
        self.assertEqual(browser.evaluations[0]["events"], [])
        self.assertEqual(browser.evaluations[0]["submitted"], 0)

    def test_status_timeout_can_retry_and_confirm_real_dom_evidence(self) -> None:
        """Treat a subprocess timeout as unavailable status within the same budget."""
        result, browser = self.login(
            states=(
                Page(MARKER, timed_out=True, url=FORUM_URL),
                Page(MARKER, url=FORUM_URL),
            ),
        )
        self.assertIs(result.get("ok"), expr2=True)
        self.assertIs(result.get("authenticated"), expr2=True)
        self.assertEqual(browser.cookie_reads, 1)
        self.assertEqual(len(browser.timed_out_evaluations), 1)
        self.assertGreaterEqual(browser.status_evaluations, 2)
        self.assertIs(browser.evaluations[-1]["result"]["authenticated"], expr2=True)
        self.assertLess(browser.clock.now - 1000, 25)

    def test_only_status_timeouts_report_unavailable_without_export(self) -> None:
        """Bound repeated transport timeouts and preserve their typed outcome."""
        result, browser = self.login(states=(Page(FORM, timed_out=True),))
        self.assertIs(result.get("ok"), expr2=False)
        self.assertEqual(result.get("error"), "login_status_unavailable")
        self.assertEqual(browser.cookie_reads, 0)
        self.assertNotIn("cookie_header", result)
        self.assertGreaterEqual(len(browser.timed_out_evaluations), 2)
        self.assertLessEqual(browser.clock.now - 1000, 25)
        self.assertTrue(all(value >= 1 for value in browser.timed_out_evaluations))

    def test_terminal_timeout_retains_last_unauthenticated_dom_evidence(self) -> None:
        """Keep a confirmed logged-out page distinct from no available evidence."""
        result, browser = self.login(
            states=(Page(FORM), Page(FORM, timed_out=True)),
        )
        self.assertIs(result.get("ok"), expr2=False)
        self.assertEqual(result.get("error"), "login_not_confirmed")
        self.assertEqual(browser.cookie_reads, 0)
        self.assertNotIn("cookie_header", result)
        self.assertIs(browser.evaluations[1]["result"]["authenticated"], expr2=False)
        self.assertGreaterEqual(len(browser.timed_out_evaluations), 2)
        self.assertLessEqual(browser.clock.now - 1000, 25)
        self.assertTrue(all(value >= 1 for value in browser.timed_out_evaluations))

    def test_late_positive_evidence_cannot_exceed_status_deadline(self) -> None:
        """Reject positive DOM returned after the shorter evidence budget expires."""
        result, browser = self.login(states=(Page(MARKER, elapsed=26, url=FORUM_URL),))
        self.assertIs(browser.evaluations[-1]["result"]["authenticated"], expr2=True)
        self.assertIs(result.get("ok"), expr2=False)
        self.assertIs(result.get("authenticated"), expr2=False)
        self.assertEqual(browser.cookie_reads, 0)
        self.assertNotIn("cookie_header", result)

    def test_node_timeout_is_a_fixture_failure_not_a_login_result(self) -> None:
        """Surface a Node timeout instead of silently refusing authentication."""
        page = MARKER.replace(USERNAME, "OtherUser") + LEGACY + "<!-- timeout probe -->"
        real_run = subprocess.run
        evaluate_dom.cache_clear()
        timed_out = []

        def run_node(
            args: list[str],
            **kwargs: object,
        ) -> subprocess.CompletedProcess[str]:
            input_data = kwargs["input"]
            self.assertIsInstance(input_data, str)
            payload = json.loads(str(input_data))
            if payload["html"] == page:
                timed_out.append(payload["html"])
                raise subprocess.TimeoutExpired(args, kwargs["timeout"])
            return real_run(args, **kwargs)

        with (
            patch.object(subprocess, "run", side_effect=run_node),
            self.assertRaisesRegex(AssertionError, "synthetic DOM runtime timed out"),
        ):
            self.login(states=(Page(page, url=FORUM_URL),))
        self.assertEqual(len(timed_out), 1)

    def test_submit_timeout_reports_total_timeout_and_releases_request_lock(
        self,
    ) -> None:
        """Release the request mutex when submission raises a transport timeout."""
        result, browser = self.login(Page(FORM, timed_out=True))
        self.assertEqual(result.get("error"), "login_timeout")
        self.assertIs(result.get("ok"), expr2=False)
        self.assertIs(result.get("authenticated"), expr2=False)
        self.assertEqual(browser.cookie_reads, 0)
        self.assertEqual(browser.status_evaluations, 0)
        self.assertEqual(browser.evaluations, [])
        self.assertEqual(len(browser.timed_out_evaluations), 1)
        self.assertNotIn("cookie_header", result)
        later, later_browser = self.login()
        self.assertIs(later.get("ok"), expr2=True)
        self.assertIs(later.get("authenticated"), expr2=True)
        self.assertEqual(later_browser.cookie_reads, 1)

    def test_exhausted_overall_budget_refuses_a_browser_command(self) -> None:
        """Exercise the shared total-budget guard before its browser call."""
        clock = Clock()
        fake_time = SimpleNamespace(monotonic=clock.monotonic, sleep=clock.sleep)
        with (
            patch.object(self.producer, "time", fake_time),
            patch.object(self.producer, "agent_browser") as browser,
            self.assertRaises(TimeoutError),
        ):
            self.producer._browser_login_call(  # noqa: SLF001 - exact deadline guard.
                ["open", LOGIN_URL],
                clock.now,
            )
        browser.assert_not_called()

    def test_preferred_login_fields_ignore_an_earlier_secondary_form(self) -> None:
        """Keep named login controls ahead of generic fields in document order."""
        secondary = '<form><input name="username" value="secondary"></form>'
        result, browser = self.login(Page(secondary + FORM))
        self.assertIs(result.get("ok"), expr2=True)
        self.assertIs(result.get("authenticated"), expr2=True)
        self.assertEqual(browser.cookie_reads, 1)
        self.assertEqual(browser.evaluations[0]["submitted"], 1)
        self.assertEqual(
            browser.evaluations[0]["inputs"],
            {
                "username": "secondary",
                "login_username": USERNAME,
                "login_password": PASSWORD,
            },
        )

    def test_preferred_password_ignores_an_earlier_secondary_form(self) -> None:
        """Keep both credentials in the actual login form."""
        secondary = (
            '<form><input name="username" value="secondary">'
            '<input name="password" type="password" value="secondary-password">'
            "</form>"
        )
        result, browser = self.login(Page(secondary + FORM))
        self.assertIs(result.get("ok"), expr2=True)
        self.assertIs(result.get("authenticated"), expr2=True)
        self.assertEqual(browser.cookie_reads, 1)
        self.assertEqual(browser.evaluations[0]["submitted"], 1)
        self.assertEqual(
            browser.evaluations[0]["inputs"],
            {
                "username": "secondary",
                "password": "secondary-password",
                "login_username": USERNAME,
                "login_password": PASSWORD,
            },
        )

    def test_late_negative_evidence_retains_its_typed_refusal(self) -> None:
        """Retain observed challenges and account conflicts after the status budget."""
        for html, field, error in (
            (
                MARKER.replace("Fixture forum", "Just a moment"),
                "challenge",
                "challenge_required",
            ),
            (
                MARKER.replace(USERNAME, "OtherUser"),
                "wrong_account",
                "different_account_active",
            ),
        ):
            with self.subTest(error=error):
                result, browser = self.login(
                    states=(Page(html, elapsed=26, url=FORUM_URL),),
                )
                self.assertIs(browser.evaluations[-1]["result"][field], expr2=True)
                self.assertIs(result.get("ok"), expr2=False)
                self.assertIs(result.get("authenticated"), expr2=False)
                self.assertEqual(result.get("error"), error)
                self.assertEqual(browser.cookie_reads, 0)
                self.assertNotIn("cookie_header", result)

    def test_post_submit_foreign_host_cannot_confirm_a_matching_marker(self) -> None:
        """Reject account markers after navigation to an unrelated host."""
        result, browser = self.login(
            states=(Page(MARKER, url="https://unrelated.invalid/forum"),),
        )
        self.assertEqual(browser.evaluations[0]["submitted"], 1)
        self.assertIs(browser.evaluations[-1]["result"]["authenticated"], expr2=False)
        self.assertIs(result.get("ok"), expr2=False)
        self.assertIs(result.get("authenticated"), expr2=False)
        self.assertEqual(result.get("error"), "login_not_confirmed")
        self.assertEqual(browser.cookie_reads, 0)
        self.assertNotIn("cookie_header", result)

    def test_marker_with_password_form_cannot_confirm_authentication(self) -> None:
        """Keep a login form from being mistaken for an authenticated page."""
        result, browser = self.login(states=(Page(MARKER + FORM, url=FORUM_URL),))
        self.assertEqual(browser.evaluations[0]["submitted"], 1)
        self.assertIs(browser.evaluations[-1]["result"]["authenticated"], expr2=False)
        self.assertIs(result.get("ok"), expr2=False)
        self.assertIs(result.get("authenticated"), expr2=False)
        self.assertEqual(result.get("error"), "login_not_confirmed")
        self.assertEqual(browser.cookie_reads, 0)
        self.assertNotIn("cookie_header", result)

    def test_slow_open_preserves_the_shorter_remaining_total_budget(self) -> None:
        """Pass only the remaining overall time to status polling."""
        original_open = Browser.open

        def slow_open(browser: Browser) -> subprocess.CompletedProcess[str]:
            browser.clock.sleep(80)
            return original_open(browser)

        with patch.object(Browser, "open", slow_open):
            result, browser = self.login(states=(Page(FORM, timed_out=True),))
        self.assertEqual(browser.status_evaluations, 1)
        self.assertEqual(browser.timed_out_evaluations, [10])
        self.assertEqual(browser.clock.now - 1000, 90)
        self.assertIs(result.get("ok"), expr2=False)
        self.assertIs(result.get("authenticated"), expr2=False)
        self.assertEqual(result.get("error"), "login_status_unavailable")
        self.assertEqual(browser.cookie_reads, 0)
        self.assertNotIn("cookie_header", result)

    def test_named_password_fallback_precedes_generic_secondary_form(self) -> None:
        """Prefer the named password in the same fallback login form."""
        secondary = (
            '<form><input name="secondary_password" type="password" '
            'value="untouched"></form>'
        )
        fallback = FORM.replace('name="login_username"', 'name="username"').replace(
            'name="login_password"',
            'name="password"',
        )
        result, browser = self.login(Page(secondary + fallback))
        self.assertIs(result.get("ok"), expr2=True)
        self.assertIs(result.get("authenticated"), expr2=True)
        self.assertEqual(browser.cookie_reads, 1)
        self.assertEqual(browser.evaluations[0]["submitted"], 1)
        self.assertEqual(
            browser.evaluations[0]["inputs"],
            {
                "secondary_password": "untouched",
                "username": USERNAME,
                "password": PASSWORD,
            },
        )
        self.assertEqual(
            {event["name"] for event in browser.evaluations[0]["events"]},
            {"username", "password"},
        )

    def test_original_username_aliases_and_submit_controls_remain_supported(
        self,
    ) -> None:
        """Keep the ordered field fallbacks and existing submission controls."""
        fields = [
            ("text_user", "text"),
            ("email_user", "email"),
            ("user", "text"),
            ("username", "text"),
            ("login_username", "text"),
        ]
        controls = [
            ('<input name="submit" type="submit">', {"submit": ""}),
            ('<button type="submit">Login</button>', {}),
            ('<button name="login">Login</button>', {}),
            ("", {}),
            ('<input name="login" type="submit">', {"login": ""}),
        ]
        for count, (control, control_inputs) in enumerate(controls, 1):
            available = fields[:count]
            selected = available[-1][0]
            with self.subTest(selected=selected, control=control):
                username = (
                    "fixture@example.invalid"
                    if available[-1][1] == "email"
                    else USERNAME
                )
                self.payload = {"username": username, "password": PASSWORD}
                inputs = "".join(
                    f'<input name="{name}" type="{kind}">' for name, kind in available
                )
                html = (
                    "<form>"
                    + inputs
                    + '<input name="login_password" type="password">'
                    + control
                    + "</form>"
                )
                result, browser = self.login(
                    Page(html),
                    (Page(MARKER.replace(USERNAME, username), url=FORUM_URL),),
                )
                expected = dict.fromkeys((name for name, _kind in available), "")
                expected.update(control_inputs)
                expected.update({selected: username, "login_password": PASSWORD})
                self.assertIs(result.get("ok"), expr2=True)
                self.assertIs(result.get("authenticated"), expr2=True)
                self.assertEqual(browser.cookie_reads, 1)
                self.assertEqual(browser.evaluations[0]["submitted"], 1)
                self.assertEqual(browser.evaluations[0]["inputs"], expected)
                self.assertEqual(
                    {event["name"] for event in browser.evaluations[0]["events"]},
                    {selected, "login_password"},
                )

    def test_open_failures_preserve_typed_error_and_release_request_lock(
        self,
    ) -> None:
        """Fail before evaluation and release the mutex after either open error."""
        for returncode, error in (
            (127, "agent_browser_unavailable"),
            (1, "agent_browser_open_failed"),
        ):
            with self.subTest(returncode=returncode):
                failed = subprocess.CompletedProcess(
                    ["fixture-agent-browser", "open"],
                    returncode,
                    "",
                    "",
                )
                with patch.object(Browser, "open", return_value=failed):
                    result, browser = self.login()
                self.assertIs(result.get("ok"), expr2=False)
                self.assertIs(result.get("authenticated"), expr2=False)
                self.assertEqual(result.get("error"), error)
                self.assertNotIn("cookie_header", result)
                self.assertEqual(browser.calls, [["open", LOGIN_URL]])
                self.assertEqual(browser.evaluations, [])
                self.assertEqual(browser.status_evaluations, 0)
                self.assertEqual(browser.cookie_reads, 0)
                later, later_browser = self.login()
                self.assertIs(later.get("ok"), expr2=True)
                self.assertIs(later.get("authenticated"), expr2=True)
                self.assertEqual(later_browser.cookie_reads, 1)

    def test_external_username_belongs_to_selected_password_form(self) -> None:
        """Honor an explicit form owner outside descendant markup."""
        html = (
            '<input name="login_username" form="login">'
            '<form id="login"><input name="login_password" type="password">'
            '<button id="target" type="submit">Login</button></form>'
        )
        result, browser = self.login(Page(html))
        observed = browser.evaluations[0]
        self.assertIs(result.get("authenticated"), expr2=True)
        self.assertEqual(
            observed["inputs"],
            {"login_username": USERNAME, "login_password": PASSWORD},
        )
        self.assertEqual(observed["clicks"], [{"id": "target", "form": "login"}])
        self.assertEqual(observed["submitted"], 1)
        self.assertEqual(browser.cookie_reads, 1)

    def test_external_submit_uses_owner_and_combined_document_order(self) -> None:
        """Click the associated submit control instead of an unrelated fallback."""
        for before, inner in ((True, True), (False, False)):
            with self.subTest(before=before, inner=inner):
                outer = '<button id="external" form="login" name="login">Login</button>'
                internal = (
                    '<input id="inside" type="submit" name="submit">' if inner else ""
                )
                form = (
                    '<form id="login"><input name="login_username">'
                    '<input name="login_password" type="password">'
                    + internal
                    + "</form>"
                )
                html = outer + form if before else form + outer
                result, browser = self.login(Page(html))
                self.assertIs(result.get("authenticated"), expr2=True)
                self.assertEqual(
                    browser.evaluations[0]["clicks"],
                    [{"id": "external", "form": "login"}],
                )
                self.assertEqual(browser.evaluations[0]["submitted"], 1)
                self.assertEqual(browser.cookie_reads, 1)

    def test_foreign_form_controls_never_receive_credentials_or_submit(self) -> None:
        """Reject foreign owners while retaining a lower-priority owned username."""
        for own_user in (True, False):
            with self.subTest(own_user=own_user):
                target_user = '<input name="username">' if own_user else ""
                html = (
                    '<form id="other"></form>'
                    '<input name="login_username" form="other" value="untouched">'
                    '<button id="wrong" name="login" form="other">Wrong</button>'
                    '<form id="login">'
                    + target_user
                    + '<input name="login_password" type="password">'
                    '<button id="target" type="submit">Login</button></form>'
                )
                result, browser = self.login(Page(html))
                observed = browser.evaluations[0]
                self.assertEqual(observed["inputs"]["login_username"], "untouched")
                if own_user:
                    self.assertIs(result.get("authenticated"), expr2=True)
                    self.assertEqual(observed["inputs"]["username"], USERNAME)
                    self.assertEqual(
                        observed["clicks"],
                        [{"id": "target", "form": "login"}],
                    )
                    self.assertEqual(
                        {event["name"] for event in observed["events"]},
                        {"username", "login_password"},
                    )
                else:
                    self.assertEqual(result.get("error"), "login_form_not_found")
                    self.assertIs(result.get("authenticated"), expr2=False)
                    self.assertEqual(observed["inputs"]["login_password"], "")
                    self.assertEqual(observed["events"], [])
                    self.assertEqual(observed["clicks"], [])
                self.assertEqual(observed["submitted"], int(own_user))
                self.assertEqual(browser.cookie_reads, int(own_user))

    def test_submit_lookup_uses_enabled_native_submit_controls(self) -> None:
        """Ignore associated nonsubmit or disabled controls before a real submitter."""
        owner = ' id="external" form="login" name="login"'
        cases = (
            (f'<input type="hidden"{owner}>', "target"),
            (f'<input type="text"{owner}>', "target"),
            (f'<input type="reset"{owner}>', "target"),
            (f'<button type="button"{owner}>Other</button>', "target"),
            (f'<input type="submit" disabled{owner}>', "target"),
            (
                f'<fieldset disabled><button type="submit"{owner}>'
                "Other</button></fieldset>",
                "target",
            ),
            (f'<input type="image"{owner}>', "external"),
        )
        for outside, selected in cases:
            with self.subTest(outside=outside):
                html = (
                    outside + '<form id="login"><input name="login_username">'
                    '<input name="login_password" type="password">'
                    '<button id="target" type="submit">Login</button></form>'
                )
                result, browser = self.login(Page(html))
                observed = browser.evaluations[0]
                self.assertIs(result.get("authenticated"), expr2=True)
                self.assertEqual(observed["submitted"], 1)
                self.assertEqual(
                    observed["clicks"],
                    [{"id": selected, "form": "login"}],
                )
                self.assertEqual(observed["inputs"]["login_username"], USERNAME)
                self.assertEqual(observed["inputs"]["login_password"], PASSWORD)
                self.assertEqual(browser.cookie_reads, 1)

    def test_disabled_only_submitters_refuse_without_activation(
        self,
    ) -> None:
        """Fill owned fields but never activate a permanently disabled control."""
        cases = (
            (
                "input-submit",
                '<input id="disabled" type="submit" disabled form="login">',
            ),
            (
                "unnamed-image",
                '<input id="disabled" type="image" disabled form="login">',
            ),
            (
                "button-submit",
                '<button id="disabled" type="submit" disabled '
                'form="login">Login</button>',
            ),
            (
                "inherited-fieldset",
                '<fieldset disabled><button id="disabled" type="submit" '
                'form="login">Login</button></fieldset>',
            ),
            (
                "named-button",
                '<button id="disabled" name="login" type="button" '
                'disabled form="login">Login</button>',
            ),
            (
                "named-input",
                '<input id="disabled" name="login" type="button" '
                'disabled form="login">',
            ),
        )
        for name, control in cases:
            with self.subTest(control=name):
                html = (
                    control + '<form id="login"><input name="login_username">'
                    '<input name="login_password" type="password"></form>'
                )
                result, browser = self.login(Page(html))
                self.assertIs(result.get("ok"), expr2=False)
                self.assertIs(result.get("authenticated"), expr2=False)
                self.assertEqual(result.get("error"), "login_submit_disabled")
                self.assertNotIn("cookie_header", result)
                self.assertEqual(browser.cookie_reads, 0)
                self.assertEqual(browser.status_evaluations, 0)
                self.assertEqual(len(browser.evaluations), 1)
                observed = browser.evaluations[0]
                self.assertEqual(observed["submitted"], 0)
                self.assertEqual(observed["clicks"], [])
                self.assertEqual(
                    [(event["type"], event["name"]) for event in observed["events"]],
                    [
                        ("input", "login_username"),
                        ("change", "login_username"),
                        ("input", "login_password"),
                        ("change", "login_password"),
                    ],
                )
                self.assertEqual(observed["inputs"]["login_username"], USERNAME)
                self.assertEqual(observed["inputs"]["login_password"], PASSWORD)
                self.assertEqual(
                    observed["result"].get("reason"),
                    "login_submit_disabled",
                )

    def test_unnamed_native_submitters_click_with_named_submit_control(self) -> None:
        """Use native activation when a named input can shadow form.submit."""
        cases = (
            ("default-button", '<button id="native">Login</button>'),
            ("unnamed-image", '<input id="native" type="image">'),
        )
        for name, control in cases:
            with self.subTest(control=name):
                html = (
                    '<form id="login"><input name="login_username">'
                    '<input name="login_password" type="password">'
                    '<input name="submit" type="hidden" value="opaque">'
                    + control
                    + "</form>"
                )
                result, browser = self.login(Page(html))
                observed = browser.evaluations[0]
                self.assertIs(result.get("authenticated"), expr2=True)
                self.assertEqual(observed["inputs"]["submit"], "opaque")
                self.assertEqual(observed["inputs"]["login_username"], USERNAME)
                self.assertEqual(observed["inputs"]["login_password"], PASSWORD)
                self.assertEqual(
                    observed["clicks"],
                    [{"id": "native", "form": "login"}],
                )
                self.assertEqual(observed["submitted"], 1)
                self.assertEqual(
                    {event["name"] for event in observed["events"]},
                    {"login_username", "login_password"},
                )
                self.assertEqual(browser.cookie_reads, 1)
                self.assertEqual(browser.status_evaluations, 1)

    def test_named_javascript_login_controls_run_their_handler(self) -> None:
        """Run the owned named handler after the native submit preference."""
        handler = """
for (const control of window.document.querySelectorAll('[data-login-nonce]')) {
  control.addEventListener('click', () => {
    control.form.querySelector('[data-nonce]').value = control.id;
    if (control.type === 'button') control.form.submit();
  });
}
"""
        marker = "const result = window.eval(data.script);"
        self.assertEqual(NODE_DOM.count(marker), 1)
        instrumented = NODE_DOM.replace(marker, handler + marker)
        button = (
            '<button id="js-login" name="login" type="button" '
            "data-login-nonce>Login</button>"
        )
        cases = (
            ("button", button, "js-login"),
            (
                "input",
                '<input id="js-login" name="login" type="button" data-login-nonce>',
                "js-login",
            ),
            (
                "native-priority",
                button + '<button id="native" type="submit">Native</button>',
                "native",
            ),
        )
        evaluate_dom.cache_clear()
        self.addCleanup(evaluate_dom.cache_clear)
        with patch.dict(
            evaluate_dom.__wrapped__.__globals__,
            {"NODE_DOM": instrumented},
        ):
            for name, control, expected in cases:
                with self.subTest(control=name):
                    html = (
                        '<form id="other"><input name="foreign_nonce" '
                        'type="hidden" data-nonce>'
                        '<button id="foreign" name="login" type="button" '
                        "data-login-nonce>Other</button></form>"
                        '<form id="login"><input '
                        'name="login_username"><input name="login_password"'
                        ' type="password">'
                        '<input name="nonce" type="hidden" data-nonce>'
                        + control
                        + "</form>"
                    )
                    result, browser = self.login(Page(html))
                    observed = browser.evaluations[0]
                    self.assertEqual(observed["inputs"]["foreign_nonce"], "")
                    self.assertEqual(
                        observed["inputs"]["nonce"],
                        "js-login" if expected == "js-login" else "",
                    )
                    self.assertIs(result.get("authenticated"), expr2=True)
                    self.assertEqual(observed["submitted"], 1)
                    self.assertEqual(
                        observed["clicks"],
                        [{"id": expected, "form": "login"}],
                    )
                    self.assertEqual(observed["inputs"]["login_username"], USERNAME)
                    self.assertEqual(observed["inputs"]["login_password"], PASSWORD)
                    self.assertEqual(browser.cookie_reads, 1)

    def test_authorized_field_events_can_enable_the_login_control(self) -> None:
        """Resolve submit permission after ordinary changes to owned form fields."""
        handler = """
const dynamic = window.document.getElementById('dynamic');
const enable = () => {
  if (window.document.querySelector('[name="login_username"]').value &&
      window.document.querySelector('[name="login_password"]').value) {
    dynamic.disabled = false;
  }
};
for (const type of ['input', 'change']) {
  window.document.addEventListener(type, enable);
}
dynamic?.addEventListener('click', () => {
  if (dynamic.type === 'button') dynamic.form.submit();
});
"""
        marker = "const result = window.eval(data.script);"
        instrumented = NODE_DOM.replace(marker, handler + marker)
        controls = (
            '<button id="dynamic" type="submit" disabled>Login</button>',
            '<input id="dynamic" type="image" disabled>',
            '<button id="dynamic" name="login" type="button" disabled>Login</button>',
            '<input id="dynamic" name="login" type="button" disabled>',
        )
        evaluate_dom.cache_clear()
        self.addCleanup(evaluate_dom.cache_clear)
        with patch.dict(
            evaluate_dom.__wrapped__.__globals__,
            {"NODE_DOM": instrumented},
        ):
            for control in controls:
                with self.subTest(control=control):
                    html = (
                        '<form id="login"><input name="login_username">'
                        '<input name="login_password" type="password">'
                        + control
                        + "</form>"
                    )
                    result, browser = self.login(Page(html))
                    observed = browser.evaluations[0]
                    self.assertIs(result.get("authenticated"), expr2=True)
                    self.assertEqual(observed["submitted"], 1)
                    self.assertEqual(
                        observed["clicks"],
                        [{"id": "dynamic", "form": "login"}],
                    )
                    self.assertEqual(
                        [
                            (event["type"], event["name"])
                            for event in observed["events"]
                        ],
                        [
                            ("input", "login_username"),
                            ("change", "login_username"),
                            ("input", "login_password"),
                            ("change", "login_password"),
                        ],
                    )
                    self.assertEqual(browser.cookie_reads, 1)

    def test_authenticated_marker_waits_for_accepted_navigation(self) -> None:
        """Export only after a marker leaves login.php within the same budget."""
        for redirects in (True, False):
            with self.subTest(redirects=redirects):
                states = (Page(MARKER, url=LOGIN_URL),)
                if redirects:
                    states += (Page(MARKER, url=FORUM_URL),)
                result, browser = self.login(states=states)
                self.assertIs(
                    browser.evaluations[1]["result"]["authenticated"],
                    expr2=False,
                )
                self.assertGreaterEqual(browser.status_evaluations, 2)
                if redirects:
                    self.assertIs(result.get("authenticated"), expr2=True)
                    self.assertEqual(result.get("url"), FORUM_URL)
                    self.assertEqual(browser.status_evaluations, 2)
                    self.assertEqual(browser.cookie_reads, 1)
                else:
                    self.assertEqual(result.get("error"), "login_not_confirmed")
                    self.assertIs(result.get("authenticated"), expr2=False)
                    self.assertNotIn("cookie_header", result)
                    self.assertEqual(browser.cookie_reads, 0)
                    self.assertGreaterEqual(browser.clock.now - 1000, 24)
                    self.assertLessEqual(browser.clock.now - 1000, 25)

    def test_native_value_updates_reach_tracked_form_state(self) -> None:
        """Let input handlers observe a change despite an own value tracker."""
        handler = """
const nativeValue = Object.getOwnPropertyDescriptor(
  window.HTMLInputElement.prototype, 'value');
const tracked = new Map();
for (const field of window.document.querySelectorAll(
    '[name="login_username"], [name="login_password"]')) {
  tracked.set(field, field.value);
  Object.defineProperty(field, 'value', {
    configurable: true,
    get() { return nativeValue.get.call(this); },
    set(value) {
      tracked.set(this, value);
      nativeValue.set.call(this, value);
    }
  });
}
window.document.addEventListener('input', event => {
  const field = event.target;
  if (tracked.has(field) && tracked.get(field) !== field.value) {
    const target = field.name === 'login_username' ? 'app_user' : 'app_pass';
    window.document.querySelector('[name="' + target + '"]').value = field.value;
    tracked.set(field, field.value);
  }
});
"""
        marker = "const result = window.eval(data.script);"
        self.assertEqual(NODE_DOM.count(marker), 1)
        instrumented = NODE_DOM.replace(marker, handler + marker)
        html = FORM.replace(
            "</form>",
            '<input name="app_user" type="hidden">'
            '<input name="app_pass" type="hidden"></form>',
        )
        evaluate_dom.cache_clear()
        self.addCleanup(evaluate_dom.cache_clear)
        with patch.dict(
            evaluate_dom.__wrapped__.__globals__,
            {"NODE_DOM": instrumented},
        ):
            result, browser = self.login(Page(html))
        observed = browser.evaluations[0]
        self.assertEqual(observed["inputs"]["app_user"], USERNAME)
        self.assertIs(observed["inputs"]["app_pass"] == PASSWORD, expr2=True)
        self.assertEqual(observed["submitted"], 1)
        self.assertIs(result.get("authenticated"), expr2=True)
        self.assertEqual(browser.cookie_reads, 1)

    def test_field_change_uses_the_replaced_submit_control(self) -> None:
        """Resolve the current form control after a change handler replaces it."""
        handler = """
window.document.addEventListener('change', event => {
  if (event.target.name !== 'login_password') return;
  const old = window.document.getElementById('initial');
  const replacement = old.cloneNode(true);
  replacement.id = 'replacement';
  old.replaceWith(replacement);
  replacement.addEventListener('click', () => {
    if (replacement.type === 'button') replacement.form.submit();
  });
});
"""
        marker = "const result = window.eval(data.script);"
        self.assertEqual(NODE_DOM.count(marker), 1)
        instrumented = NODE_DOM.replace(marker, handler + marker)
        evaluate_dom.cache_clear()
        self.addCleanup(evaluate_dom.cache_clear)
        with patch.dict(
            evaluate_dom.__wrapped__.__globals__,
            {"NODE_DOM": instrumented},
        ):
            for kind in ("submit", "button"):
                with self.subTest(kind=kind):
                    html = (
                        '<form id="login"><input name="login_username">'
                        '<input name="login_password" type="password">'
                        f'<button id="initial" name="login" type="{kind}">'
                        "Login</button></form>"
                    )
                    result, browser = self.login(Page(html))
                    observed = browser.evaluations[0]
                    self.assertEqual(
                        observed["clicks"],
                        [{"id": "replacement", "form": "login"}],
                    )
                    self.assertEqual(observed["submitted"], 1)
                    self.assertIs(result.get("authenticated"), expr2=True)
                    self.assertEqual(browser.cookie_reads, 1)

    def test_shadowed_submit_uses_enter_only_when_controls_are_absent(self) -> None:
        """Preserve the Enter handler without bypassing a disabled submitter."""
        handler = """
const form = window.document.getElementById('login');
if (form) {
  Object.defineProperty(form, 'submit', {
    configurable: true, value: form.elements.namedItem('submit')
  });
  form.elements.namedItem('login_password').addEventListener('keydown', event => {
    form.elements.namedItem('enter_event').value = JSON.stringify({
      key: event.key, code: event.code, bubbles: event.bubbles
    });
    if (event.key === 'Enter') {
      window.HTMLFormElement.prototype.submit.call(form);
    }
  });
}
"""
        marker = "const result = window.eval(data.script);"
        self.assertEqual(NODE_DOM.count(marker), 1)
        instrumented = NODE_DOM.replace(marker, handler + marker)
        evaluate_dom.cache_clear()
        self.addCleanup(evaluate_dom.cache_clear)
        with patch.dict(
            evaluate_dom.__wrapped__.__globals__,
            {"NODE_DOM": instrumented},
        ):
            for disabled in (False, True):
                with self.subTest(disabled=disabled):
                    control = (
                        '<button type="submit" disabled>Login</button>'
                        if disabled
                        else ""
                    )
                    html = (
                        '<form id="login"><input name="login_username">'
                        '<input name="login_password" type="password">'
                        '<input name="submit" type="hidden" value="shadow">'
                        '<input name="enter_event" type="hidden">' + control + "</form>"
                    )
                    result, browser = self.login(Page(html))
                    observed = browser.evaluations[0]
                    self.assertEqual(observed["inputs"]["submit"], "shadow")
                    self.assertEqual(observed["clicks"], [])
                    if disabled:
                        self.assertEqual(result.get("error"), "login_submit_disabled")
                        self.assertIs(result.get("authenticated"), expr2=False)
                        self.assertEqual(observed["inputs"]["enter_event"], "")
                        self.assertEqual(observed["submitted"], 0)
                        self.assertEqual(browser.cookie_reads, 0)
                        self.assertEqual(browser.status_evaluations, 0)
                    else:
                        self.assertEqual(
                            json.loads(observed["inputs"]["enter_event"]),
                            {"key": "Enter", "code": "Enter", "bubbles": True},
                        )
                        self.assertEqual(observed["submitted"], 1)
                        self.assertIs(result.get("authenticated"), expr2=True)
                        self.assertEqual(browser.cookie_reads, 1)

    def test_field_events_refresh_the_common_form_owner(self) -> None:
        """Submit the current common owner and refuse split or missing ownership."""
        handler = """
const record = window.document.querySelector('[name="submitted_forms"]');
const owners = window.document.querySelector('[name="field_owners"]');
const recordForm = form => {
  if (!record) return;
  const values = JSON.parse(record.value);
  values.push(form.id);
  record.value = JSON.stringify(values);
};
window.document.addEventListener('submit', event => recordForm(event.target));
const nativeSubmit = window.HTMLFormElement.prototype.submit;
window.HTMLFormElement.prototype.submit = function () {
  recordForm(this);
  return nativeSubmit.call(this);
};
window.document.addEventListener('change', event => {
  if (event.target.name !== 'login_password') return;
  const original = window.document.getElementById('a');
  const destination = window.document.getElementById('b');
  const user = window.document.querySelector('[name="login_username"]');
  const pass = window.document.querySelector('[name="login_password"]');
  const submit = window.document.getElementById('target');
  if (original.dataset.mode === 'missing') {
    pass.remove();
  } else {
    if (original.dataset.mode === 'together') destination.append(user);
    destination.append(pass, submit);
  }
  owners.value = JSON.stringify({
    user: user.form?.id ?? null, pass: pass.form?.id ?? null,
    submit: submit.form?.id ?? null
  });
});
"""
        marker = "const result = window.eval(data.script);"
        self.assertEqual(NODE_DOM.count(marker), 1)
        instrumented = NODE_DOM.replace(marker, handler + marker)
        evaluate_dom.cache_clear()
        self.addCleanup(evaluate_dom.cache_clear)
        with patch.dict(
            evaluate_dom.__wrapped__.__globals__,
            {"NODE_DOM": instrumented},
        ):
            for mode in ("together", "split", "missing"):
                with self.subTest(mode=mode):
                    html = (
                        '<input name="submitted_forms" type="hidden" value="[]">'
                        '<input name="field_owners" type="hidden">'
                        f'<form id="a" data-mode="{mode}">'
                        '<input name="login_username">'
                        '<input name="login_password" type="password">'
                        '<button id="target" type="submit">Login</button></form>'
                        '<form id="b"></form>'
                    )
                    result, browser = self.login(Page(html))
                    observed = browser.evaluations[0]
                    self.assertEqual(
                        json.loads(observed["inputs"]["field_owners"]),
                        {
                            "user": "b" if mode == "together" else "a",
                            "pass": None if mode == "missing" else "b",
                            "submit": "a" if mode == "missing" else "b",
                        },
                    )
                    self.assertEqual(
                        json.loads(observed["inputs"]["submitted_forms"]),
                        ["b"] if mode == "together" else [],
                    )
                    if mode == "together":
                        self.assertEqual(
                            observed["clicks"],
                            [{"id": "target", "form": "b"}],
                        )
                        self.assertEqual(observed["submitted"], 1)
                        self.assertIs(result.get("authenticated"), expr2=True)
                        self.assertEqual(browser.cookie_reads, 1)
                    else:
                        self.assertEqual(result.get("error"), "login_form_not_found")
                        self.assertIs(result.get("authenticated"), expr2=False)
                        self.assertNotIn("cookie_header", result)
                        self.assertEqual(observed["submitted"], 0)
                        self.assertEqual(observed["clicks"], [])
                        self.assertEqual(browser.cookie_reads, 0)
                        self.assertEqual(browser.status_evaluations, 0)


if __name__ == "__main__":
    unittest.main()
