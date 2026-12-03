"""Build the three role images from pinned sources. Called by install.py."""

import hashlib
import os
import re
import secrets
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path, PurePosixPath

MODULE = Path(__file__).resolve().parent
ROLES = ("workspace", "ingress", "egress")
ASSETS = (
    "Dockerfile",
    "sshd_config",
    "moshi.toml",
    "squid.conf",
    "start-workspace",
    "moshi-enroll",
    "gateway-ready",
)
HOOK = (
    "https://cdn.getmoshi.app/hook/v0.4.72/moshi-hook_Linux_x86_64.tar.gz",
    "b59365c56b78204c8aead07c2ca05812375b70d5946801b3276bfdb3c9214b77",
)
OMP = (
    "https://github.com/can1357/oh-my-pi/releases/download/v19.2.1/omp-linux-x64",
    "e8b937f9bf023baa147bdd300ad5421af0a6ef8b1f350c47a9a93d5fca94feca",
)
CODEX = (
    "https://github.com/openai/codex/releases/download/rust-v0.163.0/codex-package-x86_64-unknown-linux-musl.tar.gz",
    "582646c6bf0561eb0de540f7fc85b9121b0091a826bc6e96830b7f1722122182",
)


def image_tags(with_tools):
    digest = hashlib.sha256()
    for name in (*ASSETS, "images.py"):
        digest.update((MODULE / name).read_bytes())
    version = digest.hexdigest()[:16]
    tags = {role: f"moshi-workspace-local:{role}-{version}" for role in ROLES}
    if with_tools:
        tags["workspace"] += "-tools"
    return tags


def exists(tag):
    return (
        subprocess.run(
            ["docker", "image", "inspect", tag],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        ).returncode
        == 0
    )


def fetch(asset, path):
    url, expected = asset
    limit = {HOOK: 16_000_000, OMP: 310_000_000, CODEX: 161_000_000}[asset]
    subprocess.run(
        [
            "curl",
            "--fail",
            "--silent",
            "--show-error",
            "--location",
            "--proto",
            "=https",
            "--proto-redir",
            "=https",
            "--max-filesize",
            str(limit),
            "--max-time",
            "600",
            "--retry",
            "2",
            "--output",
            str(path),
            url,
        ],
        check=True,
    )
    with path.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    if actual != expected:
        raise ValueError(f"release checksum mismatch for {path.name}")


def payload(root, tools):
    bindir = root / "usr/local/bin"
    bindir.mkdir(parents=True)
    tmp = root.parent.parent
    archive = tmp / "hook.tar.gz"
    fetch(HOOK, archive)
    with tarfile.open(archive) as tar:
        member = tar.getmember("moshi-hook")
        if not member.isfile() or member.size > 100_000_000:
            raise ValueError("unexpected hook archive")
        with (bindir / "moshi-hook").open("wb") as dst:
            shutil.copyfileobj(tar.extractfile(member), dst)
    (bindir / "moshi-hook").chmod(0o755)
    if not tools:
        return
    fetch(OMP, bindir / "omp")
    (bindir / "omp").chmod(0o755)
    archive = tmp / "codex.tar.gz"
    fetch(CODEX, archive)
    codex = root / "opt/codex"
    codex.mkdir(parents=True)
    expanded = 0
    with tarfile.open(archive) as tar:
        for count, member in enumerate(tar, 1):
            expanded += member.size
            if count > 128 or expanded > 450_000_000 or member.issparse():
                raise ValueError("Codex archive exceeds verified package limits")
            name = PurePosixPath(member.name)
            if (
                name.is_absolute()
                or ".." in name.parts
                or not (member.isfile() or member.isdir())
            ):
                raise ValueError("unexpected Codex archive member")
            tar.extract(member, codex, filter="data")
    if not (codex / "bin/codex").is_file():
        raise ValueError("unexpected Codex package layout")
    (bindir / "codex").symlink_to("/opt/codex/bin/codex")


def pipeline(left, right):
    with subprocess.Popen(left, stdout=subprocess.PIPE) as producer:
        try:
            consumer = subprocess.run(right, stdin=producer.stdout, check=False)
        finally:
            producer.stdout.close()
        first = producer.wait()
    if first or consumer.returncode:
        raise RuntimeError(f"image pipeline failed ({first}, {consumer.returncode})")


def build_context(temp, role, with_tools):
    needed = 1_100_000_000 if role == "workspace" and with_tools else 80_000_000
    if shutil.disk_usage(temp).free < needed:
        raise ValueError("not enough build scratch space")
    context = Path(temp) / "context"
    context.mkdir()
    for name in ASSETS:
        shutil.copy2(MODULE / name, context / name)
    files = context / "payload"
    files.mkdir()
    if role == "workspace":
        payload(files, with_tools)
    for directory, _, _ in os.walk(files):
        os.chmod(directory, 0o755)
    return context


def transfer(remote, staging, tag):
    try:
        pipeline(
            remote + ["docker", "image", "save", staging],
            ["docker", "image", "load"],
        )
        subprocess.run(["docker", "tag", staging, tag], check=True)
    finally:
        if exists(staging):
            subprocess.run(["docker", "image", "rm", staging], check=True)
        subprocess.run(remote + ["docker", "image", "rm", staging], check=True)


def build(with_tools, builder, notice):
    tags = image_tags(with_tools)
    if builder and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,80}", builder):
        raise ValueError("builder must be a trusted SSH alias")
    remote = (
        ["ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", builder]
        if builder
        else []
    )
    for role, tag in tags.items():
        if exists(tag):
            continue
        notice(f"building {role} on {builder or 'this machine'}")
        with tempfile.TemporaryDirectory(
            prefix="moshi-build-", dir=os.environ.get("MOSHI_BUILD_TMPDIR")
        ) as temp:
            context = build_context(Path(temp), role, with_tools)
            staging = (
                "moshi-workspace-transfer:" + secrets.token_hex(16) if builder else tag
            )
            build_cmd = [
                "docker",
                "build",
                "--platform",
                "linux/amd64",
                "--build-arg",
                "ROLE=" + role,
                "--label",
                "org.moshi-workspace.role=" + role,
                "-t",
                staging,
                "-",
            ]
            pipeline(["tar", "-C", str(context), "-cf", "-", "."], remote + build_cmd)
            if builder:
                transfer(remote, staging, tag)
    return tags
