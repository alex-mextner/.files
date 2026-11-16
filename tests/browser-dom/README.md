# Offline browser-login contract

These tests execute the producer’s JavaScript in synthetic DOM pages. They do not open a browser, contact RuTracker, authenticate an account, or use real credentials.

From the repository root, provision the exact locked dependency and run the required test command:

```sh
npm ci --prefix tests/browser-dom --ignore-scripts --no-audit --no-fund
python3 tests/run_pc_login_dom.py
```

Node 18 or later and Python 3.11 or later are required. The runner requires jsdom 26.1.0, executes every DOM case, includes the PC producer fixture when present, and fails if a required dependency is missing or any test skips. `npm ci` is the only command above that downloads test dependencies; install scripts, audits and funding requests are disabled.

An existing exact jsdom installation can be reused without downloading anything by setting `RUTRACKER_JSDOM_PATH` to its `node_modules/jsdom` directory. The fixture locates the PC producer in the dotfiles repository and the host bridge in the Home Assistant repository. `RUTRACKER_LOGIN_PRODUCER` is available for explicit private before/after candidate comparisons.

This command verifies synthetic browser behavior only. It is separate from live-provider acceptance and does not enable provider access.

An unauthenticated page without a definite refusal remains unconfirmed for up to the 25-second evidence window. The producer does not label that state as a wrong password or infer an earlier rejection from an unchanged login form. Live provider rejection semantics remain unverified.

Credential lookup preserves the original supported field order: `login_username`, `username`, `user`, email, then text; the password order is `login_password`, `password`, then password type. Username and submit lookup follows the selected password form’s native owner, including external controls with a matching form attribute. Native submit/image controls follow document order and the selected form’s owner, including default buttons and unnamed image inputs. Credential input uses focus and the native value setter before the ordinary input/change events. After these events, both credential fields must still share a current form owner. Submit lookup uses that form and its current controls, so the events may enable, replace or move them. If no native submit/image control exists, an enabled same-form `name=login` button control may run its own handler. Controls that remain disabled return `login_submit_disabled` without submission. Only a form with no matching controls uses the original callable `form.submit` or password Enter fallback. Authentication evidence must reach the accepted forum URL; a marker that remains on `login.php` stays unconfirmed within the same bounded wait. A missing browser command or a failed open returns a typed refusal before page evaluation or cookie access.

## Authenticated session headers

A successful browser authentication snapshot now includes `navigator.userAgent` from the same DOM evaluation as the account evidence. The producer validates it as a nonempty printable ASCII header of at most 1024 characters before exporting cookies; the HA consumer applies the same validation. These checks treat the value as untrusted header data. They do not establish that a provider will accept the subsequent HTTP client or solve a Cloudflare refusal.

The pure `ha_rutracker_browser_auth.py` helper lives beside the selected host producer and imports only Python's `json` and `re` modules. Both the PC producer and the mirrored HA host producer use the same helper bytes. The fixture loads that sibling explicitly and discards any helper cached from another checkout; no new runtime dependency or browser/CDP transport is introduced.

The HA authentication fixture uses temporary files and synthetic HTTP responses to verify one atomic cookie/User-Agent record, unchanged preferences, preservation of the previous session after incomplete login, legacy cookie-file compatibility, and one request snapshot across search and direct-topic resolution. The normal HTTP-login path exports the User-Agent it actually supplied. `dl.php` links still resolve through the existing topic-to-magnet path; there is no new tracker file-download or browser-search fallback. All existing DOM refusal, account, form ownership, timeout and reentrancy controls remain in the required suite.
