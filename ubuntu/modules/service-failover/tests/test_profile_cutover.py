"""Provisioning proof uses temporary files and stand-in systemctl only."""

import importlib.machinery
import importlib.util
import fcntl
import json
import os
import select
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from harness import Base, INSTALL
from profile_test_harness import prepare_shared

MODULE = Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader(
    "failover_profile", str(MODULE / "bin/service-failover-profile")
)
spec = importlib.util.spec_from_loader(loader.name, loader)
profile = importlib.util.module_from_spec(spec)
loader.exec_module(profile)


class ProfileCutoverTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.env = patch.dict(
            os.environ,
            {
                "HOME": str(self.root),
                "PATH": "/usr/bin:/bin",
                "SERVICE_FAILOVER_STATE": str(self.root / "state"),
            },
            clear=True,
        )
        self.env.start()
        self.addCleanup(self.env.stop)

    def tool(self, relative):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\nexit 0\n")
        path.chmod(0o700)
        return path

    def paths(self):
        return {
            name: str(self.tool("tools/" + name))
            for name in ("agent-sub", "omp", "tg-ctl", "tmux")
        }

    def runner(self, argv, **kwargs):
        value = {
            "protocol_version": 1,
            "commands": ["publish", "watch", "watch-ack", "status"],
        }
        if "watch-info" in argv:
            value = {
                "authority_id": "a" * 64,
                "revision": "b" * 64,
                "source": "service-failover",
                "watch_paths": ["/tmp/isolated-native.json"],
                "subscribers": [],
                "selected_subscriber_ids": [],
                "reservation": None,
            }
        return subprocess.CompletedProcess(argv, 0, json.dumps(value), "")

    def receipt(self, **changes):
        value = {
            "protocol_version": 1,
            "pid": os.getpid(),
            "process_start": str(profile.process_start(os.getpid())),
            "authority_id": "authority",
            "revision": "revision",
            "recorded_at": 123.0,
        }
        value.update(changes)
        directory = self.root / "state/subscriptions"
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / "watch-ready.json"
        path.write_text(json.dumps(value))
        path.chmod(0o600)
        return value

    def systemctl(self, argv, **kwargs):
        return subprocess.CompletedProcess(
            argv, 0, f"MainPID={os.getpid()}\nActiveState=active\n", ""
        )

    def test_rig_wrapper_is_selected_ahead_of_interactive_path(self):
        expected = self.tool(".local/share/rig/bin/omp")
        incidental = self.tool("interactive/omp")
        self.tool(".local/bin/omp")
        with patch.dict(
            os.environ, {"PATH": str(incidental.parent) + ":/usr/bin:/bin"}
        ):
            self.assertEqual(profile.commands()["omp"], str(expected))

    def test_relative_override_is_refused(self):
        with patch.dict(
            os.environ, {"SERVICE_FAILOVER_AGENT_SUB": "relative/agent-sub"}
        ):
            with self.assertRaises(ValueError):
                profile.commands()

    def test_missing_rig_wrapper_never_falls_back_to_cgroup_only_omp(self):
        self.tool(".local/bin/omp")
        self.assertEqual(
            profile.commands()["omp"], str(self.root / ".local/share/rig/bin/omp")
        )

    def test_preflight_rejects_boolean_protocol_version(self):
        def run(argv, **kwargs):
            result = self.runner(argv, **kwargs)
            if "protocol" in argv:
                result.stdout = result.stdout.replace(
                    '"protocol_version": 1', '"protocol_version": true'
                )
            return result

        with patch.object(profile, "commands", return_value=self.paths()):
            with self.assertRaises(ValueError):
                profile.preflight(runner=run)

    def test_preflight_returns_exact_paths_that_were_validated(self):
        paths = self.paths()
        with patch.object(profile, "commands", return_value=paths):
            self.assertEqual(profile.preflight(runner=self.runner), paths)

    def test_environment_pins_broker_and_state_without_path_lookup(self):
        paths = self.paths()
        text = profile.environment(paths)
        self.assertIn(str(paths["agent-sub"]), text)
        self.assertIn(str(self.root / "state"), text)
        self.assertNotIn("PATH=", text)

    def test_exact_live_watch_receipt_is_ready(self):
        expected = self.receipt()
        self.assertEqual(profile.ready_receipt(runner=self.systemctl), expected)

    def test_boolean_protocol_or_pid_is_not_ready(self):
        for changes in ({"protocol_version": True}, {"pid": True}):
            with self.subTest(changes=changes):
                self.receipt(**changes)
                with self.assertRaises(ValueError):
                    profile.ready_receipt(runner=self.systemctl)

    def test_reused_pid_or_other_unit_main_pid_is_not_ready(self):
        self.receipt(process_start="1")
        with self.assertRaises(ValueError):
            profile.ready_receipt(runner=self.systemctl)
        self.receipt()

        def wrong(argv, **kwargs):
            return subprocess.CompletedProcess(
                argv, 0, "MainPID=1\nActiveState=active\n", ""
            )

        with self.assertRaises(ValueError):
            profile.ready_receipt(runner=wrong)

    def test_inactive_watch_and_nonfinite_receipt_are_not_ready(self):
        self.receipt(recorded_at=float("nan"))
        with self.assertRaises(ValueError):
            profile.ready_receipt(runner=self.systemctl)
        self.receipt()

        def inactive(argv, **kwargs):
            return subprocess.CompletedProcess(
                argv, 0, f"MainPID={os.getpid()}\nActiveState=inactive\n", ""
            )

        with self.assertRaises(ValueError):
            profile.ready_receipt(runner=inactive)

    def test_symlink_readiness_is_not_accepted(self):
        self.receipt()
        path = self.root / "state/subscriptions/watch-ready.json"
        other = path.with_suffix(".other")
        path.rename(other)
        path.symlink_to(other)
        with self.assertRaises((ValueError, OSError)):
            profile.ready_receipt(runner=self.systemctl)

    def test_complete_requires_ready_and_preserves_pending_on_failure(self):
        profile.migration("pending")
        with patch.object(
            profile, "ready_receipt", side_effect=ValueError("not ready")
        ):
            with self.assertRaises(ValueError):
                profile.complete_cutover()
        self.assertEqual(
            json.loads((self.root / "state/subscriptions/migration.json").read_text())[
                "phase"
            ],
            "pending",
        )

    def test_complete_saves_verified_receipt_with_fsynced_transition(self):
        receipt = self.receipt()
        with patch.object(profile, "ready_receipt", return_value=receipt):
            profile.complete_cutover()
        value = json.loads(
            (self.root / "state/subscriptions/migration.json").read_text()
        )
        self.assertEqual(value["phase"], "complete")
        self.assertEqual(value["watch"], receipt)
        self.assertEqual(value["source"], "service-failover")
        self.assertEqual(value["cutover_generation"], "shared-subscriptions-v1")

    def test_completed_cutover_is_historical_source_and_generation_proof(self):
        receipt = self.receipt()
        with patch.object(profile, "ready_receipt", return_value=receipt):
            profile.complete_cutover()
        with patch.object(
            profile, "ready_receipt", side_effect=ValueError("old watcher ended")
        ):
            self.assertTrue(profile.completed_cutover())
        path = self.root / "state/subscriptions/migration.json"
        original = json.loads(path.read_text())
        for change in (
            {"source": "foreign"},
            {"cutover_generation": "legacy"},
            {"schema_version": True},
            {"watch": []},
            {"recorded_at": True},
        ):
            with self.subTest(change=change):
                path.write_text(json.dumps({**original, **change}))
                self.assertFalse(profile.completed_cutover())

    def test_existing_custom_profile_is_kept_and_exact_tools_validated(self):
        paths = self.paths()
        target = self.root / "custom.json"
        value = {
            "schema_version": 1,
            "source": "service-failover",
            "argv": [paths["omp"]],
            "tmux_bin": paths["tmux"],
            "tg_ctl_bin": paths["tg-ctl"],
        }
        target.write_text(json.dumps(value))
        target.chmod(0o600)
        before = target.read_bytes()
        with patch.object(profile, "commands", return_value=paths):
            self.assertEqual(
                profile.preflight(runner=self.runner, existing=target), paths
            )
        self.assertEqual(target.read_bytes(), before)

    def test_foreign_profile_cannot_be_overwritten(self):
        target = self.root / "custom.json"
        target.write_text(json.dumps({"schema_version": 1, "source": "other"}))
        target.chmod(0o600)
        with self.assertRaises(ValueError):
            profile.existing_profile(target)

    def test_legacy_wait_uses_exact_incarnation_and_waits_for_its_death(self):
        script = self.root / "repair-script"
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(0.1)", str(script)]
        )
        self.addCleanup(child.wait)
        self.addCleanup(lambda: child.poll() is None and child.kill())
        started = profile.process_start(child.pid)

        def run(argv, **kwargs):
            value = "service-failover-repair@foo.service.service loaded activating start Repair\n"
            if "show" in argv:
                value = str(child.pid)
            return subprocess.CompletedProcess(argv, 0, value, "")

        profile.wait_legacy(script, started, timeout=1, runner=run)
        self.assertIsNotNone(child.poll())

    def test_legacy_descriptor_accepts_pidfd_proven_exit_during_cmdline_read(self):
        for observation in ("empty", "missing"):
            with self.subTest(observation=observation):
                self._exited_cmdline_probe(observation)

    def _exited_cmdline_probe(self, observation):
        script = self.root / "repair-script"
        child = subprocess.Popen(
            [sys.executable, "-c", "import sys; sys.stdin.buffer.read()", str(script)],
            stdin=subprocess.PIPE,
        )
        opened = []
        real_open, real_read = os.pidfd_open, Path.read_bytes

        def open_pidfd(pid, flags):
            fd = real_open(pid, flags)
            opened.append(fd)
            return fd

        def read_cmdline(path):
            if path != Path(f"/proc/{child.pid}/cmdline"):
                return real_read(path)
            child.stdin.close()
            self.assertEqual(select.select(opened, [], [], 2)[0], opened)
            if observation == "missing":
                child.wait(timeout=2)
                raise FileNotFoundError("exited process disappeared")
            # A zombie retains its start ticks but exposes an empty cmdline.
            self.assertEqual(real_read(path), b"")
            return b""

        def run(argv, **kwargs):
            return subprocess.CompletedProcess(argv, 0, str(child.pid), "")

        try:
            started = profile.process_start(child.pid)
            with patch.object(profile.os, "pidfd_open", side_effect=open_pidfd):
                with patch.object(Path, "read_bytes", read_cmdline):
                    self.assertIsNone(
                        profile.legacy_descriptor(
                            "fixture.service", script, started, run
                        )
                    )
            self.assertEqual(len(opened), 1)
            with self.assertRaises(OSError):
                os.fstat(opened[0])
        finally:
            if not child.stdin.closed:
                child.stdin.close()
            if child.poll() is None:
                child.kill()
            child.wait(timeout=2)

    def test_legacy_descriptor_preserves_unreadable_live_process_refusal(self):
        child = subprocess.Popen(
            [sys.executable, "-c", "import sys; sys.stdin.buffer.read()"],
            stdin=subprocess.PIPE,
        )

        def run(argv, **kwargs):
            return subprocess.CompletedProcess(argv, 0, str(child.pid), "")

        try:
            with patch.object(Path, "read_bytes", side_effect=PermissionError):
                with self.assertRaises(PermissionError):
                    profile.legacy_descriptor(
                        "fixture.service",
                        self.root / "script",
                        profile.process_start(child.pid),
                        run,
                    )
            self.assertIsNone(child.poll())
        finally:
            child.stdin.close()
            child.wait(timeout=2)

    def test_legacy_wait_does_not_accept_unverified_executable(self):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(2)"])
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)

        def run(argv, **kwargs):
            value = "service-failover-repair@foo.service.service loaded activating start Repair\n"
            if "show" in argv:
                value = str(child.pid)
            return subprocess.CompletedProcess(argv, 0, value, "")

        with self.assertRaisesRegex(ValueError, "identity is unverified"):
            profile.wait_legacy(
                self.root / "other-script",
                profile.process_start(child.pid),
                timeout=1,
                runner=run,
            )


class InstallCutoverTest(Base):
    def setUp(self):
        super().setUp()
        self.paths = prepare_shared(self)
        self.env.update(
            {
                "SERVICE_FAILOVER_UNIT_DIR": str(self.root / "units"),
                "SERVICE_FAILOVER_BIN_DIR": str(self.root / "installed"),
                "SERVICE_FAILOVER_CONFIG_DIR": str(self.root / "config"),
                "SERVICE_FAILOVER_INSTALL_LOCK": str(self.root / "install.lock"),
            }
        )

    def install(self):
        return subprocess.run(
            ["bash", str(INSTALL)], env=self.env, text=True, capture_output=True
        )

    def test_missing_broker_refuses_before_any_replacement(self):
        self.paths["agent-sub"].unlink()
        result = self.install()
        self.assertEqual(result.returncode, 10, result.stdout + result.stderr)
        self.assertFalse((self.root / "installed").exists())
        self.assertFalse((self.root / "state/subscriptions/migration.json").exists())

    def test_legacy_session_lock_prevents_cutover_without_fence_or_replacement(self):
        state = self.root / "state"
        state.mkdir()
        with (state / "lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.install()
        self.assertEqual(result.returncode, 10, result.stdout + result.stderr)
        self.assertIn("legacy repair session", result.stderr)
        self.assertFalse((self.root / "installed").exists())
        self.assertFalse((state / "subscriptions/migration.json").exists())

    def test_unready_watch_leaves_pending_fence_and_does_not_enable_drain(self):
        (self.stub / "watch-unready").touch()
        result = self.install()
        self.assertEqual(result.returncode, 10, result.stdout + result.stderr)
        record = json.loads(
            (self.root / "state/subscriptions/migration.json").read_text()
        )
        self.assertEqual(record["phase"], "pending")
        self.assertNotIn(
            "systemctl --user enable --now service-failover-pending.path", self.calls()
        )
        self.assertIn(
            "systemctl --user enable --now service-failover-scan.timer", self.calls()
        )

    def test_failed_pending_path_start_does_not_complete_cutover(self):
        (self.stub / "pending-start-fails").touch()
        result = self.install()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        record = json.loads(
            (self.root / "state/subscriptions/migration.json").read_text()
        )
        self.assertEqual(record["phase"], "pending")

    def test_unrelated_update_preserves_complete_and_does_not_restart_watch(self):
        self.assertEqual(self.install().returncode, 0)
        path = self.root / "state/subscriptions/migration.json"
        original = path.read_bytes()
        (self.stub / "calls").write_text("")
        (self.stub / "list-fails").touch()
        self.env["UBUNTU_TWEAK_MODULE_CONFIG"] = json.dumps({"hosts": ["other-host"]})
        with (self.root / "state/lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(path.read_bytes(), original)
        calls = "\n".join(self.calls())
        self.assertNotIn("restart service-failover-subscriptions.service", calls)
        self.assertNotIn("start service-failover-subscriptions.service", calls)
        self.assertNotIn("list-units", calls)

    def test_updated_but_unready_watch_does_not_refence_completed_migration(self):
        self.assertEqual(self.install().returncode, 0)
        path = self.root / "state/subscriptions/migration.json"
        original = path.read_bytes()
        script = self.root / "installed/service-failover-subscriptions"
        script.write_text(script.read_text() + "\n# old installed version\n")
        (self.stub / "watch-unready").touch()
        result = self.install()
        self.assertEqual(result.returncode, 10, result.stdout + result.stderr)
        self.assertEqual(path.read_bytes(), original)

    def test_removed_watch_dropin_refreshes_loaded_watch_without_legacy_cutover(self):
        self.assertEqual(self.install().returncode, 0)
        migration = self.root / "state/subscriptions/migration.json"
        original = migration.read_bytes()
        stale = (
            self.root
            / "units/service-failover-subscriptions.service.d/99-old-test.conf"
        )
        stale.write_text(
            "# service-failover old override\n[Service]\nEnvironment=SERVICE_FAILOVER_DRY_RUN=1\n"
        )
        (self.stub / "calls").write_text("")
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(stale.exists())
        self.assertEqual(migration.read_bytes(), original)
        self.assertIn(
            "systemctl --user restart service-failover-subscriptions.service",
            self.calls(),
        )

    def test_second_healthy_install_is_read_only_and_preserves_custom_profile(self):
        self.assertEqual(self.install().returncode, 0)
        profile_path = (
            self.root
            / "home/.config/agent-tools/subscriptions/profiles/service-failover.json"
        )
        value = json.loads(profile_path.read_text())
        value["retry_seconds"] = 11
        profile_path.write_text(json.dumps(value, indent=3) + "\n")
        original = profile_path.read_bytes()
        (self.stub / "calls").write_text("")
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(profile_path.read_bytes(), original)
        for mutation in (
            "daemon-reload",
            " enable ",
            " start ",
            " restart ",
            " disable ",
        ):
            self.assertNotIn(mutation, "\n".join(self.calls()))

    def test_handover_holds_legacy_lock_through_verified_ready_then_enables_pending_work(
        self,
    ):
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        order = [
            json.loads(line)
            for line in (self.stub / "cutover-order").read_text().splitlines()
        ]
        self.assertEqual(
            order,
            [
                {
                    "unit": "service-failover-subscriptions.service",
                    "legacy_lock_held": True,
                    "phase": "pending",
                },
                {
                    "unit": "service-failover-pending.path",
                    "legacy_lock_held": True,
                    "phase": "pending",
                },
            ],
        )
        env = (self.root / "config/subscriptions.env").read_text()
        self.assertIn(str(self.paths["agent-sub"]), env)
        launch = json.loads(
            (
                self.root
                / "home/.config/agent-tools/subscriptions/profiles/service-failover.json"
            ).read_text()
        )
        self.assertEqual(launch["argv"][0], str(self.paths["omp"]))
        self.assertIn(
            "systemctl --user enable --now service-failover-scan.timer", self.calls()
        )

    def test_cutoff_follows_atomic_script_replacement_while_legacy_lock_is_held(self):
        module = self.root / "module"
        shutil.copytree(MODULE, module, ignore=shutil.ignore_patterns("__pycache__"))
        helper = module / "bin/service-failover-profile"
        real = helper.with_name("profile-real.py")
        helper.rename(real)
        helper.write_text(
            "#!/usr/bin/env python3\nimport fcntl, json, os, sys\nfrom pathlib import Path\n"
            "if 'cutover-ticks' in sys.argv:\n"
            " state=Path(os.environ['SERVICE_FAILOVER_STATE'])\n"
            " target=Path(os.environ['SERVICE_FAILOVER_BIN_DIR'])/'service-failover-repair'\n"
            " expected=Path(__file__).with_name('service-failover-repair').read_bytes()\n"
            " assert target.read_bytes()==expected, 'cutoff preceded script replacement'\n"
            " assert json.loads((state/'subscriptions/migration.json').read_text())['phase']=='pending'\n"
            " with (state/'lock').open('a') as lock:\n"
            "  try: fcntl.flock(lock, fcntl.LOCK_EX|fcntl.LOCK_NB)\n"
            "  except BlockingIOError: pass\n"
            "  else: raise AssertionError('legacy lock was released before cutoff')\n"
            " (state/'cutoff-after-replacement').touch()\n"
            "real=str(Path(__file__).with_name('profile-real.py'))\n"
            "os.execv(sys.executable,[sys.executable,real,*sys.argv[1:]])\n"
        )
        destination = self.root / "installed/service-failover-repair"
        destination.parent.mkdir()
        destination.write_text("legacy script inode\n")
        with destination.open() as old_inode:
            result = subprocess.run(
                ["bash", str(module / "install.sh")],
                env=self.env,
                text=True,
                capture_output=True,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(old_inode.read(), "legacy script inode\n")
        self.assertTrue((self.root / "state/cutoff-after-replacement").exists())

    def test_units_exclude_recursive_repair_and_only_watch_concrete_work(self):
        for name in (
            "service-failover-subscriptions.service",
            "service-failover-pending.service",
        ):
            text = (MODULE / "files/units" / (name + ".d/20-limits.conf")).read_text()
            self.assertIn("\nOnFailure=\n", text)
        text = (MODULE / "files/units/service-failover-pending.path").read_text()
        self.assertIn("/subscriptions/outbox", text)
        self.assertIn("/subscriptions/losses", text)
        self.assertIn("/recheck", text)
        self.assertNotIn("watch-ready", text)
        self.assertNotIn("OnUnitActive", text)


if __name__ == "__main__":
    unittest.main()
