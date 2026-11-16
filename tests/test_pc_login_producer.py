# The repository uses stdlib unittest discovery without making tests packages.
# Keep unittest assertion semantics instead of adopting a different runner.
# ruff: noqa: PT009, PT027, INP001
"""Exercise the real PC login producer with a synthetic browser boundary."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch


class PCLoginProducerTests(unittest.TestCase):
    """A cookie alone is insufficient evidence of an authenticated session."""

    def setUp(self) -> None:
        """Import the selected immutable producer without running its main loop."""
        default = (
            Path(__file__).resolve().parents[1]
            / "ubuntu/machines/ubuntu-pc/files/.local/bin/ha-host-actions.py"
        )
        path = Path(os.environ.get("RUTRACKER_LOGIN_PRODUCER", str(default)))
        spec = importlib.util.spec_from_file_location(
            "pc_login_contract_candidate",
            path,
        )
        self.assertIsNotNone(spec)
        self.assertIsNotNone(spec.loader)
        self.producer = importlib.util.module_from_spec(spec)
        with (
            patch(
                "subprocess.run",
                side_effect=AssertionError("import must not launch processes"),
            ),
            patch.object(sys, "path", [str(path.parent), *sys.path]),
            patch.dict(sys.modules),
        ):
            sys.modules.pop("ha_rutracker_browser_auth", None)
            spec.loader.exec_module(self.producer)
        self.now = 0.0
        self.calls: list[list[str]] = []
        self.evidence: dict[str, Any] | str = {
            "authenticated": False,
            "challenge": False,
        }

    def _browser(
        self,
        args: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        """Return fixture-only responses; never execute a browser or HTTP call."""
        self.calls.append(args)
        script = str(kwargs.get("input_data", ""))
        if args == ["--json", "cookies", "get"]:
            output = json.dumps(
                {
                    "data": {
                        "cookies": [
                            {
                                "domain": "rutracker.org",
                                "name": "fixture",
                                "value": "not-a-real-cookie",
                            },
                        ],
                    },
                },
            )
        elif args == ["--json", "eval", "--stdin"] and "authenticated:" in script:
            output = (
                self.evidence
                if isinstance(self.evidence, str)
                else json.dumps({"data": {"result": self.evidence}})
            )
        elif args == ["get", "url"]:
            output = "https://rutracker.org/forum/index.php"
        elif args == ["get", "title"]:
            output = "Offline fixture"
        else:
            output = json.dumps({"data": {"result": {"ok": True}}})
        return subprocess.CompletedProcess(args, 0, output, "")

    def _sleep(self, seconds: float) -> None:
        """Advance an isolated clock without waiting for any page."""
        self.now += seconds

    def _login(self) -> dict[str, Any]:
        with (
            patch.object(self.producer, "agent_browser", side_effect=self._browser),
            patch.object(self.producer.time, "monotonic", side_effect=lambda: self.now),
            patch.object(self.producer.time, "sleep", side_effect=self._sleep),
        ):
            return self.producer.rutracker_browser_login(
                {"username": "fixture-user", "password": "fixture-only"},
            )

    def test_cookie_without_authenticated_page_is_rejected(self) -> None:
        """A legacy cookie-only success must fail before cookies are exported."""
        result = self._login()
        self.assertTrue(result.get("ok") is False)
        self.assertTrue(result.get("authenticated") is False)
        self.assertEqual(result.get("error"), "login_not_confirmed")
        self.assertNotIn(["--json", "cookies", "get"], self.calls)

    def test_positive_authenticated_page_allows_cookie_export(self) -> None:
        """Return the required flag only after affirmative page evidence."""
        self.evidence = {
            "authenticated": True,
            "challenge": False,
            "user_agent": "FixtureBrowser/1.0",
        }
        result = self._login()
        self.assertTrue(result.get("ok") is True)
        self.assertTrue(result.get("authenticated") is True)
        self.assertEqual(result.get("cookie_header"), "fixture=not-a-real-cookie")
        self.assertEqual(result.get("user_agent"), "FixtureBrowser/1.0")
        self.assertEqual(
            sum(args == ["--json", "eval", "--stdin"] for args in self.calls),
            2,
        )

    def test_authenticated_snapshot_requires_bounded_header_safe_user_agent(
        self,
    ) -> None:
        """An incomplete or unsafe snapshot must stop before cookie export."""
        for user_agent in (
            None,
            42,
            {},
            "",
            " ",
            " Fixture/1",
            "Fixture/1 ",
            "Fixture\r\nInjected: yes",
            "Fixture\x00",
            "Fixture\x7f",
            "Браузер",
            "F" * 1025,
        ):
            with self.subTest(user_agent=user_agent):
                self.calls.clear()
                self.evidence = {
                    "authenticated": True,
                    "challenge": False,
                    "user_agent": user_agent,
                }
                result = self._login()
                self.assertIs(result.get("ok"), False)
                self.assertEqual(result.get("error"), "user_agent_invalid")
                self.assertNotIn("cookie_header", result)
                self.assertNotIn(["--json", "cookies", "get"], self.calls)

    def test_challenge_is_typed_and_never_exports_cookies(self) -> None:
        """A challenge is a user-visible failure, without automatic bypass."""
        self.evidence = {"authenticated": False, "challenge": True}
        result = self._login()
        self.assertTrue(result.get("ok") is False)
        self.assertEqual(result.get("error"), "challenge_required")
        self.assertNotIn(["--json", "cookies", "get"], self.calls)

    def test_malformed_evidence_is_not_authenticated(self) -> None:
        """Malformed browser output cannot turn cookie presence into success."""
        self.evidence = "not-json"
        result = self._login()
        self.assertTrue(result.get("ok") is False)
        self.assertTrue(result.get("authenticated") is False)
        self.assertNotIn(["--json", "cookies", "get"], self.calls)

    def test_explicit_source_override_is_not_silently_ignored(self) -> None:
        """A missing selected candidate must fail instead of using the checkout."""
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "missing-producer.py"
            with (
                patch.dict(os.environ, {"RUTRACKER_LOGIN_PRODUCER": str(missing)}),
                self.assertRaises(FileNotFoundError),
            ):
                PCLoginProducerTests().setUp()

    def test_helper_loads_from_resolved_sibling_without_ambient_module_cache(
        self,
    ) -> None:
        """A selected checkout must own both producer and helper under spec loading."""
        selected = Path(self.producer.__file__).resolve()
        spec = importlib.util.spec_from_file_location(
            "pc_login_sibling_contract", selected
        )
        candidate = importlib.util.module_from_spec(spec)
        poison = object()
        with (
            patch.dict(sys.modules, {"ha_rutracker_browser_auth": poison}),
            patch.object(
                sys,
                "path",
                [
                    entry
                    for entry in sys.path
                    if Path(entry).resolve() != selected.parent
                ],
            ),
            patch(
                "subprocess.run",
                side_effect=AssertionError("import must not launch processes"),
            ),
        ):
            spec.loader.exec_module(candidate)
        sibling = selected.with_name("ha_rutracker_browser_auth.py")
        self.assertEqual(
            Path(candidate._browser_login_script.__code__.co_filename).resolve(),
            sibling,
        )
        self.assertEqual(
            Path(candidate._valid_browser_user_agent.__code__.co_filename).resolve(),
            sibling,
        )
        self.assertIsNot(candidate._browser_auth_module, poison)

    def test_only_exact_tracker_cookie_domains_are_exported(self) -> None:
        """A similarly named foreign domain cannot enter the saved header."""
        payload = {
            "data": {
                "cookies": [
                    {
                        "domain": "rutracker.org.invalid",
                        "name": "foreign",
                        "value": "fixture",
                    },
                    {"domain": ".RUTRACKER.ORG", "name": "valid", "value": "fixture"},
                ],
            },
        }
        self.assertEqual(
            self.producer.browser_cookie_header(json.dumps(payload)),
            "valid=fixture",
        )


if __name__ == "__main__":
    unittest.main()
