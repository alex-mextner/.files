"""A paired-runtime process double for existing lifecycle tests.

The executable implements session-probe's isolated child boundary, using only
a test-owned loopback fixture endpoint. PM's browser transport and admission
are tested in PM; test_session_probe separately exercises a real isolated venv.
"""
import json
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

CHILD = '''import json, sys, urllib.request
from urllib.error import URLError
from urllib.parse import urlencode
args = sys.argv[sys.argv.index("-B") + 2:]
account, port, budget = args[:3]
query = urlencode(dict(account=account, budget=budget, open=int("--open-tab" in args)))
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
try:
    with opener.open("http://127.0.0.1:" + port + "/fixture/session?" + query, timeout=float(budget)) as reply:
        value = json.load(reply)
except TimeoutError:
    value = dict(kind="unavailable", domain="", reason="unreadable-answer")
except (OSError, ValueError):
    value = dict(kind="unavailable", domain="", reason="no-devtools")
print(json.dumps(value))
'''


def install_paired_runtime(home):
    python = Path(home) / ".local/share/agent-tools/chatgpt-guardian-venv/bin/python"
    python.parent.mkdir(parents=True, exist_ok=True)
    python.write_text("#!" + sys.executable + "\n" + CHILD)
    python.chmod(0o700)


def fixture_reply(owner, path):
    """Map a lifecycle test's existing scenario to the PM public verdict."""
    query = parse_qs(urlparse(path).query)
    owner.probes.append({"account": query["account"][0], "open_tab": query["open"][0] == "1"})
    if owner.hang:
        return None
    valid = any(tab.get("type") == "page" and urlparse(tab.get("url", ""))._replace(path="", query="", fragment="").geturl()
                == "https://chatgpt.com" for tab in owner.tabs)
    if not valid:
        if query["open"][0] == "1" and owner.can_open_tab:
            owner.tabs.append({"type": "page", "url": "https://chatgpt.com/"})
            owner.settling_until = owner.now() + 65.0
            return {"kind": "unavailable", "domain": "", "reason": "operation-settling"}
        return {"kind": "unavailable", "domain": "", "reason": "no-chatgpt-tab"}
    if owner.now() < owner.settling_until:
        return {"kind": "unavailable", "domain": "", "reason": "operation-settling"}
    owner.identity_reads.append(owner.now())
    if owner.raw is not None:
        return json.loads(owner.raw)
    value = owner.answer
    if isinstance(value, dict):
        if value.get("state") == "user":
            return {"kind": "account", "domain": value.get("domain", ""), "reason": ""}
        if value.get("state") == "none":
            return {"kind": "signed-out", "domain": "", "reason": ""}
    return {"kind": "unavailable", "domain": "", "reason": "unreadable-answer"}
