"""The module delegates sign-in checks to the paired, isolated PM runtime.

No real browser or service is contacted. The managed venv contains a small PM
contract fake; its only output comes from the test's private response file.
"""

import json
import os
import subprocess
import sys
import time
import venv
from pathlib import Path

import pytest

from test_install import fake_bin, run as install_run  # noqa: F401 (fixture)

MODULE = Path(__file__).resolve().parents[1]
BRIDGE = MODULE / "session-probe"
RELOGIN = MODULE / "relogin"
INSTALL = MODULE / "install.sh"
EXPECTED_WAIT = ("traffic-busy", "traffic-spacing", "operation-settling", "backend-cooldown")


class Runtime:
    def __init__(self, root):
        self.home = root / "home"
        self.directory = self.home / ".local/share/agent-tools/chatgpt-guardian-venv"
        venv.EnvBuilder(with_pip=False).create(self.directory)
        self.python = self.directory / "bin/python"
        self.response = root / "response.json"
        self.calls = root / "calls.jsonl"
        self.gate_calls = root / "gate-calls.jsonl"
        self.write(kind="account", domain="gmail.com", reason="")
        site = self.directory / f"lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages"
        self.site = site
        self._package(site, "pmlib")
        self._package(site, "pmlib/chatgpt_control")
        self._package(site, "agenttools_chatgpt")
        (site / "pmlib/chatgpt_control/login_probe.py").write_text(
            "import json, time\nfrom pathlib import Path\nfrom types import SimpleNamespace\n"
            f"RESPONSE = Path({str(self.response)!r})\nCALLS = Path({str(self.calls)!r})\n"
            "def probe(port, budget, *, account, open_tab=False):\n"
            "    with CALLS.open('a') as stream:\n"
            "        stream.write(json.dumps(dict(account=account, port=port, budget=budget, open_tab=open_tab)) + '\\n')\n"
            "    answer = json.loads(RESPONSE.read_text())\n"
            "    if answer.get('failure'): raise RuntimeError('private implementation error')\n"
            "    if answer.get('delay'): time.sleep(answer['delay'])\n"
            "    return SimpleNamespace(**answer)\n"
        )
        (site / "agenttools_chatgpt/traffic.py").write_text(
            "import json\nfrom pathlib import Path\n"
            f"RESPONSE = Path({str(self.response)!r})\nGATE_CALLS = Path({str(self.gate_calls)!r})\n"
            "class TrafficGate:\n"
            "    def __init__(self, account): self.account = account\n"
            "    def try_acquire(self, **kwargs): raise AssertionError('capability checks never acquire')\n"
            "    def try_quiesce(self, **kwargs): raise AssertionError('capability checks never quiesce')\n"
            "    def cooldown_until(self):\n"
            "        with GATE_CALLS.open('a') as stream: stream.write(self.account + '\\n')\n"
            "        answer = json.loads(RESPONSE.read_text())\n"
            "        if answer.get('broken_gate'): raise OSError('private state error')\n"
            "        return answer.get('cooldown', 0.0)\n"
        )
        self.env = {**os.environ, "HOME": str(self.home)}

    @staticmethod
    def _package(site, name):
        directory = site / name
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "__init__.py").write_text("")

    def write(self, **answer):
        self.response.parent.mkdir(parents=True, exist_ok=True)
        self.response.write_text(json.dumps(answer))

    def recorded(self):
        if not self.calls.exists():
            return []
        return [json.loads(line) for line in self.calls.read_text().splitlines()]

    def bridge(self, account="home", *, open_tab=False, extra_env=None):
        argv = [str(BRIDGE), account, "19226", "0.2"]
        if open_tab:
            argv.append("--open-tab")
        done = subprocess.run(argv, env={**self.env, **(extra_env or {})},
                              capture_output=True, text=True, timeout=8)
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout), done

    def relogin(self, *args, marker=False):
        path = self.home / ".local/state/ubuntu-tweaks/chatgpt-guardian-glide-login"
        if marker:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("2026-11-20T00:00:00Z glide.vc\n")
        env = {**self.env, "CHATGPT_RELOGIN_DEVTOOLS_PORT": "1",
               "CHATGPT_RELOGIN_DOMAIN": "gmail.com",
               "CHATGPT_RELOGIN_ACCOUNT": "home" if "--refuse-other" in args else "glide.vc",
               "CHATGPT_RELOGIN_PROBE_TIMEOUT": "0.2",
               "CHATGPT_RELOGIN_ACCOUNT_TIMEOUT": "0.05",
               "CHATGPT_RELOGIN_POLL": "0.01"}
        return subprocess.run([str(RELOGIN), "check", *args], env=env,
                              capture_output=True, text=True, timeout=8)


@pytest.fixture
def runtime(tmp_path):
    return Runtime(tmp_path)


@pytest.mark.parametrize("account", ["home", "glide.vc"])
def test_bridge_binds_account_and_delegates_optional_open(runtime, account):
    answer, _ = runtime.bridge(account, open_tab=True)
    assert answer == {"kind": "account", "domain": "gmail.com", "reason": ""}
    assert runtime.recorded() == [{"account": account, "port": 19226, "budget": 0.2, "open_tab": True}]


def test_bridge_uses_isolated_runtime_and_emits_only_domain(runtime, tmp_path):
    poison = tmp_path / "poison/pmlib"
    poison.mkdir(parents=True)
    (poison / "__init__.py").write_text("raise RuntimeError('caller package was imported')\n")
    runtime.write(kind="account", domain="gmail.com", reason="", email="private@example.invalid",
                  access_token="not-a-real-token")
    answer, done = runtime.bridge(extra_env={"PYTHONPATH": str(poison.parent)})
    assert answer == {"kind": "account", "domain": "gmail.com", "reason": ""}
    assert "private@" not in done.stdout + done.stderr
    assert "not-a-real-token" not in done.stdout + done.stderr
    assert len(runtime.recorded()) == 1


@pytest.mark.parametrize("reason", EXPECTED_WAIT)
def test_expected_admission_deferral_stays_unavailable(runtime, reason):
    runtime.write(kind="unavailable", domain="", reason=reason)
    answer, _ = runtime.bridge()
    assert answer == {"kind": "unavailable", "domain": "", "reason": reason}


@pytest.mark.parametrize("cooldown,reason", [(0.0, "site-refused"), (4102444800.0, "backend-cooldown")])
def test_first_http_refusal_reads_existing_shared_deadline(runtime, cooldown, reason):
    runtime.write(kind="unavailable", domain="", reason="site-refused", cooldown=cooldown)
    answer, _ = runtime.bridge()
    assert answer["kind"] == "unavailable" and answer["reason"] == reason
    assert len(runtime.recorded()) == 1, "classifying pressure must not repeat the browser probe"


@pytest.mark.parametrize("answer", [
    {"kind": "unavailable", "domain": "", "reason": "site-refused", "broken_gate": True},
    {"kind": "account", "domain": "gmail.com", "failure": True},
    {"kind": "unexpected", "domain": "gmail.com"},
])
def test_broken_runtime_or_response_never_becomes_signed_out(runtime, answer):
    runtime.write(**answer)
    result, done = runtime.bridge()
    assert result["kind"] == "unavailable"
    assert result["reason"] not in EXPECTED_WAIT
    assert "private" not in done.stdout + done.stderr


def test_missing_paired_runtime_is_dependency_failure(runtime):
    runtime.python.unlink()
    answer, _ = runtime.bridge()
    assert answer["kind"] == "unavailable"
    assert answer["reason"] == "probe-runtime-unavailable"
    assert runtime.recorded() == []


@pytest.mark.parametrize("args,marker,code", [
    ((), True, 0),
    ((), False, 1),
    (("--live",), True, 1),
    (("--refuse-other",), False, 0),
])
def test_relogin_retains_marker_live_and_refuse_other_rules_under_pressure(runtime, args, marker, code):
    runtime.write(kind="unavailable", domain="", reason="backend-cooldown")
    done = runtime.relogin(*args, marker=marker)
    assert done.returncode == code, done.stdout + done.stderr
    assert "signed out" not in done.stdout.lower()
    assert "port 1" not in done.stdout.lower()
    assert "wait" in done.stdout.lower() or "temporar" in done.stdout.lower()
    calls = runtime.recorded()
    assert calls
    expected = "home" if "--refuse-other" in args else "glide.vc"
    assert {call["account"] for call in calls} == {expected}


def test_relogin_still_refuses_an_observed_other_account(runtime):
    runtime.write(kind="account", domain="other.invalid", reason="")
    done = runtime.relogin("--refuse-other", marker=True)
    assert done.returncode == 1
    assert "other.invalid" in done.stdout and "gmail.com" in done.stdout
    assert "@" not in done.stdout


def _login_function():
    source = INSTALL.read_text()
    begin = source.index("login_state()")
    end = source.index("\n}\n", begin) + 3
    return source[begin:end]


@pytest.mark.parametrize("kind,reason,expected", [
    ("account", "", "yes"),
    ("signed-out", "", "no"),
    ("unavailable", "backend-cooldown", "waiting"),
    ("unavailable", "no-devtools", "unreachable"),
    ("unavailable", "traffic-state-unavailable", "probe-failed"),
    ("unavailable", "traffic-busy", "waiting"),
    ("unavailable", "unreadable-answer", "unconfirmed"),
    ("unavailable", "site-refused", "unconfirmed"),
])
def test_installer_classifies_auth_wait_and_dependency_separately(runtime, kind, reason, expected):
    runtime.write(kind=kind, domain="gmail.com" if kind == "account" else "", reason=reason)
    program = 'here=$1\nvpy=$2\n' + _login_function() + '\nlogin_state home 19226\n'
    done = subprocess.run(["bash", "-c", program, "probe-test", str(MODULE), str(runtime.python)],
                          env=runtime.env, capture_output=True, text=True, timeout=8)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == expected
    assert {call["account"] for call in runtime.recorded()} == {"home"}


def test_explicit_signed_out_kind_is_kept_with_pms_human_reason(runtime):
    runtime.write(kind="signed-out", domain="", reason="chatgpt.com session reports no user")
    answer, _ = runtime.bridge()
    assert answer == {"kind": "signed-out", "domain": "", "reason": ""}


def test_profile_status_binds_each_workspace_to_its_own_account(runtime):
    done = subprocess.run([str(MODULE / "profile-sync"), "status"], env=runtime.env,
                          capture_output=True, text=True, timeout=8)
    assert done.returncode == 0, done.stdout + done.stderr
    assert {(call["account"], call["port"]) for call in runtime.recorded()} == {("home", 9226), ("glide.vc", 9223)}


@pytest.mark.parametrize("missing", [False, True])
def test_revive_never_falls_back_to_a_raw_open_during_a_hold_or_dependency_failure(runtime, missing):
    from test_revive import FakeDevTools

    runtime.write(kind="unavailable", domain="", reason="backend-cooldown")
    if missing:
        runtime.python.unlink()
    browser = FakeDevTools([{"type": "page", "url": "chrome://newtab/"}])
    try:
        env = {**runtime.env, "REVIVE_SYSTEMCTL": "/bin/true", "REVIVE_PYTHON": sys.executable,
               "CHATGPT_REVIVE_DEVTOOLS_PORT": str(browser.port),
               "REVIVE_TAB_WAIT": "0", "REVIVE_TAB_SETTLE": "0"}
        done = subprocess.run([str(MODULE / "revive"), "after-browser", "glide"], env=env,
                              capture_output=True, text=True, timeout=8)
        assert done.returncode == 0, done.stdout + done.stderr
        assert browser.created == [], "revive itself must never issue /json/new"
        if missing:
            assert "probe is unavailable" in done.stdout and runtime.recorded() == []
        else:
            assert "waiting" in done.stdout
            assert [(call["account"], call["open_tab"]) for call in runtime.recorded()] == [("glide.vc", True)]
    finally:
        browser.close()


@pytest.mark.parametrize("value", [
    {"kind": "account", "domain": "private@example.invalid", "reason": ""},
    {"kind": "unavailable", "domain": "", "reason": []},
    {"kind": [], "domain": "", "reason": ""},
])
def test_relogin_rejects_malformed_bridge_output_without_identity_or_traceback(monkeypatch, value):
    import runpy
    from types import SimpleNamespace

    loaded = runpy.run_path(str(RELOGIN), run_name="probe_fixture")
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs:
                        SimpleNamespace(returncode=0, stdout=json.dumps(value)))
    result = loaded["probe"](1, 0.2, account="home")
    assert result.kind == "unavailable" and result.reason == "why_dependency"


def _runtime_install():
    path = os.environ.get("DOTFILES_RUNTIME_INSTALL")
    if not path:
        pytest.skip("native-scanner integration exists only in the preserved runtime installer")
    return Path(path)


@pytest.mark.parametrize("failure", ["", "signed-out", "probe-failed", "private-display"])
@pytest.mark.parametrize("check_code", [0, 1, 3])
def test_runtime_waiting_preserves_policy_without_fresh_setup_and_keeps_real_failures(runtime, failure, check_code):
    source = _runtime_install().read_text()
    begin = source.index("native_home_ready()")
    end = source.index("# -- account diagnostics", begin)
    script = """signed_out=(); unreachable=(); probe_failed=(); login_unconfirmed=(); login_held=(); down=(); login_waiting=(home)
desktop_browser=0
native_stall_home=true
is_active() { return 1; }
progress() { :; }
native_setup() { printf 'native_setup:%s\\n' "$*" >> "$NATIVE_CALLS"; if [ "${1:-}" = --check ]; then if [ "$NATIVE_CHECK_CODE" = 3 ]; then echo "drift: fixture configuration"; fi; return "$NATIVE_CHECK_CODE"; fi; }
"""
    if failure == "signed-out":
        script += "signed_out=(home)\n"
    elif failure == "probe-failed":
        script += "probe_failed=(home)\n"
    elif failure == "private-display":
        script += "desktop_browser=1\n"
    calls = runtime.response.parent / "native-calls"
    script += source[begin:end] + 'printf "native_result=%s:%s\\nnative_detail=%s\\n" "$native_error" "$native_deferred" "${native_detail:-}"\n'
    done = subprocess.run(["bash", "-c", script],
                          env={**runtime.env, "NATIVE_CALLS": str(calls), "NATIVE_CHECK_CODE": str(check_code)},
                          capture_output=True, text=True, timeout=8)
    assert done.returncode == 0, done.stdout + done.stderr
    assert calls.read_text().splitlines() == ["native_setup:--disable-only", "native_setup:--check"], \
        "waiting preserves policy, checks actual state, and never grants or refreshes consent"
    assert f"native_result={int(check_code == 1)}:{int(check_code == 3)}" in done.stdout
    if not failure and check_code != 1:
        assert "shared admission" in done.stdout
    if not failure and check_code == 3:
        assert "native_detail=shared admission is waiting; fixture configuration" in done.stdout
    if not failure and check_code == 1:
        assert "shared admission" not in done.stdout


@pytest.mark.parametrize("scenario,disabled", [
    ("same", False), ("option-off", True), ("revoked", True), ("changed", True), ("unknown", False),
])
def test_runtime_early_disable_only_preserves_matching_consent_and_obeys_explicit_policy(tmp_path, scenario, disabled):
    import runpy
    from types import SimpleNamespace

    helper = _runtime_install().with_name("native-stall-setup")
    loaded = runpy.run_path(str(helper), run_name="native_fixture")
    scanner = object.__new__(loaded["Scanner"])
    scanner.enabled = scenario != "option-off"
    scanner.managed = lambda: True
    calls = []
    scanner.disable = lambda: calls.append("disable") or 0
    scanner.env_file = tmp_path / "home.env"
    scanner.log = SimpleNamespace(record=lambda *args, **kwargs: None)
    scanner.validate_private = lambda: None
    scanner.matches = lambda *args: scenario != "changed"

    def principal():
        if scenario == "unknown":
            raise loaded["Problem"]("unavailable fixture")
        return None if scenario == "revoked" else "test@example.invalid"

    scanner.principal = principal
    assert scanner.disable_only() == 0
    assert calls == (["disable"] if disabled else [])


@pytest.mark.parametrize("mode,expected", [("broken", "unavailable"), ("unisolated", "unavailable"), ("alias", "account")])
def test_managed_child_entry_never_spawns_another_process(runtime, monkeypatch, mode, expected):
    import runpy
    from types import SimpleNamespace

    loaded = runpy.run_path(str(BRIDGE), run_name="managed_fixture")
    scope = loaded["run_managed"].__globals__
    prefix = runtime.directory
    if mode == "broken":
        prefix = runtime.home / "missing-venv"
    elif mode == "alias":
        prefix = runtime.home / "venv-alias"
        prefix.symlink_to(runtime.directory, target_is_directory=True)
    scope["sys"] = SimpleNamespace(prefix=str(prefix), flags=SimpleNamespace(isolated=mode != "unisolated"))
    scope["managed_probe"] = lambda args: {"kind": "account", "domain": "gmail.com", "reason": ""}
    monkeypatch.setenv("HOME", str(runtime.home))
    calls = []

    def child(*args, **kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=0, stdout='{"kind":"unavailable","domain":"","reason":"probe-runtime-unavailable"}')

    monkeypatch.setattr(subprocess, "run", child)
    args = SimpleNamespace(account="home", port=19226, budget=0.2, open_tab=False, managed_child=True)
    answer = loaded["run_managed"](args)
    assert calls == [], "a managed child must return a verdict, never start a second child"
    assert answer["kind"] == expected


def test_singleton_owner_check_keeps_its_local_hostname_dependency(tmp_path, monkeypatch):
    import runpy
    import socket

    loaded = runpy.run_path(str(RELOGIN), run_name="singleton_fixture")
    (tmp_path / "SingletonLock").symlink_to(socket.gethostname() + "-12345")
    calls = []
    monkeypatch.setattr(os, "kill", lambda pid, signal: calls.append((pid, signal)))
    assert loaded["singleton_owner_alive"](tmp_path)
    assert calls == [(12345, 0)]


def _account_wait_fixture(monkeypatch, reasons):
    import runpy
    from types import SimpleNamespace

    loaded = runpy.run_path(str(RELOGIN), run_name="wait_fixture")
    scope = loaded["await_account"].__globals__
    now = [0.0]
    calls = []
    answers = iter(reasons)

    def probe(_port, budget, **options):
        calls.append((now[0], budget, options))
        reason = next(answers, "traffic-busy")
        value = {"kind": "unavailable", "reason": reason} if reason else {"kind": "account", "domain": "gmail.com"}
        return loaded["_bridge_answer"](value)

    scope["probe"] = probe
    scope["time"] = SimpleNamespace(monotonic=lambda: now[0], sleep=lambda seconds: now.__setitem__(0, now[0] + seconds))
    settings = SimpleNamespace(port=1, account="home", account_timeout=3.0, probe_timeout=40.0, poll=1.0)
    return loaded, settings, now, calls


@pytest.mark.parametrize("reason", ["traffic-busy", "traffic-spacing", "operation-settling"])
def test_short_admission_deferral_retries_within_one_account_deadline(monkeypatch, reason):
    loaded, settings, now, calls = _account_wait_fixture(monkeypatch, [reason, ""])
    answer = loaded["await_account"](settings, open_tab=True)
    assert answer.kind == "account" and answer.domain == "gmail.com"
    assert now[0] == 1.0
    assert [call[1] for call in calls] == [3.0, 2.0]
    assert all(call[2] == {"account": "home", "open_tab": True} for call in calls)


def test_backend_hold_is_immediate_but_persistent_contention_cannot_reset_budget(monkeypatch):
    loaded, settings, now, calls = _account_wait_fixture(monkeypatch, ["backend-cooldown"])
    answer = loaded["await_account"](settings, open_tab=True)
    assert answer.raw_reason == "backend-cooldown"
    assert now[0] == 0.0 and len(calls) == 1
    loaded, settings, now, calls = _account_wait_fixture(monkeypatch, [])
    answer = loaded["await_account"](settings, open_tab=True)
    assert answer.raw_reason == "traffic-busy"
    assert now[0] == 3.0 and len(calls) == 3
    assert [call[1] for call in calls] == [3.0, 2.0, 1.0]


def test_live_check_can_request_an_admitted_missing_tab(monkeypatch):
    import runpy
    from types import SimpleNamespace

    loaded = runpy.run_path(str(RELOGIN), run_name="live_fixture")
    scope = loaded["cmd_check_live"].__globals__
    calls = []

    def probe(_port, _budget, **options):
        calls.append(options)
        return loaded["Probe"]("account", "glide.vc")

    scope["probe"] = probe
    settings = SimpleNamespace(port=1, account="glide.vc", domain="glide.vc", account_timeout=1.0,
                               probe_timeout=0.5, poll=0.1, say=lambda *_args, **_kwargs: "ok")
    assert loaded["cmd_check_live"](settings) == 0
    assert calls == [{"account": "glide.vc", "open_tab": True}]


def test_refuse_other_does_not_silently_pair_home_gate_with_glide_defaults(tmp_path, monkeypatch):
    import runpy

    loaded = runpy.run_path(str(RELOGIN), run_name="default_fixture")
    scope = loaded["main"].__globals__
    monkeypatch.setattr(os, "environ", {"HOME": str(tmp_path)})
    seen = []
    scope["cmd_check_refuse_other"] = lambda settings: seen.append((settings.account, settings.port, settings.domain)) or 0
    assert loaded["main"](["check", "--refuse-other"]) == 0
    assert seen == [("glide.vc", 9223, "glide.vc")]


def test_large_configured_probe_budget_is_capped_without_becoming_dependency_failure(runtime):
    done = subprocess.run([str(BRIDGE), "home", "19226", "120"], env=runtime.env,
                          capture_output=True, text=True, timeout=8)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout)["kind"] == "account"
    assert runtime.recorded()[0]["budget"] == 90.0


@pytest.mark.parametrize("account,expected", [(None, "home"), ("glide.vc", "glide.vc")])
def test_legacy_refuse_other_with_explicit_port_and_domain_keeps_home_binding(tmp_path, monkeypatch, account, expected):
    import runpy

    loaded = runpy.run_path(str(RELOGIN), run_name="legacy_fixture")
    scope = loaded["main"].__globals__
    env = {"HOME": str(tmp_path), "CHATGPT_RELOGIN_DEVTOOLS_PORT": "9306", "CHATGPT_RELOGIN_DOMAIN": "gmail.com"}
    if account is not None:
        env["CHATGPT_RELOGIN_ACCOUNT"] = account
    monkeypatch.setattr(os, "environ", env)
    seen = []
    scope["cmd_check_refuse_other"] = lambda settings: seen.append((settings.account, settings.port, settings.domain)) or 0
    assert loaded["main"](["check", "--refuse-other"]) == 0
    assert seen == [(expected, 9306, "gmail.com")]


def test_tiny_final_retry_budget_preserves_the_last_known_admission_wait(monkeypatch):
    loaded, settings, now, calls = _account_wait_fixture(monkeypatch, ["traffic-busy"])
    settings.account_timeout = 1.02
    answer = loaded["await_account"](settings, open_tab=True)
    assert answer.raw_reason == "traffic-busy"
    assert len(calls) == 1 and now[0] == 1.0
    assert calls[0][1] == 1.02


def _capability_check(runtime):
    return subprocess.run([str(BRIDGE), "--runtime-check"], env=runtime.env,
                          capture_output=True, text=True, timeout=8)


def test_paired_runtime_capability_check_has_no_browser_or_gate_operation(runtime):
    done = _capability_check(runtime)
    assert done.returncode == 0 and done.stdout.strip() == "ready", done.stdout + done.stderr
    assert runtime.recorded() == [] and not runtime.gate_calls.exists()
    assert not (runtime.home / ".local/state/agent-tools/chatgpt-traffic").exists()


@pytest.mark.parametrize("failure", ["old-pm", "missing-gate", "broken-venv"])
def test_runtime_capability_check_rejects_incompatible_pair_without_transport(runtime, failure):
    if failure == "old-pm":
        (runtime.site / "pmlib/chatgpt_control/login_probe.py").write_text(
            "def probe(port, budget, *, open_tab=False): raise AssertionError('must not execute')\n")
    elif failure == "missing-gate":
        (runtime.site / "agenttools_chatgpt/traffic.py").unlink()
    else:
        runtime.python.unlink()
    done = _capability_check(runtime)
    assert done.returncode == 1 and done.stdout.strip() == "unavailable", done.stdout + done.stderr
    assert runtime.recorded() == [] and not runtime.gate_calls.exists()


@pytest.mark.parametrize("compatible", [False, True])
def test_installer_structural_check_reports_pair_capability_without_auth(runtime, fake_bin, compatible):
    if not compatible:
        (runtime.site / "pmlib/chatgpt_control/login_probe.py").write_text(
            "def probe(port, budget, *, open_tab=False): raise AssertionError('must not execute')\n")
    done = install_run(runtime.home, fake_bin, "--check")
    assert done.returncode == 3, done.stdout + done.stderr  # Other uninstalled components still drift.
    assert ("paired sign-in probe API" in done.stdout) is not compatible
    assert runtime.recorded() == [] and not runtime.gate_calls.exists()


def test_unreadable_shared_deadline_actually_reaches_the_gate(runtime):
    runtime.write(kind="unavailable", domain="", reason="site-refused", broken_gate=True)
    answer, _ = runtime.bridge()
    assert answer["kind"] == "unavailable" and answer["reason"] not in EXPECTED_WAIT
    assert runtime.gate_calls.read_text().splitlines() == ["home"]
    assert len(runtime.recorded()) == 1


def _fresh_profile_fixture(monkeypatch, timeout=None, preflight_delay=0.0):
    import runpy
    from types import SimpleNamespace

    loaded = runpy.run_path(str(MODULE / "profile-sync"), run_name="fresh_profile_fixture")
    scope = loaded["ask_account"].__globals__
    relogin = scope["relogin"]
    now, opened, identity_times = [0.0], [], []
    clock = SimpleNamespace(monotonic=lambda: now[0], sleep=lambda seconds: now.__setitem__(0, now[0] + seconds))
    scope["time"] = clock
    relogin.time = clock
    monkeypatch.delenv("CHATGPT_RELOGIN_ACCOUNT_TIMEOUT", raising=False)
    if timeout is not None:
        monkeypatch.setenv("CHATGPT_RELOGIN_ACCOUNT_TIMEOUT", str(timeout))

    def probe(_port, budget, *, account, open_tab=False):
        assert account == "home" and budget > 0
        if now[0] < preflight_delay:
            return relogin.Probe("unavailable", reason="why_port", raw_reason="no-devtools")
        if not open_tab and not opened:
            return relogin.Probe("unavailable", reason="why_tab", raw_reason="no-chatgpt-tab")
        if not opened:
            opened.append(now[0])
        if now[0] < opened[0] + 65.0:
            return relogin.Probe("unavailable", reason="why_wait", raw_reason="operation-settling")
        identity_times.append(now[0])
        return relogin.Probe("account", "gmail.com")

    relogin.probe = probe
    settings = SimpleNamespace(port=1, account="home", domain="glide.vc", account_timeout=timeout or 30.0,
                               probe_timeout=40.0, poll=1.0, say=lambda key, **_kwargs: key)
    return loaded, settings, now, opened, identity_times


@pytest.mark.parametrize("preflight_delay", [0.0, 2.0])
def test_default_profile_sync_allows_one_fresh_navigation_lease_before_identity(monkeypatch, preflight_delay):
    loaded, settings, now, opened, identity_times = _fresh_profile_fixture(monkeypatch, preflight_delay=preflight_delay)
    answer, confirmed, _ = loaded["judge"](settings, "gmail.com", "en")
    assert confirmed and answer.domain == "gmail.com"
    assert opened == [preflight_delay] and identity_times == [preflight_delay + 65.0]
    assert now[0] <= 95.0


@pytest.mark.parametrize("timeout", [5.0, 30.0])
def test_explicit_profile_deadline_stays_unconfirmed_without_early_identity(monkeypatch, timeout):
    loaded, settings, now, opened, identity_times = _fresh_profile_fixture(monkeypatch, timeout)
    answer, confirmed, _ = loaded["judge"](settings, "gmail.com", "en")
    assert not confirmed and answer.raw_reason == "operation-settling"
    assert opened == [0.0] and identity_times == []
    assert now[0] <= timeout


def test_bridge_waits_for_short_admission_inside_one_budget_and_stops_on_backend_hold(monkeypatch):
    import runpy
    from types import SimpleNamespace

    loaded = runpy.run_path(str(BRIDGE), run_name="admission_wait_fixture")
    scope = loaded["wait_for_admission"].__globals__
    now, calls = [0.0], []
    scope["time"] = SimpleNamespace(monotonic=lambda: now[0], sleep=lambda seconds: now.__setitem__(0, now[0] + seconds))

    def probe(args):
        calls.append((now[0], args.budget))
        return loaded["unavailable"]("traffic-spacing") if now[0] < 4.0 else {"kind": "account", "domain": "gmail.com", "reason": ""}

    scope["managed_probe"] = probe
    args = SimpleNamespace(account="home", port=1, budget=80.0, open_tab=True, wait_admission=True)
    assert loaded["wait_for_admission"](args)["kind"] == "account"
    assert now[0] == 4.0 and calls == [(float(t), 80.0 - t) for t in range(5)]
    scope["managed_probe"] = lambda _args: loaded["unavailable"]("backend-cooldown")
    assert loaded["wait_for_admission"](args)["reason"] == "backend-cooldown"
    assert now[0] == 4.0


@pytest.mark.parametrize("value", ["nan", "inf", "-inf"])
def test_nonfinite_account_budget_is_a_configuration_error(tmp_path, value):
    import runpy

    loaded = runpy.run_path(str(RELOGIN), run_name="finite_fixture")
    with pytest.raises(loaded["ConfigError"], match="positive.*finite"):
        loaded["load_settings"]({"HOME": str(tmp_path), "CHATGPT_RELOGIN_ACCOUNT_TIMEOUT": value})


@pytest.mark.parametrize("active,enabled,deferred", [(True, True, False), (True, False, True), (False, True, True)])
def test_installer_wait_is_pending_until_sender_is_enabled_and_active(runtime, active, enabled, deferred):
    source = INSTALL.read_text()
    begin = source.index("signed_out=()", source.index("# logins live in the browser profiles"))
    end = source.index("# The home guardian refuses", begin)
    prelude = f"""workspaces=(home)
declare -A ws_unit=([home]=home) ws_port=([home]=19226)
login_attempts=1
login_wait=0
hold_profile() {{ return 0; }}
release_profile() {{ :; }}
login_state() {{ echo waiting; }}
home_browser_on_desktop() {{ return 1; }}
is_active() {{ return {0 if active else 1}; }}
is_enabled() {{ return {0 if enabled else 1}; }}
"""
    script = prelude + source[begin:end] + 'printf "deferred=%s\\n" "${login_deferred[*]}"\n'
    done = subprocess.run(["bash", "-c", script], env=runtime.env, capture_output=True, text=True, timeout=5)
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.strip() == ("deferred=home" if deferred else "deferred=")
