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
