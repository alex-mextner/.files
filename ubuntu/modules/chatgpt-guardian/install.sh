#!/usr/bin/env bash
# chatgpt-guardian profile module (user level, never root): the ChatGPT guardian of agent-tools. It watches
# chats in two DEDICATED, logged-in ordinary Chrome profiles (CDP on loopback) and, with --apply, sends the
# one word "go" to a chat whose latest turn is a verified `Thinking failed`. It works through the ChatGPT web
# UI session of those profiles: no OpenAI API key is created, asked for or stored by this module.
#
#   install.sh           make every fact below true
#   install.sh --plan    read-only: what install is going to do
#   install.sh --check   read-only: exit 0 = all facts hold, 3 = drift (one line each), 1 = the check broke
#   install.sh --print-sync-wrapper   read-only: the text of the profile-sync wrapper (fact 3)
#
# Exit codes (the ubuntu-tweak system-module protocol): 0 ok, 3 drift (--check), 10 needs a manual step
# (the last output line says which), anything else is a failure.
#
# Facts, in order:
#   1. the checkout <dir> of agent-tools exists (cloned from <repo> when missing) and holds the package
#   2. ~/.local/share/agent-tools/chatgpt-guardian-venv has agenttools_chatgpt (+ playwright) identical to the package
#   3. ~/.local/bin/chatgpt-guardian links to the venv's CLI
#      and ~/.local/bin/chatgpt-guardian-profile-sync is a wrapper that runs ./profile-sync with this machine's ports and glide
#      domain; ./profile-sync (copies the ChatGPT sign-in of the dock Chrome into a guardian profile) is OPT-IN: apply writes the
#      wrapper and NEVER runs it, only the owner does (see the header of ./profile-sync)
#   4. Chrome: <chrome> is an executable (chrome = "user": a dpkg -x copy of google-chrome-stable under ~/.local/opt)
#   5. Xvfb, xauth and mcookie (the private displays of glide.vc, and of home when home_private_display is true) are found
#   6. per workspace (home, glide.vc): control token + state exist, the deployment file
#      ~/.config/agent-tools/chatgpt-guardian/<workspace>.json exists (the units' ConditionPathExists), the
#      configured chats are enrolled (an explicit unwatch is respected: only a chat never seen is watched)
#   7. the seven chatgpt-guardian-* units (eight with home_private_display: plus chatgpt-guardian-home-display) and the browsers' lifecycle drop-ins (from the package's own templates)
#      are installed as rendered here, stale per-machine drop-ins (90-pc.conf, 95-port.conf) are gone; displays,
#      browsers and observers are enabled and started; the glide display and both browsers get a 91-revive.conf drop-in and the
#      chatgpt-guardian-revive.timer (every 5 min, ./revive sweep) restarts units that ended `failed`, so an oom-killed browser
#      never leaves its BindsTo= sender stopped; a copied guardian-tunnel.service is gated off (it needs a
#      platform API key)
#   8. each browser profile is logged in to ChatGPT (cannot be declared: reported as a manual step); only then
#      its --apply guardian is enabled and started, because a guardian that meets the login page latches a
#      durable human-challenge stop that only an explicit `resume` clears
#   9. control_pass_dir (option, opt-in): ./control-pass (the 30-minute control pass: control-pass.sh, control-precheck.py, CONTROL_PASS_BRIEF.md)
#      is copied there, the model's refusing tg/slack/mail stubs are written to <dir>/bin-quiet, and guardian-proactive-control.service/.timer
#      are rendered from units/control and the timer is enabled
#  10. audit_timers (option, opt-in): pm-chatgpt-audit-home and pm-chatgpt-audit-glide (service + timer each, from units/audit): `pm chatgpt
#      audit --workspace <account>` every 4 h (home at :10, glide.vc at :40), niced and CPU-capped, started only when ./audit-gate says the
#      account's sender and browser run and no 429 cooldown, global stop or quota latch is live; the timers are enabled
#  11. login_assist (option, opt-in): pm-chatgpt-login-assist@.service/.timer (the templates `pm chatgpt unit` ships, from units/login-assist) and the
#      instance timers pm-chatgpt-login-assist@home and pm-chatgpt-login-assist@glide.vc, enabled: every 2 min `pm chatgpt login-assist --account X`
#      asks whether the account's guardian browser is signed out of ChatGPT; if so it stops that account's guardian units (no restart loop), opens
#      its profile in a window, notifies the owner (desktop notification + Telegram, once per cooldown), waits for the login, says 'login accepted'
#      and starts the units again. Nothing happens for a signed-in account. Needs pm >= 0.13.1 (see pm_package)
#  12. native_stall_home (option, opt-in): the pinned PM source supplies pm-chatgpt-native-stall.service/.timer.
#      native-stall-setup derives a 0600 home.env from the existing home Guardian exact-principal policy and enables
#      that timer only while the policy is enabled. Apply never grants consent. Disabling the option or policy stops
#      only the managed timer, retaining the environment, scan checkpoint and any running oneshot.
#
# Options ([modules.chatgpt-guardian] of profile.toml / machine.toml, JSON in UBUNTU_TWEAK_MODULE_CONFIG):
#   repo        git URL of agent-tools   (default https://git.hyperide.ai/ultrabricks/agent-tools.git)
#   dir         where its checkout lives (default ~/xp/agent-tools)
#   package     the package directory    (default <dir>/lib/agenttools_chatgpt)
#   pm_package  absolute path of a hyper-pm (pm CLI) source tree, e.g. a `git archive` of a committed pm-cli SHA under
#               ~/.local/share/pm-releases/<sha> (default empty: pm is not managed by this module). When set, the venv's hyper-pm
#               is that tree (installed with --no-deps) and ~/.local/bin/pm links to the venv's pm: the approvals worker and the
#               audit units of the guardian run that pm, so a daily apply must not put another one back
#   chrome      absolute path of Chrome, or "user" for the rootless install (default /usr/bin/google-chrome)
#   home_port   DevTools port of the home account browser (default 9226: omp's browser relay owns 9224)
#   glide_port  DevTools port of the glide.vc browser     (default 9223)
#   xvfb        absolute path of Xvfb    (default: /usr/bin/Xvfb, else the chatgpt-native-ha gui-runtime copy)
#   chats_home, chats_glide   lists of https://chatgpt.com/... chat URLs to enrol (default none)
#   home_memory_high, home_memory_max   MemoryHigh / MemoryMax of the home browser unit (defaults 3G / 4G): digits and
#                      one of K M G T, never infinity; high <= max, max >= 1G
#   home_private_display   true / false (default false): run the home browser on its own private Xvfb :112 (unit
#                      chatgpt-guardian-home-display: RuntimeDirectory and Xauthority 0700, -nolisten tcp, 256M hard cap), the
#                      way glide.vc runs on :111. Only then does the home guardian get --private-display, which tells it
#                      that no human window is raised or shared there: a visible desktop never gets the flag. The home login
#                      then cannot be typed into a window of this desktop (a profile that is signed in stays signed in)
#                      Switching it back to false does not remove an installed chatgpt-guardian-home-display unit or any drop-in;
#                      the home browser and guardian then run on their old definition until restarted (apply prints the command)
#   glide_email_domain   email domain the glide.vc ChatGPT account must have (default glide.vc); `relogin` reads it, and the
#                      glide guardian unit passes it to `relogin check --live` (ExecStartPre) as CHATGPT_RELOGIN_DOMAIN
#   home_email_domain  email domain the home ChatGPT account must have (default empty: nothing declared, any account). When set, the home
#                      guardian unit gets CHATGPT_RELOGIN_DOMAIN / CHATGPT_RELOGIN_DEVTOOLS_PORT and an ExecStartPre `relogin check --refuse-other`:
#                      it stops the guardian from starting while the browser shows an account of ANOTHER domain, and never for want of
#                      a chatgpt.com tab or an answer (unlike glide's `check --live`, which needs a tab revive opens for glide only).
#                      Must differ from glide_email_domain. pm login-assist (pm >= 0.13.3, pm-cli#95) reads the same variable from the home unit
#                      and does not accept a login of another domain at its window; an older pm accepts any home account there.
#   control_pass_dir   absolute path (or ~/...) of the directory the control pass runs from and writes its output to (default empty: the
#                      pass is not managed by this module); the units' paths follow it
#   audit_timers       true / false (default false): install the per-account pm audit timers of fact 10; needs a pm that merges a
#                      single account's audit into last-report.json (pm >= 0.10.3, see pm_package)
#   login_assist       true / false (default false): install the login-assist service template and enable its two instance timers (fact 11);
#                      needs pm >= 0.13.1 (pm chatgpt login-assist), see pm_package, and the default home_port/glide_port. Setting it back to false does
#                      NOT disable timers already enabled: systemctl --user disable --now pm-chatgpt-login-assist@home.timer pm-chatgpt-login-assist@glide.vc.timer
#   native_stall_home  true / false (default false): manage the home native-record scanner of fact 12; requires the
#                      pinned PM source to ship its scanner units and home_port 9226. The exact principal stays local
#                      in Guardian policy and ~/.config/pm-native-stall/home.env; no account identity belongs in this profile.
set -Eeuo pipefail

usage() { awk 'NR > 1 { if ($0 !~ /^#/) exit; sub(/^# ?/, ""); print }' "$0"; }

mode=install
case "${1:-}" in
  --check) mode=check ;;
  --plan) mode=plan ;;
  --print-sync-wrapper) mode=wrapper ;;
  "") ;;
  -h|--help) usage; exit 0 ;;
  *) echo "usage: $0 [--plan|--check|--print-sync-wrapper]" >&2; exit 2 ;;
esac

# Owner policy requires unique private /tmp logs at startup and completion, retained for inspection.
# Fixtures remove their exact per-run logs; this installer never prunes another run's diagnostics.
# Logs omit policy, credentials and environment values. Inability to create a log stops operational work.
log_started=$SECONDS
log_dir=$(umask 077; mktemp -d /tmp/chatgpt-guardian-install-XXXXXXXX)
log_file="$log_dir/run.log"
(umask 077; : > "$log_file")
exec 3>>"$log_file"
log_stage=initialization
terminal_message=
progress() {
  log_stage=$1
  local line
  line="$(date -u +%Y-%m-%dT%H:%M:%SZ) stage=$log_stage mode=$mode elapsed=$((SECONDS-log_started))"
  printf '%s\n' "$line" >&3
  printf 'chatgpt-guardian: %s\n' "$log_stage" >&2
}
finish_log() {
  local rc=$?
  trap - EXIT
  printf '%s stage=complete mode=%s returncode=%s elapsed=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$mode" "$rc" "$((SECONDS-log_started))" >&3
  printf 'chatgpt-guardian result: %s; log: %s\n' "$rc" "$log_file" >&2
  if [ -n "$terminal_message" ]; then
    # A user-supplied repository URL can contain credentials. Retain only the
    # stage/exit status, not arbitrary configuration-bearing diagnostic text.
    printf '%s\n' "$terminal_message" >&2
  fi
  exec 3>&-
  exit "$rc"
}
trap finish_log EXIT
trap 'rc=$?; printf "%s stage=%s line=%s returncode=%s\n" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$log_stage" "$LINENO" "$rc" >&3' ERR
printf 'chatgpt-guardian log: %s\n' "$log_file" >&2
progress initialization
die() { terminal_message="[modules.chatgpt-guardian] $1"; progress failed; exit 1; }
manual() { terminal_message="needs manual: $1"; progress needs-manual; exit 10; }

command -v python3 >/dev/null || manual "python3 is not installed"

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

# -- options -----------------------------------------------------------------------------------
# One python call validates UBUNTU_TWEAK_MODULE_CONFIG and prints its options as shell assignments.
progress options
options=$(python3 -B - <<'PY'
import json, os, re, shlex, sys

known = {"repo": "https://git.hyperide.ai/ultrabricks/agent-tools.git", "dir": "~/xp/agent-tools", "package": "", "pm_package": "",
         "chrome": "/usr/bin/google-chrome", "home_port": 9226, "glide_port": 9223, "xvfb": "",
         "chats_home": [], "chats_glide": [], "glide_email_domain": "glide.vc", "home_email_domain": "",
         "home_memory_high": "3G", "home_memory_max": "4G", "home_private_display": False, "control_pass_dir": "", "audit_timers": False, "login_assist": False, "native_stall_home": False}
config = json.loads(os.environ.get("UBUNTU_TWEAK_MODULE_CONFIG") or "{}")


def fail(message):
    print("die " + shlex.quote(message))
    sys.exit(0)


extra = sorted(set(config) - set(known))
if extra:
    fail("unknown option(s): " + " ".join(extra))
opt = {**known, **config}
for port_key in ("home_port", "glide_port"):
    if not re.fullmatch(r"[0-9]+", str(opt[port_key])):
        fail("ports must be numbers: %s" % opt[port_key])
    if not 1024 <= int(opt[port_key]) <= 65535:
        fail("port out of range: %s" % opt[port_key])
if int(opt["home_port"]) == int(opt["glide_port"]):
    fail("home_port and glide_port must differ")
for key in ("repo", "dir", "package", "chrome", "xvfb", "pm_package", "control_pass_dir"):
    if not isinstance(opt[key], str):
        fail("%s must be a string" % key)
# read by `relogin` (passed to the glide guardian unit as CHATGPT_RELOGIN_DOMAIN), normalized here like there
domain_re = r"@?[A-Za-z0-9.-]+\.[A-Za-z]{2,}"  # relogin's DOMAIN_PATTERN
if not isinstance(opt["glide_email_domain"], str) or not re.fullmatch(domain_re, opt["glide_email_domain"]):
    fail("glide_email_domain must be a domain name such as glide.vc")
# empty = no required domain for home (the default); else the same domain syntax as glide_email_domain
if not isinstance(opt["home_email_domain"], str) or (opt["home_email_domain"] and not re.fullmatch(domain_re, opt["home_email_domain"])):
    fail("home_email_domain must be empty or a domain name such as gmail.com")
if opt["home_email_domain"] and opt["home_email_domain"].lstrip("@").lower() == opt["glide_email_domain"].lstrip("@").lower():
    fail("home_email_domain must differ from glide_email_domain: the two accounts are told apart by it")
if not isinstance(opt["home_private_display"], bool):
    fail("home_private_display must be true or false: %s" % opt["home_private_display"])
if not isinstance(opt["audit_timers"], bool):
    fail("audit_timers must be true or false: %s" % opt["audit_timers"])
if not isinstance(opt["login_assist"], bool):
    fail("login_assist must be true or false: %s" % opt["login_assist"])
if not isinstance(opt["native_stall_home"], bool):
    fail("native_stall_home must be true or false")
UNIT = {"K": 1, "M": 1024, "G": 1024 ** 2, "T": 1024 ** 3}
for key in ("home_memory_high", "home_memory_max"):
    if not isinstance(opt[key], str) or not re.fullmatch(r"[1-9][0-9]{0,5}[KMGT]", opt[key]):
        fail("%s must look like 3G (digits and one of K, M, G, T; never infinity): %s" % (key, opt[key]))


def memory_bytes(text):
    return int(text[:-1]) * 1024 * UNIT[text[-1]]


if memory_bytes(opt["home_memory_max"]) < 1024 ** 3:
    fail("home_memory_max must be at least 1G: %s" % opt["home_memory_max"])
if memory_bytes(opt["home_memory_high"]) > memory_bytes(opt["home_memory_max"]):
    fail("home_memory_high must not exceed home_memory_max: %s > %s" % (opt["home_memory_high"], opt["home_memory_max"]))
if opt["repo"].startswith("-"):
    fail("repo must not start with '-': %s" % opt["repo"])
for key in ("chats_home", "chats_glide"):
    value = opt[key]
    if not isinstance(value, list) or not all(isinstance(u, str) and re.fullmatch(r"https://chatgpt\.com/\S+", u) for u in value):
        fail("%s must be a list of https://chatgpt.com/... URLs" % key)


def expand(path):
    return os.path.expanduser(path) if path.startswith("~/") else path


for key in ("dir", "package", "chrome", "xvfb", "pm_package", "control_pass_dir"):
    opt[key] = expand(opt[key])
if opt["pm_package"] and not opt["pm_package"].startswith("/"):
    fail("pm_package must be absolute or start with ~/: %s" % opt["pm_package"])
if not opt["dir"].startswith("/"):
    fail("dir must be absolute or start with ~/: %s" % opt["dir"])
if opt["control_pass_dir"] and not opt["control_pass_dir"].startswith("/"):
    fail("control_pass_dir must be absolute or start with ~/: %s" % opt["control_pass_dir"])
if opt["control_pass_dir"] and re.search(r"[\s%$\"'\\]", opt["control_pass_dir"]):
    fail("control_pass_dir must not contain whitespace, quotes, backslash, %% or $ (systemd splits, unquotes and expands them in ExecStart): %s" % opt["control_pass_dir"])
if opt["audit_timers"] and not opt["pm_package"]:
    fail("audit_timers needs pm_package (a pm that merges a single account's audit into last-report.json, pm >= 0.10.3)")
if opt["login_assist"] and not opt["pm_package"]:
    fail("login_assist needs pm_package (a pm with `pm chatgpt login-assist`, pm >= 0.13.1)")
if opt["native_stall_home"] and not opt["pm_package"]:
    fail("native_stall_home needs pm_package with native scanner units")
if opt["native_stall_home"] and int(opt["home_port"]) != 9226:
    fail("native_stall_home needs home_port 9226 (the PM home reader endpoint)")
if opt["login_assist"] and (int(opt["home_port"]) != 9226 or int(opt["glide_port"]) != 9223):
    fail("login_assist needs the default DevTools ports (home_port 9226, glide_port 9223): pm login-assist has them built in")
if opt["chrome"] != "user" and not opt["chrome"].startswith("/"):
    fail('chrome must be an absolute path or "user": %s' % opt["chrome"])
if not opt["package"]:
    opt["package"] = opt["dir"] + "/lib/agenttools_chatgpt"
opt["glide_domain"] = opt["glide_email_domain"].lstrip("@").lower()
opt["home_domain"] = opt["home_email_domain"].lstrip("@").lower()
for key in ("repo", "dir", "package", "pm_package", "chrome", "xvfb", "home_port", "glide_port", "home_memory_high", "home_memory_max", "glide_domain", "home_domain", "control_pass_dir"):
    print("opt_%s=%s" % (key, shlex.quote(str(opt[key]))))
print("opt_home_private_display=%s" % ("true" if opt["home_private_display"] else "false"))
print("opt_audit_timers=%s" % ("true" if opt["audit_timers"] else "false"))
print("opt_login_assist=%s" % ("true" if opt["login_assist"] else "false"))
print("opt_native_stall_home=%s" % ("true" if opt["native_stall_home"] else "false"))
for key in ("chats_home", "chats_glide"):
    print("opt_%s=(%s)" % (key, " ".join(shlex.quote(u) for u in opt[key])))
PY
)
eval "$options"

repo_url=$opt_repo
dir=$opt_dir
package=$opt_package
pm_package=$opt_pm_package
chrome_opt=$opt_chrome
home_port=$opt_home_port
glide_port=$opt_glide_port
home_memory_high=$opt_home_memory_high
home_memory_max=$opt_home_memory_max
home_private_display=$opt_home_private_display
glide_domain=$opt_glide_domain
home_domain=$opt_home_domain
control_dir=$opt_control_pass_dir
audit_timers=$opt_audit_timers
login_assist=$opt_login_assist
native_stall_home=$opt_native_stall_home

venv="$HOME/.local/share/agent-tools/chatgpt-guardian-venv"
vpy="$venv/bin/python"
cli_link="$HOME/.local/bin/chatgpt-guardian"
pm_link="$HOME/.local/bin/pm"
# The units hardcode %h/.config/agent-tools/... in their ConditionPathExists, so no XDG_CONFIG_HOME indirection here.
units_dir="$HOME/.config/systemd/user"
dep_dir="$HOME/.config/agent-tools/chatgpt-guardian"
chrome_user_dir="$HOME/.local/opt/google-chrome"
chrome_user_bin="$chrome_user_dir/opt/google/chrome/chrome"
native_setup() {
  local flag=--disabled
  if [ "$native_stall_home" = true ]; then flag=--enabled
  elif [ ! -e "$units_dir/pm-chatgpt-native-stall.timer" ]; then
    [ "${1:-}" != --plan ] || echo "home native scanner: not managed (native_stall_home is false)"
    return 0
  fi
  python3 -B "$here/native-stall-setup" "$flag" --pm-package "$pm_package" "$@"
}
# A dedicated wrapper name: a generic ~/.local/bin/google-chrome would be picked up by xdg-open and every launcher.
chrome_wrapper="$HOME/.local/bin/chatgpt-guardian-chrome"
if [ "$chrome_opt" = user ]; then chrome="$chrome_wrapper"; else chrome=$chrome_opt; fi

# Xvfb: the apt package, else the copy the chatgpt-native-ha tool extracts under its gui-runtime (a rootless machine
# has no apt); that layout belongs to that tool, so name the path with the xvfb option when it moves.
xvfb=$opt_xvfb
if [ -z "$xvfb" ]; then
  if [ -x /usr/bin/Xvfb ]; then xvfb=/usr/bin/Xvfb
  elif [ -x "$HOME/.local/share/chatgpt-native-ha/gui-runtime/root/usr/bin/Xvfb" ]; then
    xvfb="$HOME/.local/share/chatgpt-native-ha/gui-runtime/root/usr/bin/Xvfb"
  fi
fi

workspaces=(home glide.vc)
declare -A ws_unit=([home]=home [glide.vc]=glide)
declare -A ws_port=([home]="$home_port" [glide.vc]="$glide_port")
unit_names=(chatgpt-guardian-glide-display chatgpt-guardian-glide-browser chatgpt-guardian-glide chatgpt-guardian-glide-observer
            chatgpt-guardian-home-browser chatgpt-guardian-home chatgpt-guardian-home-observer)
# Displays, browsers and observers are started by the module; the --apply guardians only after a verified login.
started_units=(chatgpt-guardian-glide-display chatgpt-guardian-glide-browser chatgpt-guardian-home-browser
               chatgpt-guardian-glide-observer chatgpt-guardian-home-observer)
home_display_unit=chatgpt-guardian-home-display
# ./revive (a restart helper, see its header): the oneshot service + timer that restart `failed` units, and the 91-revive.conf drop-ins of
# the units whose (re)start must bring their dependents back (the Guardian BindsTo= its browser and is stopped, not failed, when the browser is killed).
# The oneshot has no [Install] section, so it is not in unit_names; its timer is enabled and started below.
revive_unit=chatgpt-guardian-revive
revive_dropin_names=(glide-display glide-browser home-browser)
if [ "$home_private_display" = true ]; then
  unit_names=("$home_display_unit" "${unit_names[@]}")
  started_units=("$home_display_unit" "${started_units[@]}")
fi
stale_dropins=(90-pc.conf 95-port.conf)
login_attempts=10
login_wait=3
start_wait=60

sc() { systemctl --user "$@"; }
is_active() { [ "$(sc is-active "$1.service" 2>/dev/null || true)" = active ]; }
is_enabled() { [ "$(sc is-enabled "$1.service" 2>/dev/null || true)" = enabled ]; }
home_browser_unit=chatgpt-guardian-home-browser
# Chrome's /proc/PID/environ cannot be read (the process is not dumpable), so ask the display: only the home browser holds the
# cookie of :112, so an established client of that socket means it runs there (a running unit keeps its old definition until restarted).
home_browser_on_private_display() {
  local sockets x112='ESTAB[[:space:]]+[0-9]+[[:space:]]+[0-9]+[[:space:]]+@?/tmp/\.X11-unix/X112[[:space:]]'
  sockets=$(ss -xn 2>/dev/null) || return 1
  [[ $sockets =~ $x112 ]]
}
# true = the private flag would claim a window that is still shared with this desktop
home_browser_on_desktop() { [ "$home_private_display" = true ] && is_active "$home_browser_unit" && ! home_browser_on_private_display; }
chats_of() { local -n chats="opt_chats_${ws_unit[$1]}"; printf '%s\n' "${chats[@]}"; }

# -- rendering ---------------------------------------------------------------------------------
header="# Managed by ubuntu-tweaks (profile module chatgpt-guardian); local edits are overwritten on apply."
render() { # render TEMPLATE KEY=VALUE...: the template with every @KEY@ replaced (a token alone on its line vanishes with the line when its value is empty); any other @TOKEN@ is an error
  local template=$1; shift
  python3 -B - "$template" "$header" "$@" <<'PY'
import re, sys

path, header, *pairs = sys.argv[1:]
text = open(path, encoding="utf-8").read()
for pair in pairs:
    key, _, value = pair.partition("=")
    token = "@%s@" % key
    if not value:  # a token alone on its line vanishes with the line
        text = re.sub(r"^%s\n" % re.escape(token), "", text, flags=re.M)
    text = text.replace(token, value)
left = sorted(set(re.findall(r"@[A-Z_]+@", text)))
if left:
    sys.exit("unreplaced template token(s) in %s: %s" % (path, " ".join(left)))
sys.stdout.write(header + "\n" + text)
PY
}
home_display_tokens() { # the template tokens that switch the home account between the desktop and its own Xvfb :112
  if [ "$home_private_display" = true ]; then
    # Requires + After only (no BindsTo): an Xvfb crash must not leave the browser stopped, Chrome exits on its own and is restarted
    home_display_unit_lines="Requires=$home_display_unit.service"$'\n'"After=$home_display_unit.service"
    # Xvfb is Type=simple (no readiness signal): wait for its socket so the first start does not race it
    home_display_service_lines=$'Environment=DISPLAY=:112\nEnvironment=XAUTHORITY=%t/'"$home_display_unit"$'/Xauthority\nExecStartPre=/usr/bin/bash -c \'for i in $(seq 100); do [ -S /tmp/.X11-unix/X112 ] && exit 0; sleep 0.2; done; exit 1\''
    home_private_flag=" --private-display"
    # the flag claims that no human window is shared: no guardian start (a restart too) without a client on :112, whatever apply did
    home_private_guard=$'ExecStartPre=/usr/bin/bash -c \'for i in $(seq 150); do /usr/bin/ss -xn | /usr/bin/grep -Eq "ESTAB +[0-9]+ +[0-9]+ +@?/tmp/[.]X11-unix/X112 " && exit 0; sleep 0.2; done; exit 1\''
  else
    home_display_unit_lines=""; home_display_service_lines=""; home_private_flag=""; home_private_guard=""
  fi
}
home_relogin_tokens() { # the template tokens of the home account's required domain (home_email_domain); both empty without one
  if [ -n "$home_domain" ]; then
    home_relogin_env=$'# The email domain the home account must have (home_email_domain): the guardian does not start while the browser shows another one.\nEnvironment=CHATGPT_RELOGIN_DEVTOOLS_PORT='"$home_port"$'\nEnvironment=CHATGPT_RELOGIN_DOMAIN='"$home_domain"
    home_relogin_guard="ExecStartPre=$here/relogin check --refuse-other"
  else
    home_relogin_env=""; home_relogin_guard=""
  fi
}
render_unit() {
  home_display_tokens
  home_relogin_tokens
  render "$here/units/$1.service" "CHROME=$chrome" "HOME_PORT=$home_port" "GLIDE_PORT=$glide_port" "XVFB=$xvfb" \
    "HOME_MEMORY_HIGH=$home_memory_high" "HOME_MEMORY_MAX=$home_memory_max" "GLIDE_DOMAIN=$glide_domain" "RELOGIN=$here/relogin" \
    "HOME_DISPLAY_UNIT=$home_display_unit_lines" "HOME_DISPLAY_SERVICE=$home_display_service_lines" "HOME_PRIVATE_FLAG=$home_private_flag" \
    "HOME_PRIVATE_GUARD=$home_private_guard" "HOME_RELOGIN_ENV=$home_relogin_env" "HOME_RELOGIN_GUARD=$home_relogin_guard" "REVIVE=$here/revive"
}
site_pkg() { # the installed package directory in the venv
  local d
  for d in "$venv"/lib/python3*/site-packages/agenttools_chatgpt; do
    [ -d "$d" ] && { echo "$d"; return 0; }
  done
  return 1
}
render_lifecycle() { # render_lifecycle WS: the package's own drop-in template for that browser unit
  local sp
  sp=$(site_pkg) || return 1
  render "$sp/systemd/chatgpt-guardian-${ws_unit[$1]}-browser.service.d/lifecycle.conf.template" \
    "VENV_PYTHON=$vpy" "CDP_PORT=${ws_port[$1]}"
}
tunnel_gate_text() {
  printf '%s\n' "$header"
  cat <<'EOF'
# guardian-tunnel needs an OpenAI platform API key (CONTROL_PLANE_API_KEY); the guardian itself works without it through
# the logged-in browsers. Start the tunnel only after you created that key yourself and ran guardian-connect:
# touch ~/.config/guardian-connect/.credential-ok
[Unit]
ConditionPathExists=%h/.config/guardian-connect/.credential-ok
EOF
}

# -- facts -------------------------------------------------------------------------------------
has_package() { [ -f "$package/pyproject.toml" ] && [ -f "$package/startup.py" ]; }
venv_ok() { [ -x "$vpy" ] && "$vpy" -c 'import playwright, agenttools_chatgpt' 2>/dev/null; }
pkg_same() { # the installed copy holds exactly the package's code, scripts and unit templates
  local sp f rel
  sp=$(site_pkg) || return 1
  shopt -s nullglob
  for f in "$package"/*.py "$package"/*.js "$package"/systemd/*/*.template; do
    rel=${f#"$package"/}
    cmp -s "$f" "$sp/$rel" || return 1
  done
  for f in "$sp"/*.py "$sp"/*.js "$sp"/systemd/*/*.template; do # a file deleted from the package is drift too
    rel=${f#"$sp"/}
    [ -f "$package/$rel" ] || return 1
  done
  shopt -u nullglob
  return 0
}
link_ok() { [ -L "$cli_link" ] && [ "$(readlink -f "$cli_link")" = "$(readlink -f "$venv/bin/chatgpt-guardian")" ]; }
# pm_package (optional): the hyper-pm of the venv is exactly that source tree. A direct install records the tree in the
# distribution's direct_url.json, which is what the check compares (an unset option means pm is not this module's business).
pm_ok() {
  [ -z "$pm_package" ] && return 0
  [ -f "$pm_package/pyproject.toml" ] && [ -x "$venv/bin/pm" ] || return 1
  "$vpy" - "$pm_package" <<'PM' 2>/dev/null
import importlib.metadata as m, json, sys
dist = m.distribution("hyper-pm")
url = json.loads(dist.read_text("direct_url.json") or "{}").get("url", "")
sys.exit(0 if url == "file://" + sys.argv[1] else 1)
PM
}
pm_link_ok() { [ -z "$pm_package" ] || { [ -L "$pm_link" ] && [ "$(readlink -f "$pm_link")" = "$(readlink -f "$venv/bin/pm")" ]; }; }
# ./profile-sync is opt-in (nothing runs it); apply only installs this wrapper, which hands it the options of this machine
# (the DevTools ports and the two accounts' email domains) the way finish-setup hands them to ./relogin.
sync_wrapper="$HOME/.local/bin/chatgpt-guardian-profile-sync"
sync_wrapper_text() {
  printf '#!/usr/bin/env bash\n# written by the chatgpt-guardian module (install.sh). Opt-in: nothing runs this by itself; see profile-sync in the module.\n'
  printf "UBUNTU_TWEAK_MODULE_CONFIG='{\"home_port\": %s, \"glide_port\": %s, \"glide_email_domain\": \"%s\", \"home_email_domain\": \"%s\"}'\\n" "$((10#$home_port))" "$((10#$glide_port))" "$glide_domain" "$home_domain"
  printf 'export UBUNTU_TWEAK_MODULE_CONFIG\nexec %q "$@"\n' "$here/profile-sync"
}
sync_wrapper_ok() { [ -f "$sync_wrapper" ] && [ ! -L "$sync_wrapper" ] && [ -x "$sync_wrapper" ] && [ "$(cat "$sync_wrapper")" = "$(sync_wrapper_text)" ]; }
chrome_ok() { [ -x "$chrome" ] && { [ "$chrome_opt" != user ] || [ -x "$chrome_user_bin" ]; }; }
xvfb_ok() { [ -n "$xvfb" ] && [ -x "$xvfb" ]; }
display_tools_ok() { [ -x /usr/bin/xauth ] && [ -x /usr/bin/mcookie ]; } # the glide display unit's ExecStartPre
dep_file() { echo "$dep_dir/$1.json"; }
dep_ok() { [ -f "$(dep_file "$1")" ]; }
state_path() { echo "$HOME/.local/state/agent-tools/chatgpt-guardian/$1/state.sqlite"; }
status_json() { "$cli_link" --workspace "$1" status 2>/dev/null; } # fails when the store cannot be read
watch_value() { # watch_value STATUS_JSON URL: '1', '0' or '' (never seen); fails when the JSON is not the expected shape
  printf '%s' "$1" | python3 -B -c 'import json, sys
print(json.load(sys.stdin)["controls"].get("watch:" + sys.argv[1], ""))' "$2" 2>/dev/null
}
unit_file() { echo "$units_dir/$1.service"; }
unit_ok() { # unit_ok NAME: installed text equals the rendering; a rendering failure counts as drift
  local want
  want=$(render_unit "$1" 2>/dev/null) || return 1
  [ -f "$(unit_file "$1")" ] && [ "$(cat "$(unit_file "$1")")" = "$want" ]
}
lifecycle_file() { echo "$units_dir/chatgpt-guardian-${ws_unit[$1]}-browser.service.d/lifecycle.conf"; }
lifecycle_ok() {
  local want
  want=$(render_lifecycle "$1" 2>/dev/null) || return 1
  [ -f "$(lifecycle_file "$1")" ] && [ "$(cat "$(lifecycle_file "$1")")" = "$want" ]
}
revive_timer_file="$units_dir/$revive_unit.timer"
revive_timer_ok() {
  local want
  want=$(render "$here/units/$revive_unit.timer" 2>/dev/null) || return 1
  [ -f "$revive_timer_file" ] && [ "$(cat "$revive_timer_file")" = "$want" ]
}
revive_dropin_file() { echo "$units_dir/chatgpt-guardian-$1.service.d/91-revive.conf"; }
revive_dropin_text() { # revive_dropin_text NAME: sorts after a machine's 90-* drop-in that resets ExecStartPost=
  printf '%s\n[Service]\n' "$header"
  case $1 in
    glide-display) echo "ExecStartPost=-$here/revive after-display" ;;
    glide-browser) # after-browser opens a chatgpt.com tab for the sender's login gate, on this browser's DevTools port
      # the hook waits up to ~85 s (DevTools 60 s + session restore 15 s + request) inside the start job, on top of the startup restore: the 90 s default would turn a slow start into a start timeout
      echo "TimeoutStartSec=180"
      echo "Environment=CHATGPT_REVIVE_DEVTOOLS_PORT=$glide_port"
      echo "ExecStartPost=-$here/revive after-browser glide" ;;
    home-browser) echo "ExecStartPost=-$here/revive after-browser home" ;;
  esac
}
revive_dropin_ok() { [ -f "$(revive_dropin_file "$1")" ] && [ "$(cat "$(revive_dropin_file "$1")")" = "$(revive_dropin_text "$1")" ]; }
revive_ok() { revive_timer_ok && unit_ok "$revive_unit" && for n in "${revive_dropin_names[@]}"; do revive_dropin_ok "$n" || return 1; done; }
tunnel_unit="$units_dir/guardian-tunnel.service"
tunnel_gate="$units_dir/guardian-tunnel.service.d/90-no-platform-key.conf"
tunnel_gate_ok() { [ ! -f "$tunnel_unit" ] || { [ -f "$tunnel_gate" ] && [ "$(cat "$tunnel_gate")" = "$(tunnel_gate_text)" ]; }; }

# The control pass (option control_pass_dir): its files are copied next to the output it writes (the two scripts keep the source's
# executable bit), and the model's "quiet" PATH (tg, slack, mail and friends refuse) is written beside them.
control_unit=guardian-proactive-control
control_files=(control-pass.sh control-precheck.py CONTROL_PASS_BRIEF.md)
quiet_names=(mail msmtp mutt sendmail slack telegram-send tg)
control_active() { [ -n "$control_dir" ]; }
text_ok() { [ -f "$1" ] && [ "$(cat "$1")" = "$2" ]; } # text_ok FILE TEXT: the installed file is exactly that text
file_same() { # file_same SRC DST: a regular file with the same bytes and the same executable bit
  [ -f "$2" ] && [ ! -L "$2" ] && cmp -s "$1" "$2" || return 1
  if [ -x "$1" ]; then [ -x "$2" ]; else [ ! -x "$2" ]; fi
}
quiet_text() { printf '#!/bin/sh\necho "guardian control pass is quiet: %s is disabled for this run (write control-passes/<ts>.md instead)" >&2\nexit 1\n' "$1"; }
quiet_ok() { [ -x "$control_dir/bin-quiet/$1" ] && [ ! -L "$control_dir/bin-quiet/$1" ] && [ "$(cat "$control_dir/bin-quiet/$1")" = "$(quiet_text "$1")" ]; }
control_unit_text() { render "$here/units/control/$control_unit.$1" "CONTROL_DIR=$control_dir"; }
control_unit_file() { echo "$units_dir/$control_unit.$1"; }
control_ok() {
  local f
  for f in "${control_files[@]}"; do file_same "$here/control-pass/$f" "$control_dir/$f" || return 1; done
  for f in "${quiet_names[@]}"; do quiet_ok "$f" || return 1; done
  for f in service timer; do text_ok "$(control_unit_file "$f")" "$(control_unit_text "$f" 2>/dev/null)" || return 1; done
}
# The per-account pm audit (option audit_timers): one rendered service + timer per account, staggered so the two never overlap.
declare -A audit_minute=([home]=10 [glide.vc]=40)
audit_unit() { echo "pm-chatgpt-audit-${ws_unit[$1]}"; }
audit_file() { echo "$units_dir/$(audit_unit "$1").$2"; }
audit_text() { # audit_text service|timer WS
  render "$here/units/audit/pm-chatgpt-audit.$1" "WORKSPACE=$2" "UNIT=${ws_unit[$2]}" "MINUTE=${audit_minute[$2]}" "AUDIT_GATE=$here/audit-gate"
}
audit_ok() {
  local ws kind
  for ws in "${workspaces[@]}"; do
    for kind in service timer; do text_ok "$(audit_file "$ws" "$kind")" "$(audit_text "$kind" "$ws" 2>/dev/null)" || return 1; done
  done
  [ -x "$here/audit-gate" ]
}
# The login helper (option login_assist): the pm-shipped template pair, installed verbatim, one enabled timer instance per account.
# relogin, profile-sync and the login helper (every run, signed in or not, for its probe; a whole login session while a window is open) hold this flock (same path as
# ./revive). Apply must not start that account's browser (a second Chrome on the profile the owner is typing into), probe its DevTools port or call its stopped units
# drift. A short helper probe is waited out (flock -w, longer than the helper's 20 s probe budget); a login session outlasts the wait and counts as held.
lock_dir=${CHATGPT_RELOGIN_LOCK_DIR:-$HOME/.local/state/ubuntu-tweaks/chatgpt-guardian-locks}
lock_wait=${CHATGPT_LOCK_WAIT:-25}
declare -A lock_cache=() # only a held answer is remembered (a session outlasts the run; waiting for it again per unit would cost minutes): a free answer is asked again every time
profile_locked() { # profile_locked WS (home | glide.vc): true while another run holds the profile
  [ "${lock_cache[$1]:-}" = held ] && return 0
  if [ -e "$lock_dir/$1.lock" ] && ! flock -s -w "$lock_wait" "$lock_dir/$1.lock" true; then lock_cache[$1]=held; return 0; fi
  return 1
}
unit_locked() { case $1 in *glide*) profile_locked glide.vc ;; *home*) profile_locked home ;; *) return 1 ;; esac; } # unit_locked UNIT-NAME
hold_profile() { # hold_profile WS: take the shared lock for the probe + start of one account (the helper then answers busy); false when a login session holds it
  # 0700 / 0600 like relogin and pm: a world-readable lock would let any local user hold it shared and block every exclusive taker
  local old_umask; old_umask=$(umask); umask 077
  if mkdir -p -m 0700 "$lock_dir" && exec {lock_fd}>>"$lock_dir/$1.lock"; then
    umask "$old_umask"
    flock -s -w "$lock_wait" "$lock_fd" && return 0
  else umask "$old_umask"; fi
  release_profile
  lock_cache[$1]=held
  return 1
}
release_profile() { if [ -n "${lock_fd:-}" ]; then exec {lock_fd}>&-; lock_fd=; fi; }
login_assist_names=(pm-chatgpt-login-assist@.service pm-chatgpt-login-assist@.timer)
login_assist_instances=(pm-chatgpt-login-assist@home pm-chatgpt-login-assist@glide.vc)
login_assist_text() { render "$here/units/login-assist/$1"; }
login_assist_ok() {
  local n
  for n in "${login_assist_names[@]}"; do text_ok "$units_dir/$n" "$(login_assist_text "$n" 2>/dev/null)" || return 1; done
}
timer_on() { [ "$(sc is-enabled "$1.timer" 2>/dev/null || true)" = enabled ] && [ "$(sc is-active "$1.timer" 2>/dev/null || true)" = active ]; }
stale_list() {
  local n f
  for n in "${unit_names[@]}"; do
    for f in "${stale_dropins[@]}"; do
      if [ -e "$units_dir/$n.service.d/$f" ]; then echo "$units_dir/$n.service.d/$f"; fi
    done
  done
  if [ -e "$units_dir/guardian-tunnel.service.d/90-pc.conf" ]; then echo "$units_dir/guardian-tunnel.service.d/90-pc.conf"; fi
  return 0
}
login_state() { # login_state PORT: yes | no | unreachable (no CDP answer). Opens a short-lived chatgpt.com tab when none is open.
  [ -x "$vpy" ] || { echo unreachable; return 0; }
  # The probe prints exactly one word; any failure before it means no answer (unreachable), and the whole call is time-boxed.
  timeout 90 "$vpy" -B - "$1" <<'PY' 2>/dev/null || echo unreachable
import sys
from playwright.sync_api import sync_playwright

# A challenge page or a non-JSON answer means the profile needs a human: that is "no", not a dead browser.
FETCH = """async () => { try { const r = await fetch('/api/auth/session', {credentials: 'include', signal: AbortSignal.timeout(20000)}); const j = await r.json(); return !!(j && j.user) } catch (e) { return false } }"""
answer = "unreachable"
with sync_playwright() as p:
    browser = p.chromium.connect_over_cdp("http://127.0.0.1:" + sys.argv[1], timeout=8000)
    try:
        context = browser.contexts[0]
        pages = [pg for pg in context.pages if pg.url.startswith("https://chatgpt.com")]
        opened = None
        if not pages:
            opened = context.new_page()
            opened.goto("https://chatgpt.com/", wait_until="domcontentloaded", timeout=20000)
            pages = [opened]
        try:
            answer = "yes" if pages[0].evaluate(FETCH) else "no"
        finally:
            if opened is not None:
                opened.close()
    finally:
        try:
            browser.close()
        except Exception:
            pass
print(answer)
PY
}

if [ "$mode" = wrapper ]; then sync_wrapper_text; exit 0; fi

# -- --check: read-only ------------------------------------------------------------------------
if [ "$mode" = check ]; then
  progress check
  problems=()
  has_package || problems+=("agent-tools package missing at $package")
  if has_package; then
    if ! venv_ok; then
      problems+=("$venv has no agenttools_chatgpt + playwright")
    elif ! pkg_same; then
      problems+=("$venv holds a different agenttools_chatgpt than $package")
    fi
  fi
  link_ok || problems+=("$cli_link is missing or points elsewhere")
  pm_ok || problems+=("$venv holds a different hyper-pm than $pm_package")
  pm_link_ok || problems+=("$pm_link is missing or points elsewhere")
  sync_wrapper_ok || problems+=("$sync_wrapper is missing or out of date (the opt-in profile-sync command)")
  chrome_ok || problems+=("Chrome is not executable at $chrome")
  xvfb_ok || problems+=("Xvfb not found (apt install xvfb)")
  display_tools_ok || problems+=("/usr/bin/xauth or /usr/bin/mcookie missing (apt install xauth; mcookie is util-linux)")
  for ws in "${workspaces[@]}"; do
    dep_ok "$ws" || problems+=("$(dep_file "$ws") is missing")
  done
  # read-only: the store of a workspace without a deployment file is not opened (opening creates it)
  if [ -x "$cli_link" ]; then
    for ws in "${workspaces[@]}"; do
      dep_ok "$ws" || continue
      if ! status=$(status_json "$ws"); then
        problems+=("$ws: chatgpt-guardian status failed: the enrolment cannot be checked")
        continue
      fi
      while IFS= read -r url; do
        [ -n "$url" ] || continue
        if ! value=$(watch_value "$status" "$url"); then
          problems+=("$ws: chatgpt-guardian status is unreadable: the enrolment cannot be checked")
          break
        fi
        [ -n "$value" ] || problems+=("$ws: $url is not enrolled")
      done < <(chats_of "$ws")
    done
  fi
  if has_package && site_pkg >/dev/null; then
    for n in "${unit_names[@]}"; do unit_ok "$n" || problems+=("$(unit_file "$n") is missing or differs"); done
    for ws in "${workspaces[@]}"; do lifecycle_ok "$ws" || problems+=("$(lifecycle_file "$ws") is missing or differs"); done
    revive_ok || problems+=("$revive_unit.service/.timer or a 91-revive.conf drop-in (${revive_dropin_names[*]}) is missing or differs")
  else
    problems+=("the package is not installed in the venv yet: the units cannot be compared")
  fi
  tunnel_gate_ok || problems+=("$tunnel_gate is missing or differs (guardian-tunnel needs a platform API key)")
  if control_active && ! control_ok; then problems+=("the control pass in $control_dir (${control_files[*]}, bin-quiet stubs) or $control_unit.service/.timer is missing or differs"); fi
  if [ "$audit_timers" = true ] && ! audit_ok; then problems+=("a pm-chatgpt-audit-<account> service/timer is missing or differs, or $here/audit-gate is not executable"); fi
  if [ "$login_assist" = true ] && ! login_assist_ok; then problems+=("pm-chatgpt-login-assist@.service/.timer in $units_dir is missing or differs"); fi
  while IFS= read -r f; do problems+=("stale drop-in $f"); done < <(stale_list)
  if sc show -p Id --value default.target >/dev/null 2>&1; then
    for n in "${unit_names[@]}"; do
      is_enabled "$n" || problems+=("$n.service is not enabled")
    done
    [ "$(sc is-enabled "$revive_unit.timer" 2>/dev/null || true)" = enabled ] || problems+=("$revive_unit.timer is not enabled")
    if control_active && ! timer_on "$control_unit"; then problems+=("$control_unit.timer is not enabled and active"); fi
    if [ "$audit_timers" = true ]; then
      for ws in "${workspaces[@]}"; do timer_on "$(audit_unit "$ws")" || problems+=("$(audit_unit "$ws").timer is not enabled and active"); done
    fi
    if [ "$login_assist" = true ]; then
      for n in "${login_assist_instances[@]}"; do timer_on "$n" || problems+=("$n.timer is not enabled and active"); done
    fi
    for ws in "${workspaces[@]}"; do
      if dep_ok "$ws" && ! profile_locked "$ws"; then
        for n in "chatgpt-guardian-${ws_unit[$ws]}-browser" "chatgpt-guardian-${ws_unit[$ws]}" "chatgpt-guardian-${ws_unit[$ws]}-observer"; do
          is_active "$n" || problems+=("$n.service is not active")
        done
      fi
    done
    if [ "$home_private_display" = true ] && dep_ok home; then
      is_active "$home_display_unit" || problems+=("$home_display_unit.service is not active")
      if home_browser_on_desktop; then problems+=("$home_browser_unit.service still runs on the desktop display, not on :112: restart it"); fi
    fi
  else
    die "systemctl --user is unavailable (no user bus): the check cannot decide"
  fi
  if native_detail=$(native_setup --check); then
    : # read-only check succeeded
  else
    native_rc=$?
    [ "$native_rc" = 3 ] || die "home native scanner cannot be checked (see its private log)"
    native_detail=${native_detail#drift: }
    problems+=("${native_detail:-home native scanner configuration differs}")
  fi
  if [ ${#problems[@]} -gt 0 ]; then
    printf 'drift: %s\n' "${problems[@]}"
    exit 3
  fi
  echo "chatgpt-guardian is installed and its services run"
  exit 0
fi

# -- --plan: read-only -------------------------------------------------------------------------
if [ "$mode" = plan ]; then
  progress plan
  if has_package; then echo "package: $package present"
  elif [ -e "$dir" ]; then echo "$dir exists but has no lib/agenttools_chatgpt/startup.py: needs manual"
  else echo "git clone $repo_url $dir"; fi
  if venv_ok && has_package && pkg_same; then echo "venv: $venv matches the package"
  else echo "uv venv / pip install $package[browser] into $venv"; fi
  if link_ok; then echo "link: $cli_link ok"; else echo "ln -sfn $venv/bin/chatgpt-guardian $cli_link"; fi
  if [ -z "$pm_package" ]; then echo "pm: not managed (no pm_package)"
  elif pm_ok && pm_link_ok; then echo "pm: $venv hyper-pm matches $pm_package, $pm_link ok"
  else echo "uv pip install --no-deps --reinstall $pm_package into $venv; ln -sfn $venv/bin/pm $pm_link"; fi
  if sync_wrapper_ok; then echo "profile-sync: $sync_wrapper ok (opt-in, never run by apply)"; else echo "write $sync_wrapper (the opt-in profile-sync command; apply never runs it)"; fi
  if chrome_ok; then echo "chrome: $chrome ok"
  elif [ "$chrome_opt" = user ]; then echo "download google-chrome-stable .deb, dpkg-deb -x into $chrome_user_dir, wrapper $chrome_wrapper (--no-sandbox)"
  else echo "chrome: $chrome missing: needs manual (install google-chrome-stable or set chrome = \"user\")"; fi
  if xvfb_ok; then echo "xvfb: $xvfb"; else echo "xvfb: not found: needs manual (sudo apt install xvfb)"; fi
  for ws in "${workspaces[@]}"; do
    if dep_ok "$ws"; then echo "$ws: deployment file present"; else echo "$ws: chatgpt-guardian init, write $(dep_file "$ws")"; fi
    chats_of "$ws" | while IFS= read -r url; do [ -z "$url" ] || echo "$ws: watch $url (when never seen)"; done
  done
  echo "units: render ${#unit_names[@]} units + 2 lifecycle drop-ins + the $revive_unit service/timer and its 3 91-revive.conf drop-ins into $units_dir (home port $home_port, glide.vc port $glide_port, home browser MemoryHigh $home_memory_high MemoryMax $home_memory_max, home private display $home_private_display, glide domain $glide_domain, home domain ${home_domain:-not declared}), drop stale 90-pc.conf / 95-port.conf, daemon-reload, enable, start the stopped displays, browsers and observers, enable the $revive_unit.timer"
  if ! control_active; then echo "control pass: not managed (no control_pass_dir)"
  elif control_ok && timer_on "$control_unit"; then echo "control pass: $control_dir matches ./control-pass, $control_unit.service/.timer ok and enabled"
  else echo "control pass: copy ${control_files[*]} and the ${#quiet_names[@]} quiet stubs into $control_dir, render $control_unit.service/.timer, enable the timer (what differs)"; fi
  if [ "$audit_timers" != true ]; then echo "pm audit timers: not managed (audit_timers is false)"
  elif audit_ok && timer_on "$(audit_unit home)" && timer_on "$(audit_unit glide.vc)"; then echo "pm audit timers: $(audit_unit home) (:${audit_minute[home]}) and $(audit_unit glide.vc) (:${audit_minute[glide.vc]}) every 4 h ok and enabled"
  else echo "pm audit timers: render $(audit_unit home) / $(audit_unit glide.vc) service + timer (every 4 h at :${audit_minute[home]} / :${audit_minute[glide.vc]}, gated by $here/audit-gate), enable the timers"; fi
  if [ "$login_assist" != true ]; then echo "login helper: not managed (login_assist is false)"
  elif login_assist_ok && timer_on "${login_assist_instances[0]}" && timer_on "${login_assist_instances[1]}"; then echo "login helper: ${login_assist_instances[*]} (every 2 min) ok and enabled"
  else echo "login helper: install pm-chatgpt-login-assist@.service/.timer and enable ${login_assist_instances[*]} timers (a signed-out account gets a login window, a notification and one Telegram message)"; fi
  native_setup --plan
  [ ! -f "$tunnel_unit" ] || echo "guardian-tunnel.service: gate behind ~/.config/guardian-connect/.credential-ok (no platform API key is created)"
  echo "logins: each browser profile must be signed in to ChatGPT (reported, not done); only a signed-in profile gets its guardian enabled and started"
  exit 0
fi

# -- install -----------------------------------------------------------------------------------
progress user-manager
sc show -p Id --value default.target >/dev/null 2>&1 || die "systemctl --user is unavailable (no user bus)"
# A requested disable must succeed even if later package, browser or login gates fail.
# This path never enables a timer or grants consent; activation remains after the gates.
progress native-scanner-disable
native_setup --disable-only || die "home native scanner disable check failed (see its private log)"
progress package
command -v git >/dev/null || manual "git is not installed (module base-tools installs it)"

if ! has_package; then
  [ ! -e "$dir" ] || manual "$dir exists but has no lib/agenttools_chatgpt/startup.py (the guardian is not on that checkout's branch): set [modules.chatgpt-guardian] package to the directory that has it"
  mkdir -p "$(dirname "$dir")"
  echo "cloning $repo_url -> $dir"
  git clone -- "$repo_url" "$dir" || manual "cannot clone $repo_url (git credentials for that forge, e.g. fj auth login, or the network); then re-run"
  has_package || manual "$dir has no lib/agenttools_chatgpt/startup.py on its default branch: check out the branch that has the guardian or set [modules.chatgpt-guardian] package"
fi

if ! venv_ok || ! pkg_same; then
  echo "installing $package into $venv"
  if [ ! -x "$vpy" ]; then
    mkdir -p "$(dirname "$venv")"
    if command -v uv >/dev/null; then uv venv --quiet "$venv"; else python3 -m venv "$venv"; fi
  fi
  if command -v uv >/dev/null; then
    uv pip install --quiet --python "$vpy" --reinstall-package agenttools-chatgpt "$package[browser]"
  else
    "$vpy" -m pip install --quiet --force-reinstall --no-deps "$package"
    "$vpy" -m pip install --quiet "$package[browser]"
  fi
  venv_ok || die "the venv still cannot import agenttools_chatgpt + playwright"
fi

progress pm-package
if ! pm_ok; then
  [ -f "$pm_package/pyproject.toml" ] || manual "pm_package $pm_package has no pyproject.toml (extract the committed pm-cli SHA there: git archive <sha> | tar -x -C $pm_package)"
  command -v uv >/dev/null || manual "uv is not installed (module base-tools installs it); hyper-pm is installed with uv"
  echo "installing hyper-pm from $pm_package into $venv"
  uv pip install --quiet --python "$vpy" --no-deps --reinstall "$pm_package"
  pm_ok || die "the venv still holds a different hyper-pm than $pm_package"
fi

progress command-links
mkdir -p "$(dirname "$cli_link")"
if ! pm_link_ok; then
  [ ! -e "$pm_link" ] || [ -L "$pm_link" ] || manual "$pm_link exists and is not a symlink; move it away"
  ln -sfn "$venv/bin/pm" "$pm_link"
fi
if ! link_ok; then
  [ ! -e "$cli_link" ] || [ -L "$cli_link" ] || manual "$cli_link exists and is not a symlink; move it away"
  ln -sfn "$venv/bin/chatgpt-guardian" "$cli_link"
fi

if ! sync_wrapper_ok; then
  [ ! -e "$sync_wrapper" ] || [ -f "$sync_wrapper" ] || manual "$sync_wrapper exists and is not a regular file; move it away"
  sync_wrapper_text > "$sync_wrapper.tmp"
  chmod 0755 "$sync_wrapper.tmp"
  mv -f "$sync_wrapper.tmp" "$sync_wrapper"
fi

progress browser-runtime
if ! chrome_ok; then
  [ "$chrome_opt" = user ] || manual "Chrome is not executable at $chrome: install google-chrome-stable (sudo apt) or set [modules.chatgpt-guardian] chrome = \"user\" for the rootless copy"
  if [ ! -x "$chrome_user_bin" ]; then
    command -v curl >/dev/null && command -v dpkg-deb >/dev/null || manual "curl and dpkg-deb are needed for the user-level Chrome"
    tmp=$(mktemp --suffix=.deb)
    unpacked=$(mktemp -d)
    echo "downloading google-chrome-stable (HTTPS from dl.google.com; Google publishes no checksum for the 'current' package)"
    curl -fsSL -o "$tmp" https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb || { rm -rf "$tmp" "$unpacked"; manual "cannot download Chrome (network)"; }
    # unpack to a temp dir and move it into place: an interrupted unpack never leaves a half Chrome that looks installed
    dpkg-deb -x "$tmp" "$unpacked" || { rm -rf "$tmp" "$unpacked"; die "cannot unpack the Chrome package"; }
    mkdir -p "$(dirname "$chrome_user_dir")"
    rm -rf "$chrome_user_dir"
    mv "$unpacked" "$chrome_user_dir"
    rm -f "$tmp"
  fi
  {
    echo '#!/bin/sh'
    echo '# Chrome of the chatgpt-guardian module (dpkg -x of google-chrome-stable). --no-sandbox: unprivileged user namespaces are'
    echo '# AppArmor-restricted on recent Ubuntu and there is no setuid sandbox helper without root. Only the two dedicated'
    echo '# guardian profiles run through this wrapper; it is deliberately not named google-chrome.'
    printf 'exec %q --no-sandbox "$@"\n' "$chrome_user_bin"
  } > "$chrome_wrapper"
  chmod 0755 "$chrome_wrapper"
fi

xvfb_ok || manual "Xvfb is not installed: sudo apt install xvfb (the glide.vc browser runs on a private display)"
display_tools_ok || manual "xauth or mcookie is missing: sudo apt install xauth (mcookie comes with util-linux)"

# per workspace: token + state, deployment file (the units' ConditionPathExists), enrolled chats
progress workspace-state
for ws in "${workspaces[@]}"; do
  if ! dep_ok "$ws"; then
    "$cli_link" --workspace "$ws" init >/dev/null
    status_json "$ws" >/dev/null || die "$ws: chatgpt-guardian could not open its store"   # opens it once, so the schema exists before the deployment file points at it
    mkdir -p "$dep_dir"
    python3 -B -c 'import json, sys
print(json.dumps({"workspace": sys.argv[1], "state": sys.argv[2]}, separators=(",", ":")))' "$ws" "$(state_path "$ws")" > "$(dep_file "$ws").tmp"
    chmod 0600 "$(dep_file "$ws").tmp"
    mv -f "$(dep_file "$ws").tmp" "$(dep_file "$ws")"
    status_json "$ws" >/dev/null || die "$ws: the guardian refuses the deployment file $(dep_file "$ws")"
  fi
  # A failed status must never read as "never seen": that would re-enrol a chat the user deliberately unwatched.
  status=$(status_json "$ws") || die "$ws: chatgpt-guardian status failed (store busy or unreadable); enrolment left alone, run apply again"
  while IFS= read -r url; do
    [ -n "$url" ] || continue
    value=$(watch_value "$status" "$url") || die "$ws: chatgpt-guardian status output is unreadable; enrolment left alone, run apply again"
    [ -n "$value" ] || "$cli_link" --workspace "$ws" watch "$url" </dev/null
  done < <(chats_of "$ws")
done

# units
progress unit-files
mkdir -p "$units_dir"
changed=0
declare -A rewritten=()
install_text() { # install_text PATH TEXT
  mkdir -p "$(dirname "$1")"
  printf '%s\n' "$2" > "$1.tmp"
  mv -f "$1.tmp" "$1"
  changed=1
}
for n in "${unit_names[@]}"; do
  if ! unit_ok "$n"; then
    text=$(render_unit "$n") || die "cannot render $n.service"
    install_text "$(unit_file "$n")" "$text"
    rewritten[$n]=1
  fi
done
for ws in "${workspaces[@]}"; do
  if ! lifecycle_ok "$ws"; then
    text=$(render_lifecycle "$ws") || die "cannot render the lifecycle drop-in of $ws (does the installed package ship systemd/*/lifecycle.conf.template?)"
    install_text "$(lifecycle_file "$ws")" "$text"
  fi
done
if ! unit_ok "$revive_unit"; then
  text=$(render_unit "$revive_unit") || die "cannot render $revive_unit.service"
  install_text "$(unit_file "$revive_unit")" "$text"
fi
if ! revive_timer_ok; then
  text=$(render "$here/units/$revive_unit.timer") || die "cannot render $revive_unit.timer"
  install_text "$revive_timer_file" "$text"
fi
for n in "${revive_dropin_names[@]}"; do
  revive_dropin_ok "$n" || install_text "$(revive_dropin_file "$n")" "$(revive_dropin_text "$n")"
done
tunnel_gate_ok || install_text "$tunnel_gate" "$(tunnel_gate_text)"
rewritten_timers=() # timers whose file changed: a running timer keeps its old schedule until restarted
if control_active; then
  install_file() { # install_file SRC DST: copy through a temp name, keeping the source's executable bit
    mkdir -p "$(dirname "$2")"
    install -m "$([ -x "$1" ] && echo 0755 || echo 0644)" "$1" "$2.tmp"
    mv -f "$2.tmp" "$2"
    changed=1
  }
  for f in "${control_files[@]}"; do
    file_same "$here/control-pass/$f" "$control_dir/$f" || install_file "$here/control-pass/$f" "$control_dir/$f"
  done
  for f in "${quiet_names[@]}"; do
    if ! quiet_ok "$f"; then
      mkdir -p "$control_dir/bin-quiet"
      quiet_text "$f" > "$control_dir/bin-quiet/$f.tmp"
      chmod 0755 "$control_dir/bin-quiet/$f.tmp"
      mv -f "$control_dir/bin-quiet/$f.tmp" "$control_dir/bin-quiet/$f"
    fi
  done
  for f in service timer; do
    text=$(control_unit_text "$f") || die "cannot render $control_unit.$f"
    if ! text_ok "$(control_unit_file "$f")" "$text"; then
      install_text "$(control_unit_file "$f")" "$text"
      if [ "$f" = timer ]; then rewritten_timers+=("$control_unit"); fi
    fi
  done
fi
if [ "$audit_timers" = true ]; then
  [ -x "$here/audit-gate" ] || die "$here/audit-gate is not executable"
  for ws in "${workspaces[@]}"; do
    for kind in service timer; do
      text=$(audit_text "$kind" "$ws") || die "cannot render $(audit_unit "$ws").$kind"
      if ! text_ok "$(audit_file "$ws" "$kind")" "$text"; then
        install_text "$(audit_file "$ws" "$kind")" "$text"
        if [ "$kind" = timer ]; then rewritten_timers+=("$(audit_unit "$ws")"); fi
      fi
    done
  done
fi
if [ "$login_assist" = true ]; then
  for n in "${login_assist_names[@]}"; do
    text=$(login_assist_text "$n") || die "cannot render $n"
    if ! text_ok "$units_dir/$n" "$text"; then
      install_text "$units_dir/$n" "$text"
      case $n in *.timer) rewritten_timers+=("${login_assist_instances[@]}") ;; esac
    fi
  done
fi
while IFS= read -r f; do rm -f -- "$f"; changed=1; done < <(stale_list)
if [ "$changed" != 0 ]; then
  sc daemon-reload
  # systemd keeps a running unit on its old definition: say which ones need a restart (a running browser keeps its windows, so this is never done silently)
  restart_needed=()
  for n in "${!rewritten[@]}"; do is_active "$n" && restart_needed+=("$n"); done
  [ ${#restart_needed[@]} -eq 0 ] || echo "changed units run on their old definition until restarted: systemctl --user restart ${restart_needed[*]}"
fi

enable_unit() { # a rewritten unit is re-enabled: a changed [Install] section must drop the old wants link
  if [ -n "${rewritten[$1]:-}" ] && is_enabled "$1"; then sc reenable "$1.service" >/dev/null
  elif ! is_enabled "$1"; then sc enable "$1.service" >/dev/null; fi
}
to_start=()
start_unit() {
  is_active "$1" && return 0
  sc start "$1.service" || echo "warning: $1.service failed to start" >&2
  to_start+=("$1")
}

# Only stopped units are started: a running browser keeps its windows; a changed unit takes effect at its next restart.
progress unit-starts
for n in "${started_units[@]}"; do
  enable_unit "$n"
  unit_locked "$n" || start_unit "$n"
done
# restarts units that ended `failed` (never an operator-stopped one), whether or not a profile is signed in yet
sc enable --now "$revive_unit.timer" >/dev/null || echo "warning: $revive_unit.timer failed to start" >&2
# the control pass and the audits are driven by their timers; an enabled and running timer is left alone (never restarted)
for n in "${rewritten_timers[@]}"; do # a rewritten schedule takes effect now (restarting a timer never interrupts a running pass or audit)
  if timer_on "$n"; then sc restart "$n.timer" || echo "warning: $n.timer failed to restart" >&2; fi
done
if control_active && ! timer_on "$control_unit"; then sc enable --now "$control_unit.timer" >/dev/null || echo "warning: $control_unit.timer failed to start" >&2; fi
if [ "$audit_timers" = true ]; then
  for ws in "${workspaces[@]}"; do
    timer_on "$(audit_unit "$ws")" || sc enable --now "$(audit_unit "$ws").timer" >/dev/null || echo "warning: $(audit_unit "$ws").timer failed to start" >&2
  done
fi
# logins live in the browser profiles: report, never fake. The --apply guardian of a workspace is enabled and
# started only once its profile is signed in.
progress login-checks
signed_out=()
unreachable=()
desktop_browser=0
login_held=()
for ws in "${workspaces[@]}"; do
  if ! hold_profile "$ws"; then login_held+=("$ws"); continue; fi
  state=unreachable
  for _ in $(seq "$login_attempts"); do
    state=$(login_state "${ws_port[$ws]}")
    [ "$state" != unreachable ] && break
    sleep "$login_wait"
  done
  case "$state" in
    yes)
      # the --private-display flag claims that no human window is shared: never start the guardian against a browser that is still on the desktop
      if [ "$ws" = home ] && home_browser_on_desktop; then
        desktop_browser=1
        # a running guardian would take the flag from its next restart
        if is_active chatgpt-guardian-home; then sc stop chatgpt-guardian-home.service; fi
      else
        enable_unit "chatgpt-guardian-${ws_unit[$ws]}"; start_unit "chatgpt-guardian-${ws_unit[$ws]}"
      fi ;;
    no) signed_out+=("$ws") ;;
    *) unreachable+=("$ws") ;;
  esac
  release_profile
done

# The home guardian refuses to start while the home browser shows another account (its ExecStartPre `relogin check --refuse-other`):
# that unit is down for a reason apply can name, not for want of a display. Fails unless the check itself refuses (exit 1).
# It is only a hint on an error path, so it never waits like the guardian's own start check (30 s + 40 s by default): 5 s + 10 s.
home_refusal() {
  local out rc=0
  [ -n "$home_domain" ] || return 1
  out=$(CHATGPT_RELOGIN_DOMAIN="$home_domain" CHATGPT_RELOGIN_DEVTOOLS_PORT="$((10#$home_port))" \
    CHATGPT_RELOGIN_ACCOUNT_TIMEOUT="${CHATGPT_RELOGIN_ACCOUNT_TIMEOUT:-5}" CHATGPT_RELOGIN_PROBE_TIMEOUT="${CHATGPT_RELOGIN_PROBE_TIMEOUT:-10}" \
    "$here/relogin" check --refuse-other 2>&1) || rc=$?
  [ "$rc" = 1 ] || return 1
  printf '%s' "$out"
}
down_hint() { # down_hint UNIT...: what to look at for the units that did not come up
  local refusal
  if [[ " $* " == *" chatgpt-guardian-home "* ]] && refusal=$(home_refusal); then
    echo "journalctl --user -u <unit>; the home guardian refuses to start: $refusal; sign in to the home browser with an account of the email domain $home_domain (chatgpt-guardian-profile-sync pull home)"
  else
    echo "journalctl --user -u <unit>; the home browser needs the desktop session's DISPLAY"
  fi
}

# the started units must come up (a browser waits for its display; give them time before judging)
down=()
for n in "${to_start[@]}"; do
  unit_locked "$n" && continue
  for _ in $(seq "$start_wait"); do is_active "$n" && break; sleep 1; done
  is_active "$n" || down+=("$n")
done
# the login helper timers go on last: its first run (the timer fires at once) stops units of a signed-out account, which the checks above must not mistake for failed starts
if [ "$login_assist" = true ]; then
  for n in "${login_assist_instances[@]}"; do
    timer_on "$n" || sc enable --now "$n.timer" >/dev/null || echo "warning: $n.timer failed to start" >&2
  done
fi
# -- home native scanner activation ------------------------------------------------------------
# Every home gate must pass; an unrelated glide login problem cannot strand the home timer.
native_home_ready() {
  [ "$desktop_browser" != 1 ] || return 1
  local item
  for item in "${signed_out[@]}" "${unreachable[@]}" "${login_held[@]}"; do
    [ "$item" != home ] || return 1
  done
  for item in "${down[@]}"; do
    case "$item" in chatgpt-guardian-home|chatgpt-guardian-home-*) return 1 ;; esac
  done
  is_active chatgpt-guardian-home && is_active chatgpt-guardian-home-browser && is_active chatgpt-guardian-home-observer
}
native_error=0
native_deferred=0
if [ "$native_stall_home" = true ]; then
  progress native-scanner
  if native_home_ready; then
    native_setup || native_error=1
  else
    # The early pass may have deferred while the venv was broken. After repair,
    # withdraw known old policy even when the home profile must remain untouched.
    native_setup --disable-only || native_error=1
    if native_detail=$(native_setup --check); then
      :
    else
      native_rc=$?
      if [ "$native_rc" = 3 ]; then native_deferred=1; else native_error=1; fi
    fi
    if [ "$native_deferred" = 1 ]; then
      native_detail=${native_detail#drift: }
      native_detail=${native_detail:-home native scanner configuration differs}
      echo "home native scanner: activation deferred: $native_detail"
    fi
  fi
fi
if [ "$native_error" = 1 ]; then
  echo "home native scanner provisioning failed (see its private log)" >&2
fi
# -- account diagnostics -----------------------------------------------------------------------
progress account-diagnostics
if [ ${#down[@]} -gt 0 ]; then
  die "not running after start: ${down[*]} ($(down_hint "${down[@]}"))"
fi
if [ ${#login_held[@]} -gt 0 ]; then
  echo "login session in progress for ${login_held[*]} (relogin / profile-sync / the login helper holds the profile): its units, DevTools port and sign-in were left alone"
fi
if [ ${#unreachable[@]} -gt 0 ]; then
  die "the DevTools port of ${unreachable[*]} did not answer: its browser is not up (journalctl --user -u chatgpt-guardian-<workspace>-browser)"
fi
if [ "$desktop_browser" = 1 ]; then
  manual "the home browser still runs on the desktop display, not on the private display :112, so the home guardian was not started or, when it was running, stopped (its --private-display flag would claim a window that is shared with this desktop): restart $home_browser_unit.service (its window closes, the profile and its tabs are restored), then run apply again"
fi
if [ ${#signed_out[@]} -gt 0 ]; then
  if [ "$home_private_display" = true ]; then home_login="home = its private display :112 (no window on this desktop: stop the home units and sign in with a normal Chrome window on the profile ~/.local/share/agent-tools/chatgpt-guardian/profiles/home), DevTools port $home_port"
  else home_login="home = the browser window on this desktop, DevTools port $home_port"; fi
  manual "sign in to ChatGPT in the guardian browser profile(s): ${signed_out[*]} ($home_login; glide.vc = the private display :111, port $glide_port: run finish-setup, its step glide-chatgpt-login stops the glide units, opens the profile in a normal Chrome window, waits until you have signed in and closed it and starts the units again); then run apply again"
fi
if [ "$native_error" = 1 ]; then
  progress native-scanner
  die "home native scanner provisioning failed (see its private log)"
fi
if [ "$native_deferred" = 1 ]; then
  progress native-scanner
  manual "home native scanner activation is deferred: $native_detail; resolve the reported condition and run apply again"
fi
