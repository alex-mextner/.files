"""Temporary installer-only stand-ins; no real manager, agent or user transport."""

import json
import os


SYSTEMCTL = r"""#!/usr/bin/env python3
import fcntl, json, os, sys, time
from pathlib import Path
root = Path(os.environ["STUB"])
args = sys.argv[1:]
units = {"service-failover-subscriptions.service", "service-failover-pending.path", "service-failover-pending.service"}
unit = next((arg for arg in args if arg in units), None)
if unit is None:
    os.execv(str(root / "systemctl-original"), [str(root / "systemctl-original"), *args])
with (root / "calls").open("a") as log:
    log.write("systemctl " + " ".join(args) + "\n")
args = [arg for arg in args if arg != "--user"]
cmd = args[0]
enabled = root / (unit + ".enabled")
active = root / (unit + ".active")
state = Path(os.environ["SERVICE_FAILOVER_STATE"])
pid = int(os.environ["INSTALL_TEST_PID"])
if cmd == "is-enabled":
    print("enabled" if enabled.exists() else "disabled")
    sys.exit(0 if enabled.exists() else 1)
if cmd == "is-active":
    print("active" if active.exists() else "inactive")
    sys.exit(0 if active.exists() else 1)
if cmd == "show":
    print(f"MainPID={pid}\nActiveState=" + ("active" if active.exists() else "inactive"))
    sys.exit(0)
if cmd == "disable":
    enabled.unlink(missing_ok=True)
    active.unlink(missing_ok=True)
    sys.exit(0)
if cmd == "enable":
    enabled.touch()
if cmd in {"start", "restart"} or "--now" in args:
    if unit == "service-failover-pending.path" and (root / "pending-start-fails").exists():
        print("Pending path start failed", file=sys.stderr)
        sys.exit(1)
    active.touch()
    with (state / "lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            held = False
        except BlockingIOError:
            held = True
    phase = json.loads((state / "subscriptions/migration.json").read_text())["phase"]
    with (root / "cutover-order").open("a") as log:
        log.write(json.dumps({"unit": unit, "legacy_lock_held": held, "phase": phase}) + "\n")
    if unit == "service-failover-subscriptions.service":
        (state / "subscriptions/watch-ready.json").unlink(missing_ok=True)
    if unit == "service-failover-subscriptions.service" and not (root / "watch-unready").exists():
        start = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
        receipt = {"protocol_version": 1, "pid": pid, "process_start": start,
                   "authority_id": "test-authority", "revision": "test-revision", "recorded_at": time.time()}
        ready = state / "subscriptions/watch-ready.json"
        ready.write_text(json.dumps(receipt))
        ready.chmod(0o600)
sys.exit(0)
"""


def prepare_shared(case):
    """Extend an isolated legacy installer fixture with actual readiness semantics."""
    home = case.root / "home"
    tools = {
        "agent-sub": home / ".local/mamba/envs/tools/bin/agent-sub",
        "omp": home / ".local/share/rig/bin/omp",
        "tg-ctl": home / ".local/bin/tg-ctl",
        "tmux": home / ".local/bin/tmux",
    }
    replies = {
        "agent-sub": {
            "protocol_version": 1,
            "commands": ["publish", "watch", "watch-ack", "status"],
        },
        "tg-ctl": {
            "source": "service-failover",
            "authority_id": "a" * 64,
            "revision": "b" * 64,
            "watch_paths": [str(case.root / "native.json")],
            "subscribers": [],
            "selected_subscriber_ids": [],
            "reservation": None,
        },
    }
    for name, path in tools.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "#!/usr/bin/env python3\nimport json\nprint("
            + repr(json.dumps(replies.get(name, {})))
            + ")\n"
        )
        path.chmod(0o700)
    original = case.bin / "systemctl"
    original.rename(case.stub / "systemctl-original")
    original.write_text(SYSTEMCTL)
    original.chmod(0o700)
    case.env["INSTALL_TEST_PID"] = str(os.getpid())
    # The runtime Base fixture pins a publish-only fake; provisioning needs its
    # separately isolated protocol-capable binary instead of inheriting that pin.
    case.env["SERVICE_FAILOVER_AGENT_SUB"] = str(tools["agent-sub"])
    case.env["SERVICE_FAILOVER_READY_TIMEOUT"] = "0.1"
    case.env["XDG_CONFIG_HOME"] = str(home / ".config")
    case.env["XDG_STATE_HOME"] = str(home / ".local/state")
    return tools
