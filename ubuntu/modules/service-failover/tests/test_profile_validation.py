"""Parse actual rendered units and refuse malformed provisioning evidence."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_profile_cutover import MODULE, profile


def native_reply():
    return {
        "source": "service-failover",
        "authority_id": "a" * 64,
        "revision": "b" * 64,
        "watch_paths": ["/tmp/isolated-authority/registry.json"],
        "subscribers": [],
        "selected_subscriber_ids": [],
        "reservation": None,
    }


class ProfileValidationTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="sf-profile-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        environment = patch.dict(
            os.environ,
            {
                "HOME": str(self.root),
                "SERVICE_FAILOVER_STATE": str(self.root / "state"),
            },
        )
        environment.start()
        self.addCleanup(environment.stop)
        executable = self.root / "executable"
        executable.write_text("#!/bin/sh\nexit 0\n")
        executable.chmod(0o700)
        self.paths = dict.fromkeys(
            ("agent-sub", "omp", "tg-ctl", "tmux"), str(executable)
        )

    def preflight(self, *, protocol=None, native=None):
        protocol = (
            protocol
            if protocol is not None
            else {
                "protocol_version": 1,
                "commands": ["publish", "watch", "watch-ack", "status"],
            }
        )
        native = native if native is not None else native_reply()

        def runner(argv, **kwargs):
            return subprocess.CompletedProcess(
                argv, 0, json.dumps(protocol if "protocol" in argv else native), ""
            )

        with patch.object(profile, "configured_paths", return_value=self.paths):
            return profile.preflight(runner=runner)

    def test_command_capabilities_must_be_a_list_of_strings(self):
        for commands in (
            {key: True for key in ("publish", "watch", "watch-ack", "status")},
            ["publish", "watch", "watch-ack", "status", {}],
            True,
        ):
            with self.subTest(commands=commands), self.assertRaises(ValueError):
                self.preflight(protocol={"protocol_version": 1, "commands": commands})

    def test_native_contract_refuses_wrong_shape_or_source(self):
        malformed = [[], True]
        for changes in (
            {"source": "other"},
            {"revision": True},
            {"watch_paths": []},
            {"watch_paths": [True]},
            {"watch_paths": ["relative/path"]},
            {"watch_paths": ["/tmp/path\ninvalid"]},
            {"subscribers": {}},
            {"selected_subscriber_ids": [False]},
        ):
            malformed.append({**native_reply(), **changes})
        for native in malformed:
            with self.subTest(native=native), self.assertRaises(ValueError):
                self.preflight(native=native)

    def test_fifo_profile_is_refused_without_waiting_for_a_writer(self):
        fifo = self.root / "profile.fifo"
        os.mkfifo(fifo, 0o600)
        result = subprocess.run(
            [
                sys.executable,
                str(MODULE / "bin/service-failover-profile"),
                "preflight",
                "--existing",
                str(fifo),
            ],
            capture_output=True,
            text=True,
            timeout=1,
        )
        self.assertEqual(result.returncode, 10, result.stderr)
        self.assertIn("regular", result.stderr)

    def test_real_systemd_parser_accepts_actual_rendered_units(self):
        analyzer = shutil.which("systemd-analyze")
        if analyzer is None:
            self.skipTest("systemd-analyze is not installed on this platform")
        locations = self.root / 'space % quote" dollar$ back\\slash'
        binaries, config = self.root / "space % dollar$ bin", locations / "config"
        binaries.mkdir(parents=True)
        config.mkdir(parents=True)
        (config / "subscriptions.env").write_text("SERVICE_FAILOVER_TEST=1\n")
        for name in (
            "service-failover-repair",
            "service-failover-scan",
            "service-failover-subscriptions",
        ):
            executable = binaries / name
            executable.write_text("#!/bin/sh\nexit 0\n")
            executable.chmod(0o700)
        units = self.root / "units"
        units.mkdir()
        for source in (MODULE / "files/units").rglob("*"):
            if source.is_file():
                destination = units / source.relative_to(MODULE / "files/units")
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_text(profile.render_unit(source, binaries, config))
        # Dependencies are fixtures as well; no manager or installed user unit is touched.
        (units / "network-online.target").write_text(
            "[Unit]\nDescription=Fixture network\n"
        )
        selected = [
            str(path)
            for path in units.iterdir()
            if path.suffix in {".service", ".path", ".timer"}
        ]
        result = subprocess.run(
            [analyzer, "--user", "verify", *selected],
            capture_output=True,
            text=True,
            timeout=20,
            env={**os.environ, "SYSTEMD_UNIT_PATH": str(units) + ":"},
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("not absolute", result.stderr)
        self.assertNotIn("not executable", result.stderr)
        self.assertNotIn("Unbalanced quoting", result.stderr)
        expected = str(config / "subscriptions.env").replace("%", "%%")
        self.assertIn(
            "ExecStart=:", (units / "service-failover-scan.service").read_text()
        )
        self.assertIn(
            "EnvironmentFile=" + expected + "\n",
            (units / "service-failover-scan.service").read_text(),
        )

    def test_systemd_unsupported_executable_names_refuse_before_install(self):
        source = MODULE / "files/units/service-failover-scan.service"
        for name in ('quote"bin', "back\\slash"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                profile.render_unit(source, self.root / name, self.root / "config")


if __name__ == "__main__":
    unittest.main()
