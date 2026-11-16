"""Pure RuTracker browser-login script and authenticated User-Agent validation."""

from __future__ import annotations

import json
import re


def valid_user_agent(value: object) -> bool:
    """Accept a bounded nonempty header without controls or leading/trailing space."""
    return (
        isinstance(value, str)
        and value == value.strip()
        and re.fullmatch(r"[\x20-\x7e]{1,1024}", value) is not None
    )


def _browser_login_script(username: str, password: str | None = None) -> str:
    prefix = f"""(() => {{
  const q = (selector, root = document) => [...document.querySelectorAll(selector)]
    .find(element => root === document || element.form === root);
  const expected = {json.dumps(username)};
  const account = q('#logged-in-username');
  const pass = q('input[name="login_password"]') ||
    q('input[name="password"]') || q('input[type="password"]');
  const matches = account?.textContent.trim().toLowerCase() === expected.toLowerCase();
  const trustedHost = /(^|\\.)rutracker\\.org$/.test(location.hostname);
  const acceptedUrl = !location.pathname.endsWith("/login.php");
  const challenge = /Just a moment|Attention Required|Verify you are human/i
    .test(document.title);
"""
    if password is None:
        action = """  const logout = q('a[href*="logout"], form[action*="logout"]');
  return {
    authenticated: trustedHost && acceptedUrl && !pass &&
      !!(matches || (!account && logout)),
    wrong_account: !!account && !matches,
    challenge,
    user_agent: navigator.userAgent,
    url: location.href,
    title: document.title
  };"""
    else:
        action = f"""  if (!trustedHost) return {{ ok: false, reason: "unexpected_host" }};
  if (challenge) return {{ ok: false, reason: "challenge_required" }};
  if (account && !matches) return {{ ok: false, reason: "different_account_active" }};
  if (!pass && matches) return {{ ok: true, existing: true }};
  let form = pass?.form;
  const user = q('input[name="login_username"]', form) ||
    q('input[name="username"]', form) || q('input[name="user"]', form) ||
    q('input[type="email"]', form) || q('input[type="text"]', form);
  if (!user || !pass || !form || user.form !== form) {{
    return {{ ok: false, reason: "login_form_not_found" }};
  }};
  const setValue = (element, value) => {{
    element.focus();
    const descriptor = Object.getOwnPropertyDescriptor(
      HTMLInputElement.prototype, "value");
    if (descriptor && descriptor.set) {{
      descriptor.set.call(element, value);
    }} else {{
      element.value = value;
    }}
    for (const type of ["input", "change"]) {{
      element.dispatchEvent(new Event(type, {{ bubbles: true }}));
    }}
  }};
  setValue(user, expected);
  setValue(pass, {json.dumps(password)});
  form = user.form === pass.form && pass.form;
  if (!form) return {{ ok: false, reason: "login_form_not_found" }};
  const owned = [...document.querySelectorAll('input, button')]
    .filter(element => element.form === form);
  let controls = owned.filter(element => ['submit', 'image'].includes(element.type));
  if (!controls.length) controls = owned.filter(
    element => element.type === 'button' && element.name === 'login');
  const submit = controls.find(element => element.matches(':enabled'));
  if (controls.length && !submit) {{
    return {{ ok: false, reason: "login_submit_disabled" }};
  }};
  if (submit) submit.click();
  else if (typeof form.submit === "function") form.submit();
  else pass.dispatchEvent(new KeyboardEvent("keydown", {{
    key: "Enter", code: "Enter", bubbles: true
  }}));
  return {{ ok: true, existing: false }};"""
    return prefix + action + "\n})()"
