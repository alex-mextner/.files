#!/usr/bin/env python3
"""Provision the Moshi SSH workspace as the desktop operator through normal Docker APIs."""

import argparse
import base64
import contextlib
import datetime
import fcntl
import hashlib
import ipaddress
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.dont_write_bytecode = True
from images import MODULE, ROLES, build, exists, image_tags

CONFIG = (
    Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "moshi-workspace"
)
STATE = (
    Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
    / "moshi-workspace"
)
TRUST = CONFIG / "trust.json"
PROJECT = "moshi-workspace"
POOL = ipaddress.ip_network("100.64.0.0/10")
SSH_KEY_HEADER = bytes.fromhex("0000000b") + b"ssh-ed25519" + bytes.fromhex("00000020")
VOLUMES = {
    "home": "/home/moshi",
    "identities": "/var/lib/moshi-hostkeys",
    "access": "/var/lib/moshi-access",
}
START = time.monotonic()
LOG = None


def notice(message):
    text = f"{datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')} {message}"
    print(text, file=sys.stderr, flush=True)
    if LOG:
        print(text, file=LOG, flush=True)


def atomic(path, data, mode=0o600):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as staged:
        os.fchmod(staged.fileno(), mode)
        staged.write(data)
    os.replace(staged.name, path)


def query(args, **kwargs):
    return subprocess.run(
        args, check=True, text=True, stdout=subprocess.PIPE, **kwargs
    ).stdout.strip()


def key(value):
    words = value.strip().split()
    if len(words) < 2 or words[0] != "ssh-ed25519":
        raise ValueError("a dedicated OpenSSH Ed25519 public key is required")
    raw = base64.b64decode(words[1], validate=True)
    if len(raw) != len(SSH_KEY_HEADER) + 32 or not raw.startswith(SSH_KEY_HEADER):
        raise ValueError("invalid Ed25519 public-key structure")
    return "ssh-ed25519 " + words[1]


def validate(conf):
    for name in ("server", "phone"):
        addr = ipaddress.ip_address(conf[name])
        if addr not in POOL:
            raise ValueError(f"{name} must be one Tailscale IPv4 address")
        conf[name] = str(addr)
    if conf["phone"] == conf["server"]:
        raise ValueError("phone and server must be distinct")
    hosts = conf.get("providers", [])
    if not isinstance(hosts, list) or len(hosts) > 12:
        raise ValueError("invalid provider list")
    for host in hosts:
        if not re.fullmatch(
            r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host
        ):
            raise ValueError("a provider must be an exact DNS hostname")
    if conf.get("public_key"):
        conf["public_key"] = key(conf["public_key"])
    if not re.fullmatch(r"[0-9a-f]{16}", conf["generation"]):
        raise ValueError("invalid workspace generation")
    return conf


def config():
    if (
        TRUST.is_symlink()
        or TRUST.stat().st_uid != os.getuid()
        or TRUST.stat().st_mode & 0o077
    ):
        raise ValueError("trust.json must be an operator-owned private file")
    return validate(json.loads(TRUST.read_text()))


def providers(args, previous):
    if args.clear_providers and args.provider:
        raise ValueError("choose provider names or --clear-providers")
    selected = (
        []
        if args.clear_providers
        else args.provider
        if args.provider is not None
        else previous.get("providers", [])
    )
    return selected


def selected_key(args, previous):
    public = (
        previous.get("public_key", "") if previous.get("phone") == args.phone else ""
    )
    if args.public_key:
        if args.public_key.stat().st_size > 4096:
            raise ValueError("public-key file too large")
        public = key(args.public_key.read_text())
    if previous and retired(previous).exists():
        if not args.public_key:
            return ""
        if public == previous.get("public_key"):
            raise ValueError("this phone key was retired; supply a fresh dedicated key")
    return public


def configure(args):
    previous = config() if TRUST.exists() else {}
    public = selected_key(args, previous)
    selected = providers(args, previous)
    replace = bool(previous.get("public_key")) and (
        public != previous["public_key"] or previous["phone"] != args.phone
    )
    replace = replace or bool(previous and retired(previous).exists())
    generation = (
        secrets.token_hex(8) if not previous or replace else previous["generation"]
    )
    value = validate(
        {
            "generation": generation,
            "server": args.server,
            "phone": args.phone,
            "public_key": public,
            "providers": selected,
            "tools": previous.get("tools", False) if args.tools is None else args.tools,
        }
    )
    if replace:
        retire(previous)
    atomic(TRUST, json.dumps(value, indent=2) + "\n")
    notice("private trust configuration written; apply to reconcile")


def volume(name, conf):
    return PROJECT + "_" + conf["generation"] + "_" + name


def volume_setup(conf):
    for name in VOLUMES:
        name = volume(name, conf)
        subprocess.run(
            [
                "docker",
                "volume",
                "create",
                "--label",
                "org.moshi-workspace.owner=" + PROJECT,
                name,
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        info = json.loads(query(["docker", "volume", "inspect", name]))[0]
        if (
            info["Driver"] != "local"
            or info.get("Options")
            or (info.get("Labels") or {}).get("org.moshi-workspace.owner") != PROJECT
        ):
            raise ValueError("refusing to adopt a foreign volume: " + name)


def offline(tag, conf, volumes, shell, data=None):
    cmd = [
        "docker",
        "run",
        "--rm",
        "--pull",
        "never",
        "--network",
        "none",
        "--user",
        "10001:10001",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--cpus",
        "0.5",
        "--memory",
        "128m",
        "--pids-limit",
        "32",
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,noexec,size=16m",
        "-e",
        "HOME=/home/moshi",
        "-e",
        "MOSHI_HOOK_SKIP_FIRST_RUN=1",
    ]
    for name in volumes:
        cmd.extend(["-v", volume(name, conf) + ":" + VOLUMES[name]])
    if data is not None:
        cmd.append("-i")
    cmd.extend([tag, "/bin/sh", "-ec", shell])
    return query(cmd, input=data)


def generated(conf):
    ha = f"""global
    maxconn 16
defaults
    mode tcp
    timeout connect 5s
    timeout client 8h
    timeout server 8h
frontend mobile
    bind :2224
    tcp-request connection reject unless {{ src {conf["phone"]}/32 }}
    default_backend guest
resolvers docker
    nameserver docker 127.0.0.11:53
    hold valid 5s
backend guest
    server workspace workspace:2222 resolvers docker init-addr none
"""
    squid = (MODULE / "squid.conf").read_text()
    hosts = sorted({"api.getmoshi.app", *conf["providers"]})
    squid = squid.replace(
        "dstdomain -n api.getmoshi.app", "dstdomain -n " + " ".join(hosts)
    )
    return {"ingress/haproxy.cfg": ha, "egress/squid.conf": squid}


def render(conf):
    for rel, text in generated(conf).items():
        dst = STATE / rel
        dst.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        dst.parent.chmod(0o755)
        atomic(dst, text, 0o644)


def compose(conf, tags, *args, capture=False):
    env = dict(
        os.environ,
        TAILNET_IP=conf["server"],
        INGRESS_DIR=str(STATE / "ingress"),
        EGRESS_DIR=str(STATE / "egress"),
    )
    env.update({name.upper() + "_VOLUME": volume(name, conf) for name in VOLUMES})
    env.update({role.upper() + "_IMAGE": tag for role, tag in tags.items()})
    cmd = [
        "docker",
        "compose",
        "--env-file",
        "/dev/null",
        "-p",
        PROJECT,
        "-f",
        str(MODULE / "compose.yaml"),
        *args,
    ]
    if capture:
        return query(cmd, env=env)
    subprocess.run(cmd, env=env, check=True)


def signature(conf, tags):
    digest = hashlib.sha256()
    for name in ("compose.yaml", "install.py", "squid.conf"):
        digest.update((MODULE / name).read_bytes())
    digest.update(json.dumps([conf, tags], sort_keys=True).encode())
    return digest.hexdigest()


def retired(conf):
    return STATE / ("retired-" + conf["generation"])


def isolated_networks():
    for network in ("inbound", "outbound"):
        net = json.loads(
            query(["docker", "network", "inspect", PROJECT + "_" + network])
        )[0]
        if not all(
            (
                net["Internal"],
                not net["EnableIPv6"],
                net["Options"].get("com.docker.network.bridge.gateway_mode_ipv4")
                == "isolated",
            )
        ):
            return False
    return True


def constrained(opt):
    required = {"ReadonlyRootfs": True, "Privileged": False, "CapDrop": ["ALL"]}
    for name, value in required.items():
        if opt[name] != value:
            return False
    dangers = (
        opt["CapAdd"],
        opt["Devices"],
        opt["PidMode"] == "host",
        opt["IpcMode"] == "host",
    )
    bounds = (opt["PidsLimit"], opt["Memory"], opt["NanoCpus"])
    restrictions = set(opt["SecurityOpt"])
    sysctls = opt["Sysctls"]
    return all(
        (
            not any(dangers),
            min(bounds) > 0,
            bool(restrictions & {"no-new-privileges", "no-new-privileges:true"}),
            sysctls.get("net.ipv4.ip_forward") == "0",
            sysctls.get("net.ipv6.conf.all.disable_ipv6") == "1",
        )
    )


def guest_ready(cid, conf):
    probe = (
        "import socket; s=socket.create_connection(('127.0.0.1',2222),1); "
        "assert s.recv(128).startswith(b'SSH-2.0-'); s.close(); "
        "socket.create_connection(('egress',3128),1).close()"
    )
    service = subprocess.run(
        ["docker", "exec", cid, "python3", "-c", probe],
        check=False,
        capture_output=True,
    )
    public = query(
        ["docker", "exec", cid, "cat", "/var/lib/moshi-access/authorized_keys"]
    )
    return service.returncode == 0 and public == conf.get("public_key", "")


def attachments(c, role, conf):
    nets = {
        "workspace": {"inbound", "outbound"},
        "ingress": {"edge", "inbound"},
        "egress": {"internet", "outbound"},
    }
    desired_nets = {PROJECT + "_" + n for n in nets[role]}
    mounts = {
        m["Destination"]: (m["Type"], m.get("Name", m["Source"]), m["RW"])
        for m in c["Mounts"]
        if m["Type"] != "tmpfs"
    }
    if role == "workspace":
        expected = {
            v: ("volume", volume(k, conf), k == "home") for k, v in VOLUMES.items()
        }
    else:
        expected = {"/etc/moshi-" + role: ("bind", str(STATE / role), False)}
    ports = (
        {"2224/tcp": [{"HostIp": conf["server"], "HostPort": "2224"}]}
        if role == "ingress"
        else {}
    )
    return all(
        (
            mounts == expected,
            set(c["NetworkSettings"]["Networks"]) == desired_nets,
            (c["HostConfig"]["PortBindings"] or {}) == ports,
        )
    )


def service_matches(conf, tags, role):
    cid = compose(conf, tags, "ps", "--status", "running", "-q", role, capture=True)
    if not cid:
        return False
    c = json.loads(query(["docker", "inspect", cid]))[0]
    expected_image = query(
        ["docker", "image", "inspect", "--format", "{{.Id}}", tags[role]]
    )
    users = {"workspace": "10001:10001", "ingress": "10003:10003", "egress": "13:13"}
    if not all(
        (
            c["Image"] == expected_image,
            c["Config"]["User"] == users[role],
            constrained(c["HostConfig"]),
            attachments(c, role, conf),
        )
    ):
        return False
    if role == "workspace":
        return c["HostConfig"]["Dns"] == ["127.0.0.1"] and guest_ready(cid, conf)
    return True


def runtime_matches(conf, tags):
    mark = STATE / "applied"
    if not mark.exists() or mark.read_text().strip() != signature(conf, tags):
        return False
    if (STATE / "paused").exists() or retired(conf).exists():
        return False
    for rel, content in generated(conf).items():
        dst = STATE / rel
        if not dst.is_file() or dst.read_text() != content:
            return False
    return isolated_networks() and all(
        service_matches(conf, tags, role) for role in ROLES
    )


def matches(conf, tags):
    try:
        return runtime_matches(conf, tags)
    except subprocess.CalledProcessError:
        subprocess.run(
            ["docker", "info", "--format", "{{.ServerVersion}}"],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        return False


def wait_ready(conf, tags):
    for _ in range(6):
        if matches(conf, tags):
            return True
        time.sleep(1)
    notice("runtime did not reach the expected SSH, proxy and confinement state")
    return False


def provision(conf, tags, builder):
    if conf["server"] not in query(["tailscale", "ip", "-4"]).splitlines():
        raise ValueError(
            "trusted server address is absent from this machine's Tailscale interface"
        )
    if retired(conf).exists():
        compose(conf, tags, "down")
        raise ValueError("workspace generation retired; reconfigure a fresh generation")
    if (STATE / "paused").exists():
        notice("workspace paused by operator; use activate to resume")
        return 10
    build(conf.get("tools", False), builder, notice)
    already_matches = matches(conf, tags)
    volume_setup(conf)
    render(conf)
    ws = tags["workspace"]
    offline(
        ws,
        conf,
        ["identities"],
        """umask 077
k=/var/lib/moshi-hostkeys/ssh_host_ed25519_key
if [ ! -s "$k" ]; then ssh-keygen -q -t ed25519 -N '' -f "$k"; fi
ssh-keygen -y -f "$k" > "$k.pub"
""",
    )
    offline(
        ws,
        conf,
        ["access"],
        """umask 077; cd /var/lib/moshi-access; cat > pending; mv -f pending authorized_keys""",
        (conf.get("public_key") or "") + "\n",
    )
    offline(
        ws,
        conf,
        ["home"],
        """umask 077; mkdir -p "$HOME/work" "$HOME/.config/moshi"
test ! -L "$HOME/.config/moshi" && test ! -L "$HOME/.config/moshi/config.toml"
if [ ! -e "$HOME/.config/moshi/config.toml" ]; then install -m 0600 /etc/moshi/moshi.toml "$HOME/.config/moshi/config.toml"; fi""",
    )
    compose(conf, tags, "config", "--quiet")
    sig = signature(conf, tags)
    cmd = ["up", "-d", "--pull", "never", "--no-build"]
    if not already_matches:
        cmd.append("--force-recreate")
    try:
        compose(conf, tags, *cmd)
        atomic(STATE / "applied", sig + "\n")
        if not wait_ready(conf, tags):
            raise RuntimeError("workspace failed confinement or service checks")
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        compose(conf, tags, "down")
        (STATE / "applied").unlink(missing_ok=True)
        raise
    if not conf.get("public_key"):
        notice(
            "needs manual: workspace prepared with empty SSH authorization; supply the phone public key"
        )
        return 10
    return 0


def retire(conf):
    atomic(
        retired(conf),
        "Retired identity. Never reconnect these volumes to a running workspace.\n",
    )
    tags = image_tags(conf.get("tools", False))
    compose(conf, tags, "down")
    if (STATE / "applied").exists() or query(
        [
            "docker",
            "volume",
            "ls",
            "-q",
            "--filter",
            "name=^" + volume("home", conf) + "$",
        ]
    ):
        # Keep the old home for a deliberate, offline recovery. Never attach the old
        # host identity, phone access list or encryption keys to the new generation.
        if exists(tags["workspace"]):
            offline(
                tags["workspace"],
                conf,
                ["access"],
                ": > /var/lib/moshi-access/authorized_keys",
            )
        atomic(
            STATE / ("retired-" + conf["generation"]),
            "Old containers stopped; volumes retained for offline recovery.\n",
        )
        (STATE / "applied").unlink(missing_ok=True)


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    cfg = sub.add_parser("configure")
    cfg.add_argument("--server", required=True)
    cfg.add_argument("--phone", required=True)
    cfg.add_argument("--public-key", type=Path)
    cfg.add_argument("--provider", action="append")
    cfg.add_argument("--tools", action=argparse.BooleanOptionalAction, default=None)
    cfg.add_argument("--clear-providers", action="store_true")
    for action in (
        "plan",
        "check",
        "apply",
        "status",
        "activate",
        "stop",
        "revoke",
        "build",
    ):
        cmd = sub.add_parser(action)
        if action in ("build", "apply", "activate"):
            cmd.add_argument("--builder")
        if action == "build":
            cmd.add_argument("--tools", action="store_true")
    return parser.parse_args()


def main():
    args = arguments()
    if args.action == "plan":
        print(
            "Build pinned images; provision a nonroot SSH/tmux workspace; restrict incoming SSH to the configured phone and egress to approved names. Phone authorization, pairing and agent sign-in are separate."
        )
        return 0
    if args.action == "check" and not TRUST.exists():
        return 3
    lock_needed = args.action not in ("status", "check")
    with contextlib.ExitStack() as owned:
        if lock_needed:
            STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
            lock = owned.enter_context((STATE / "lock").open("a"))
            fcntl.flock(lock, fcntl.LOCK_EX)
        return dispatch(args)


def stop_owned(action):
    # A damaged trust file cannot prevent emergency shutdown. Only stop
    # containers owned by this fixed Compose project and its three roles.
    atomic(STATE / "paused", action + "\n")
    for role in ROLES:
        ids = query(
            [
                "docker",
                "ps",
                "-q",
                "--filter",
                "label=com.docker.compose.project=" + PROJECT,
                "--filter",
                "label=com.docker.compose.service=" + role,
            ]
        ).split()
        if ids:
            subprocess.run(
                ["docker", "stop", *ids], check=True, stdout=subprocess.DEVNULL
            )
    notice("workspace containers stopped")


def gateway_serving(cid):
    verify = "import socket; socket.create_connection(('127.0.0.1',24543),1).close()"
    return (
        subprocess.run(
            ["docker", "exec", cid, "/etc/moshi/gateway-ready"],
            capture_output=True,
            check=False,
        ).returncode
        == 0
        and subprocess.run(
            ["docker", "exec", cid, "python3", "-c", verify],
            capture_output=True,
            check=False,
        ).returncode
        == 0
    )


def apply_or_activate(args, conf, tags):
    if args.action == "activate" and not retired(conf).exists():
        (STATE / "paused").unlink(missing_ok=True)
    res = provision(conf, tags, args.builder)
    if res == 0 and args.action == "activate":
        compose(conf, tags, "restart", "workspace")
        if not wait_ready(conf, tags):
            compose(conf, tags, "down")
            return 1
        cid = compose(
            conf, tags, "ps", "--status", "running", "-q", "workspace", capture=True
        )
        for _ in range(6):
            if gateway_serving(cid):
                notice(
                    "encrypted gateway is listening; verify an event on the paired phone"
                )
                return 0
            time.sleep(1)
        notice(
            "needs manual: SSH available; encrypted gateway is not serving. Complete enrollment and verify the active key."
        )
        return 10
    return res


def finish_stop(args, conf, tags):
    atomic(STATE / "paused", args.action + "\n")
    if args.action == "revoke":
        retire(conf)
        conf["generation"] = secrets.token_hex(8)
        conf["public_key"] = ""
        atomic(TRUST, json.dumps(conf, indent=2) + "\n")
    else:
        compose(conf, tags, "down")
    notice("workspace stopped; volumes retained for operator recovery")
    return 0


def status(conf, tags):
    print("images available:", all(exists(t) for t in tags.values()))
    print("authorized phone key:", bool(conf.get("public_key")))
    print("operator paused:", (STATE / "paused").exists())
    if (STATE / "applied").exists():
        compose(conf, tags, "ps")
        cid = compose(
            conf, tags, "ps", "--status", "running", "-q", "workspace", capture=True
        )
        if cid:
            print(
                "guest SSH host fingerprint:",
                query(
                    [
                        "docker",
                        "exec",
                        cid,
                        "ssh-keygen",
                        "-lf",
                        "/var/lib/moshi-hostkeys/ssh_host_ed25519_key.pub",
                    ]
                ).split()[1],
            )
            policy = json.loads(
                query(
                    [
                        "docker",
                        "exec",
                        cid,
                        "moshi-hook",
                        "e2ee",
                        "status",
                        "--json",
                    ]
                )
            )
            print("encryption policy:", policy.get("policy", "unknown"))
            print("encrypted gateway listening:", gateway_serving(cid))
    print(
        "Phone-side login, notification delivery and scoped provider sign-in require independent verification."
    )
    return 0


def dispatch(args):
    if args.action == "configure":
        configure(args)
        return 0
    if args.action == "build":
        build(args.tools, args.builder, notice)
        return 0
    if args.action in ("stop", "revoke"):
        stop_owned(args.action)
    if not TRUST.exists():
        notice(
            "needs manual: private phone/server trust settings are missing; run configure"
        )
        return 10
    conf = config()
    tags = image_tags(conf.get("tools", False))
    if args.action == "check":
        return 0 if conf.get("public_key") and matches(conf, tags) else 3
    if args.action in ("apply", "activate"):
        return apply_or_activate(args, conf, tags)
    if args.action in ("stop", "revoke"):
        return finish_stop(args, conf, tags)
    return status(conf, tags)


if __name__ == "__main__":
    os.umask(0o077)
    with tempfile.NamedTemporaryFile(
        mode="w", prefix="moshi-workspace-", suffix=".log", dir="/tmp", delete=False
    ) as LOG:
        notice("private execution log " + LOG.name)
        try:
            rc = main()
        except (
            ValueError,
            OSError,
            KeyError,
            subprocess.SubprocessError,
            RuntimeError,
        ) as exc:
            # Do not include arguments, output or an ignored secret supplied by a caller.
            notice(
                "failed: "
                + (
                    str(exc)
                    if isinstance(exc, (ValueError, RuntimeError))
                    else type(exc).__name__
                )
            )
            rc = 1
        notice(f"exit={rc} elapsed={time.monotonic() - START:.1f}s log={LOG.name}")
    sys.exit(rc)
