"""Domain bridge tests: native ownership and transport remain in agent-sub."""
import importlib.machinery
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1] / "bin" / "service-failover-subscriptions"
loader = importlib.machinery.SourceFileLoader("service_subscriptions", str(SOURCE))
spec = importlib.util.spec_from_loader(loader.name, loader)
bridge = importlib.util.module_from_spec(spec)
loader.exec_module(bridge)


class FakeBackend:
    def __init__(self):
        self.observations = {}
        self.sent = []
        self.acks = []
        self.requested = []
        self.available = True
        self.probes = []
        self.active = {}

    def probe(self, instance, invocation=""):
        self.probes.append((instance, invocation))
        return self.observations.get(instance, "unknown")

    def publish(self, path):
        event = json.loads(path.read_text())["envelope"]
        self.sent.append(event)
        if not self.available:
            return None
        return {"protocol_version": 1, "source": bridge.SOURCE,
                "event_id": event["event_id"], "status": "pending", "durable": True,
                "digest": "a" * 64, "receipt_id": None}

    def acknowledge(self, event_id):
        self.acks.append(event_id)
        return True

    def request_recheck(self, instance):
        self.requested.append(instance)
        return True

    def repair_active(self, instance):
        return self.active.get(instance, False)


class BridgeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.backend = FakeBackend()
        self.store = bridge.Store(self.root / "subscriptions")
        self.controller = bridge.Controller(self.store, self.backend)

    def publish(self, instance="foo.service", **extra):
        return self.controller.submit(instance, "old", "safe journal summary", **extra)

    def test_shared_durable_ack_with_null_native_receipt_finishes_local_retry(self):
        receipt = self.publish()
        self.assertTrue(receipt["durable"])
        self.assertEqual(self.store.pending(), [])
        self.assertEqual(len(self.backend.sent), 1)
        self.assertEqual(self.publish(), receipt)
        self.assertEqual(len(self.backend.sent), 1)

    def test_lost_handoff_ack_keeps_exact_envelope_for_retry(self):
        self.backend.available = False
        self.publish()
        first = self.backend.sent[0]
        self.backend.available = True
        self.backend.observations["foo.service"] = "open"
        self.assertTrue(self.controller.drain())
        self.assertEqual(self.backend.sent[-1], first)
        self.assertEqual(self.store.pending(), [])

    def test_recurring_evidence_gets_a_new_immutable_revision(self):
        self.backend.available = False
        for evidence in ("failure A", "failure B", "failure A"):
            self.controller.submit("foo.service", "old", evidence)
        events = [json.loads(path.read_text())["envelope"] for path in self.store.pending()]
        self.assertEqual(len(events), 3)
        self.assertEqual(len({event["event_id"] for event in events}), 3)
        self.assertEqual(len({event["incident_id"] for event in events}), 1)

    def test_stable_fault_ignores_crash_count_but_keeps_latest_probe_invocation(self):
        first = self.controller.submit("foo.service", "run-1", "NRestarts=10; journal at 12:01",
                                       fault_key="exit-code:1:78")
        second = self.controller.submit("foo.service", "run-2", "NRestarts=11; journal at 12:02",
                                        fault_key="exit-code:1:78")
        self.assertEqual(second, first)
        self.assertEqual(len(self.backend.sent), 1)
        self.assertEqual(self.store.open_incidents()[0]["invocation"], "run-2")
        self.controller.submit("foo.service", "run-3", "different exit status",
                               fault_key="exit-code:1:1")
        self.assertEqual(len(self.backend.sent), 2)

    def test_pending_stable_fault_uses_latest_invocation_for_reset_erasure_check(self):
        self.backend.available = False
        self.controller.submit("foo.service", "run-1", "first", fault_key="exit-code:1:78")
        self.controller.submit("foo.service", "run-2", "latest", fault_key="exit-code:1:78")
        self.backend.available = True
        self.backend.sent.clear()
        props = {"ActiveState": "inactive", "SubState": "dead", "Result": "success",
                 "InvocationID": "run-2", "ExecMainStatus": "0"}
        with patch.object(self.backend, "probe", side_effect=lambda _instance, invocation:
                          bridge.classify(props, invocation, "foo.service", 10)):
            self.controller.drain()
        self.assertEqual([event["phase"] for event in self.backend.sent], ["opened"])
        self.assertEqual(len(self.store.open_incidents()), 1)

    def test_clock_step_back_cannot_make_recovery_older_than_its_fault(self):
        with patch.object(bridge, "now", side_effect=["2026-11-23T12:02:00+00:00", "2026-11-23T12:01:00+00:00"]):
            self.publish()
            self.backend.observations["foo.service"] = "recovered"
            self.controller.observe("foo.service")
        first, recovery = self.backend.sent
        self.assertGreaterEqual(recovery["observed_at"], first["observed_at"])

    def test_backlog_delivers_revisions_in_order_independent_of_filename(self):
        self.backend.available = False
        for evidence in ("A", "B", "C"):
            self.controller.submit("foo.service", "old", evidence)
        records = sorted(self.store.pending(), key=lambda p: json.loads(p.read_text())["revision"], reverse=True)
        self.backend.available = True
        self.backend.observations["foo.service"] = "open"
        self.backend.sent.clear()
        real_pending = self.store.pending
        with patch.object(self.store, "pending", side_effect=lambda: [p for p in records if p.exists()]):
            self.assertTrue(self.controller.drain())
        self.assertEqual([event["evidence"] for event in self.backend.sent], ["A", "B", "C"])
        self.assertEqual(real_pending(), [])

    def test_listed_envelope_removed_by_another_consumer_is_already_handled(self):
        self.backend.available = False
        self.publish()
        path = self.store.pending()[0]
        path.unlink()
        listings = iter([[path]])
        with patch.object(self.store, "pending", side_effect=lambda: next(listings, [])):
            self.assertTrue(self.controller.drain())

    def test_drop_waits_for_domain_transaction(self):
        path = self.store.root / "owned.json"
        bridge.atomic_json(path, {})
        other = bridge.Store(self.store.root)
        started = threading.Event()
        done = threading.Event()

        def remove():
            started.set()
            other.drop(path)
            done.set()

        with self.store.transaction():
            worker = threading.Thread(target=remove)
            worker.start()
            self.assertTrue(started.wait(1))
            self.assertFalse(done.wait(.05), "outbox deletion must honor the state lock")
            self.assertTrue(path.exists())
        worker.join(1)
        self.assertTrue(done.is_set())
        self.assertFalse(path.exists())

    def test_explicit_reconciliation_closes_only_a_known_freshly_resolved_scope(self):
        self.publish()
        self.backend.observations["foo.service"] = "excluded"
        self.controller.observe("foo.service")
        self.assertEqual(self.backend.sent[-1]["phase"], "recovered")
        self.assertEqual(self.backend.sent[-1]["evidence"], "Fresh systemd observation: excluded from repair")
        self.assertFalse(self.backend.sent[-1]["launch_if_vacant"])
        self.assertEqual(self.store.open_incidents(), [])
        before = list(self.backend.sent)
        self.controller.observe("never-failed.service")
        self.assertEqual(self.backend.sent, before)

    def test_active_repair_marker_is_not_probed_removed_or_restarted(self):
        bridge.write_recheck(self.root, "foo", "foo.service", "old")
        self.backend.active["foo.service"] = True
        self.backend.observations["foo.service"] = "recovered"
        self.assertFalse(self.controller.recheck_markers(self.root / "recheck"))
        self.assertTrue((self.root / "recheck/foo").exists())
        self.assertEqual(self.backend.probes, [])
        self.assertEqual(self.backend.requested, [])

    def test_marker_removed_during_probe_cannot_start_duplicate_repair(self):
        bridge.write_recheck(self.root, "foo", "foo.service", "old")
        path = self.root / "recheck/foo"

        def probe(*_args):
            path.unlink()
            return "open"

        with patch.object(self.backend, "probe", side_effect=probe):
            self.assertTrue(self.controller.recheck_markers(path.parent))
        self.assertEqual(self.backend.requested, [])

    def test_replaced_marker_survives_stale_recovery_and_old_producer_cleanup(self):
        token = bridge.write_recheck(self.root, "foo", "foo.service", "old")
        path = self.root / "recheck/foo"

        def probe(*_args):
            bridge.write_recheck(self.root, "foo", "foo.service", "new")
            return "recovered"

        with patch.object(self.backend, "probe", side_effect=probe):
            self.assertFalse(self.controller.recheck_markers(path.parent))
        self.assertFalse(bridge.clear_recheck(self.root, "foo", token))
        self.assertEqual(path.read_text(), "foo.service\nnew\n")

    def test_hidden_interrupted_marker_write_is_not_live_pending_work(self):
        directory = self.root / "recheck"
        directory.mkdir()
        (directory / ".pending-interrupted").write_text("partial")
        self.assertTrue(self.controller.recheck_markers(directory))
        self.assertEqual(self.backend.probes, [])

    def test_envelope_before_state_crash_still_checks_fresh_recovery(self):
        self.backend.available = False
        self.publish()
        self.store.state_path.unlink()
        self.backend.sent.clear()
        self.backend.available = True
        self.backend.observations["foo.service"] = "recovered"
        self.assertTrue(self.controller.drain())
        self.assertEqual([e["phase"] for e in self.backend.sent], ["recovered", "opened"])

    def test_crash_before_incident_pointer_keeps_original_envelope_on_same_submit(self):
        self.backend.available = False
        self.publish()
        first = self.backend.sent[-1]
        self.store.state_path.unlink()
        self.controller.reconcile_open()
        self.backend.available = True
        self.publish()
        self.assertEqual(self.backend.sent[-1], first)
        self.assertEqual(len({event["event_id"] for event in self.backend.sent}), 1)

    def test_submit_recovers_orphan_before_creating_a_new_episode(self):
        self.backend.available = False
        self.publish()
        first = self.backend.sent[-1]
        self.store.state_path.unlink()
        self.publish()
        self.assertEqual(self.backend.sent[-1], first)
        self.assertEqual(len(self.store.pending()), 1)

    def test_drain_with_no_pending_domain_work_never_probes_open_incidents(self):
        self.publish()
        self.backend.probes.clear()
        self.assertTrue(self.controller.drain())
        self.assertEqual(self.backend.probes, [])

    def test_drain_probes_only_the_pending_instance(self):
        self.publish("old.service")
        self.backend.available = False
        self.publish("pending.service")
        self.backend.probes.clear()
        self.controller.drain()
        self.assertTrue(self.backend.probes)
        self.assertEqual({instance for instance, _ in self.backend.probes}, {"pending.service"})

    def test_unknown_fresh_state_does_not_replay_old_fault(self):
        self.backend.available = False
        self.publish()
        self.backend.available = True
        self.backend.sent.clear()
        self.assertFalse(self.controller.drain())
        self.assertEqual(self.backend.sent, [])
        self.assertEqual(len(self.store.pending()), 1)

    def test_recovery_is_published_before_never_acknowledged_old_fault(self):
        self.backend.available = False
        self.publish()
        first = self.backend.sent[0]
        self.backend.sent.clear()
        self.backend.available = True
        self.backend.observations["foo.service"] = "recovered"
        self.assertTrue(self.controller.drain())
        self.assertEqual([e["phase"] for e in self.backend.sent], ["recovered", "opened"])
        self.assertEqual(self.backend.sent[-1], first)
        self.assertFalse(self.backend.sent[0]["launch_if_vacant"])
        self.assertEqual(self.store.open_incidents(), [])

    def test_loss_is_persisted_before_new_revision_and_ack(self):
        self.publish()
        loss = {"protocol_version": 1, "type": "subscriber_lost",
                "source": bridge.SOURCE, "event_id": "loss-test"}
        self.controller.receive(loss)
        self.assertEqual(len(self.store.losses()), 1)
        self.assertFalse(self.controller.drain())
        self.assertEqual(self.backend.acks, [])
        self.backend.observations["foo.service"] = "open"
        self.assertTrue(self.controller.drain())
        self.assertEqual(self.backend.acks, ["loss-test"])
        self.assertEqual(self.backend.sent[-1]["phase"], "updated")
        self.assertNotEqual(self.backend.sent[0]["event_id"], self.backend.sent[-1]["event_id"])
        self.assertEqual(self.backend.sent[-1]["loss_id"], "loss-test")
        self.assertEqual(self.store.losses(), [])

    def test_recovery_before_owner_loss_never_launches_a_replacement(self):
        self.publish()
        self.controller.receive({"protocol_version": 1, "type": "subscriber_lost",
                                 "source": bridge.SOURCE, "event_id": "loss-recovered"})
        self.backend.observations["foo.service"] = "recovered"
        self.assertTrue(self.controller.drain())
        self.assertEqual(self.backend.sent[-1]["phase"], "recovered")
        self.assertFalse(self.backend.sent[-1]["launch_if_vacant"])
        self.assertEqual(self.backend.acks, ["loss-recovered"])

    def test_ready_requires_positive_vacancy_and_no_retained_loss(self):
        ready = {"protocol_version": 1, "type": "ready", "source": bridge.SOURCE,
                 "authority_id": "authority", "revision": "revision", "native_state": "vacant"}
        self.publish()
        self.controller.receive(ready)
        self.assertEqual(self.store.losses(), [])
        self.controller.receive({**ready, "loss_pending": True})
        self.assertEqual(self.store.losses(), [])
        self.controller.receive({**ready, "loss_pending": False})
        self.assertEqual(len(self.store.losses()), 1)
        self.backend.observations["foo.service"] = "open"
        self.assertTrue(self.controller.drain())
        self.assertEqual(self.backend.acks, [])
        self.controller.receive({**ready, "loss_pending": False})
        self.assertEqual(self.store.losses(), [])

    def test_one_source_reuses_shared_authority_for_different_units(self):
        self.publish("foo.service")
        self.publish("remote:system:bar.service")
        self.assertEqual({e["source"] for e in self.backend.sent}, {bridge.SOURCE})
        self.assertEqual(len({e["incident_id"] for e in self.backend.sent}), 2)
        self.assertNotEqual(self.backend.sent[0]["event_id"], self.backend.sent[1]["event_id"])

    def test_foreign_or_wrong_protocol_watch_messages_do_nothing(self):
        self.publish()
        for version, source in [(2, bridge.SOURCE), (True, bridge.SOURCE), (1, "foreign")]:
            self.controller.receive({"protocol_version": version, "type": "subscriber_lost",
                                     "source": source, "event_id": "loss-bad"})
        self.assertEqual(self.store.losses(), [])

    def test_recovery_then_new_failure_gets_a_new_incident(self):
        self.publish()
        first = self.backend.sent[-1]
        self.backend.observations["foo.service"] = "recovered"
        self.controller.reconcile_open()
        self.assertTrue(self.controller.drain())
        self.publish()
        self.assertNotEqual(first["incident_id"], self.backend.sent[-1]["incident_id"])

    def test_shared_receipt_identity_and_protocol_are_validated(self):
        event = {"event_id": "test"}
        good = {"protocol_version": 1, "source": bridge.SOURCE, "event_id": "test",
                "durable": True, "digest": "a" * 64, "status": "pending", "receipt_id": None}
        self.assertTrue(bridge.valid_receipt(good, event))
        for change in [{"durable": False}, {"protocol_version": 2}, {"protocol_version": True}, {"digest": "short"},
                       {"source": "other"}, {"event_id": "other"}, {"status": "ok"}]:
            self.assertFalse(bridge.valid_receipt({**good, **change}, event))

    def test_replayed_loss_after_ack_cannot_create_another_revision(self):
        self.publish()
        loss = {"protocol_version": 1, "source": bridge.SOURCE, "type": "subscriber_lost", "event_id": "same-loss"}
        self.controller.receive(loss)
        self.backend.observations["foo.service"] = "open"
        self.assertTrue(self.controller.drain())
        self.controller.submit("foo.service", "new-invocation", "new failure facts")
        before = len(self.backend.sent)
        self.controller.receive(loss)
        self.assertTrue(self.controller.drain())
        self.assertEqual(len(self.backend.sent), before)
        self.assertEqual(self.backend.acks, ["same-loss"])

    def test_loss_decisions_do_not_include_new_incident_created_after_loss(self):
        self.publish("before.service")
        self.controller.receive({"protocol_version": 1, "source": bridge.SOURCE,
                                 "type": "subscriber_lost", "event_id": "old-loss"})
        self.publish("after.service")
        self.backend.observations.update({"before.service": "open", "after.service": "open"})
        self.controller.drain()
        revisions = [event for event in self.backend.sent if event.get("loss_id") == "old-loss"]
        self.assertEqual([event["unit"] for event in revisions], ["before.service"])

    def test_crash_after_durable_loss_decision_reuses_the_original_revision(self):
        self.publish()
        loss = {"protocol_version": 1, "source": bridge.SOURCE,
                "type": "subscriber_lost", "event_id": "crash-loss"}
        self.controller.receive(loss)
        self.backend.observations["foo.service"] = "open"
        loss_path = self.store.loss_path("crash-loss")
        real_write = bridge.atomic_json

        def interrupted_write(path, value):
            real_write(path, value)
            if path == loss_path and value.get("decisions"):
                raise OSError("fixture interruption before incident pointer commit")

        with patch.object(bridge, "atomic_json", side_effect=interrupted_write):
            with self.assertRaises(OSError):
                self.controller.drain()
        self.assertEqual(self.backend.acks, [])
        envelope = json.loads(self.store.pending()[0].read_text())["envelope"]
        self.controller = bridge.Controller(bridge.Store(self.store.root), self.backend)
        self.assertTrue(self.controller.drain())
        revisions = [event for event in self.backend.sent if event.get("loss_id") == "crash-loss"]
        self.assertEqual(revisions, [envelope])
        self.assertEqual(self.backend.acks, ["crash-loss"])
        self.controller.receive(loss)
        self.assertTrue(self.controller.drain())
        self.assertEqual([event for event in self.backend.sent if event.get("loss_id") == "crash-loss"], [envelope])


class BoundaryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_migration_pending_never_calls_native_publish(self):
        root = self.root / "subscriptions"
        root.mkdir()
        bridge.atomic_json(root / "migration.json", {"schema_version": 1, "phase": "pending"})
        event = root / "event.json"
        bridge.atomic_json(event, {"envelope": {"event_id": "test"}})
        with patch.dict(os.environ, {"SERVICE_FAILOVER_STATE": str(self.root)}):
            backend = bridge.Backend()
            with patch.object(backend, "call") as call:
                self.assertIsNone(backend.publish(event))
                call.assert_not_called()

    def test_fifo_input_is_refused_without_waiting_for_a_writer(self):
        fifo = self.root / "input"
        os.mkfifo(fifo, 0o600)
        code = (
            "import importlib.machinery,importlib.util,sys\n"
            f"loader=importlib.machinery.SourceFileLoader('bridge',{str(SOURCE)!r})\n"
            "spec=importlib.util.spec_from_loader(loader.name,loader);m=importlib.util.module_from_spec(spec);loader.exec_module(m)\n"
            f"m.read_owned(__import__('pathlib').Path({str(fifo)!r}))\n"
        )
        result = subprocess.run([sys.executable, "-c", code], text=True, capture_output=True, timeout=1)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("owned regular file", result.stderr)

    def test_ready_receipt_names_bridge_incarnation_and_cleans_only_its_own(self):
        store = bridge.Store(self.root / "subscriptions")
        readiness = bridge.WatchReadiness(store)
        message = {"protocol_version": 1, "source": bridge.SOURCE, "type": "ready",
                   "authority_id": "actual-authority", "revision": "actual-revision"}
        self.assertFalse(readiness.record({**message, "protocol_version": True}))
        self.assertFalse(readiness.path.exists())
        self.assertTrue(readiness.record(message))
        receipt = json.loads(readiness.path.read_text())
        self.assertEqual(receipt["pid"], os.getpid())
        self.assertEqual(receipt["process_start"], Path("/proc/self/stat").read_text().rsplit(")", 1)[1].split()[19])
        self.assertEqual(receipt["authority_id"], message["authority_id"])
        self.assertEqual(receipt["revision"], message["revision"])
        self.assertGreater(receipt["recorded_at"], 0)
        self.assertEqual(readiness.path.stat().st_mode & 0o777, 0o600)
        bridge.atomic_json(readiness.path, {**receipt, "process_start": "different"})
        readiness.clear()
        self.assertTrue(readiness.path.exists())
        bridge.atomic_json(readiness.path, receipt)
        readiness.clear()
        self.assertFalse(readiness.path.exists())

    def test_watch_writes_actual_ready_before_startup_probe_and_removes_it_on_exit(self):
        from unittest.mock import Mock
        store = bridge.Store(self.root / "subscriptions")
        backend = FakeBackend()
        backend.command = "/owned/agent-sub"
        controller = bridge.Controller(store, backend)
        message = {"protocol_version": 1, "source": bridge.SOURCE, "type": "ready",
                   "authority_id": "authority", "revision": "revision", "native_state": "held"}
        process = Mock(stdout=io.StringIO(json.dumps(message) + "\n"))
        process.wait.return_value = 0
        process.poll.return_value = 0
        seen = []
        readiness = bridge.WatchReadiness(store)
        readiness.record(message)

        def start(*_args, **_kwargs):
            self.assertFalse(readiness.path.exists(), "own stale readiness must be cleared before starting a child")
            return process

        with patch.object(bridge.subprocess, "Popen", side_effect=start), patch.object(
            controller, "reconcile_open", side_effect=lambda: seen.append(json.loads(
                (store.root / "watch-ready.json").read_text()))
        ):
            self.assertEqual(bridge.watch(controller, backend), 1)
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0]["pid"], os.getpid())
        self.assertFalse((store.root / "watch-ready.json").exists())

    def test_watch_child_is_stopped_even_when_readiness_cleanup_fails(self):
        from unittest.mock import Mock
        store = bridge.Store(self.root / "subscriptions")
        backend = FakeBackend()
        backend.command = "/owned/agent-sub"
        controller = bridge.Controller(store, backend)
        process = Mock(stdout=io.StringIO("{}\n"))
        process.poll.return_value = None
        process.wait.return_value = 0
        with patch.object(bridge.subprocess, "Popen", return_value=process), patch.object(
            controller, "receive", side_effect=ValueError("fixture read failure")
        ), patch.object(bridge.WatchReadiness, "clear", side_effect=[None, OSError("fixture cleanup failure")]):
            with self.assertRaises(OSError):
                bridge.watch(controller, backend)
        process.terminate.assert_called_once_with()
        process.wait.assert_called_once_with(timeout=5)

    def test_recheck_marker_is_committed_before_it_becomes_visible(self):
        real_replace = bridge.os.replace
        replacements = []

        def replace(source, target):
            source, target = Path(source), Path(target)
            self.assertTrue(source.name.startswith(".pending-"))
            self.assertEqual(source.read_bytes(), b"foo.service\nold\n")
            self.assertEqual(source.stat().st_mode & 0o777, 0o600)
            replacements.append(target)
            return real_replace(source, target)

        with patch.object(bridge.os, "replace", side_effect=replace):
            bridge.write_recheck(self.root, "foo.service.123", "foo.service", "old")
        self.assertEqual(replacements, [self.root / "recheck/foo.service.123"])
        self.assertEqual(list((self.root / "recheck").iterdir()), replacements)


class ProbeTest(unittest.TestCase):
    def test_instance_parser_preserves_local_colons_and_remote_scope(self):
        self.assertEqual(bridge.parse_instance("tunnel@127.0.0.1:8787:localhost.service"),
                         ("local", "user", "tunnel@127.0.0.1:8787:localhost.service"))
        self.assertEqual(bridge.parse_instance("home:system:x.service"), ("home", "system", "x.service"))
        for value in ["-option:system:x.service", "x;touch", "bad\n.service", "host:root:x/service"]:
            with self.assertRaises(ValueError):
                bridge.parse_instance(value)

    def test_fresh_probe_retains_reset_erased_failure(self):
        props = {"ActiveState": "inactive", "SubState": "dead", "Result": "success",
                 "InvocationID": "old", "ExecMainStatus": "0"}
        self.assertEqual(bridge.classify(props, "old", "x.service", 10), "open")
        self.assertEqual(bridge.classify({**props, "InvocationID": "new"}, "old", "x.service", 10), "recovered")
        self.assertEqual(bridge.classify({}, "old", "x.service", 10), "unknown")

    def test_final_exit_and_healthy_unit_do_not_wake_an_agent(self):
        self.assertEqual(bridge.classify({"ActiveState": "active", "SubState": "running"},
                                        "old", "x.service", 10), "recovered")
        props = {"ActiveState": "failed", "SubState": "failed", "Result": "exit-code",
                 "ExecMainCode": "1", "ExecMainStatus": "75", "RestartPreventExitStatus": "75"}
        self.assertEqual(bridge.classify(props, "", "x.service", 10), "excluded")
        self.assertEqual(bridge.classify({"ActiveState": "activating", "SubState": "start"},
                                        "", "x.service", 10), "unknown")


if __name__ == "__main__":
    unittest.main()
