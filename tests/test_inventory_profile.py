"""The 2026-11-03 inventory entries of the ubuntu profile: package lists, the browser default, the unit enable list and the
opt-in modules of the ubuntu-pc overlay stay what the decisions recorded in their comments say."""
import pathlib
import re
import tomllib

ROOT = pathlib.Path(__file__).resolve().parent.parent
PROFILE = ROOT / "ubuntu"
PC = PROFILE / "machines/ubuntu-pc"


def load(path):
    return tomllib.loads(path.read_text(encoding="utf-8"))


def test_the_packages_the_machine_had_by_hand_are_declared():
    shared = load(PROFILE / "packages.toml")
    assert {"fonts-dejavu", "imagemagick", "mtools", "openscad", "sshfs"} <= set(shared["apt"])
    assert {"actionlint", "ffmpeg", "semgrep", "shfmt", "trivy", "zizmor"} <= set(shared["brew"])
    assert "pip-audit" in shared["uv"]
    pc = load(PC / "packages.toml")
    assert {"thunderbird", "vlc", "1password", "telegram-desktop"} <= set(pc["snap"])


def test_snap_runtimes_are_never_listed_as_packages():
    pc = load(PC / "packages.toml")
    assert not [name for name in pc["snap"] if re.match(r"(core\d*|gnome-|mesa-|kf6-|gtk-common)", name)]


def test_default_browser_is_the_stable_desktop_id_not_the_generated_wrapper():
    text = (PC / "files/.config/mimeapps.list").read_text(encoding="utf-8")
    assert "userapp-Firefox" not in text
    defaults = dict(line.split("=", 1) for line in text.split("[Added")[0].splitlines() if "=" in line)
    for key in ("x-scheme-handler/http", "x-scheme-handler/https", "text/html", "x-scheme-handler/about", "x-scheme-handler/unknown"):
        assert defaults[key] == "firefox.desktop", key


def test_units_enable_list_names_only_units_whose_executable_is_in_the_profile():
    enabled = load(PC / "units.toml")["enable"]
    assert enabled == [
        "guardian-tunnel.service",
        "ha-host-actions.service",
        "odroid-remote-log.service",
    ]  # omp-auth-broker.service stays off: its real program is not in the profile and Restart=always would retry for ever
    for unit in enabled:
        unit_file = next(path for path in (PC / "files/.config/systemd/user", PROFILE / "files/.config/systemd/user") if (path / unit).exists()) / unit
        exec_start = next(line for line in unit_file.read_text(encoding="utf-8").splitlines() if line.startswith("ExecStart="))
        script = pathlib.Path(exec_start.split("=", 1)[1].split()[0].replace("%h/", "")).name
        assert (PC / "files/.local/bin" / script).exists() or (PROFILE / "files/.local/bin" / script).exists(), unit
        assert not next(
            line for line in unit_file.read_text(encoding="utf-8").splitlines() if line.startswith("Restart=")
        ).startswith("Restart=always") or script != "omp", unit


def test_the_disk_block_matches_the_reformatted_usb_disk():
    mounts = load(PC / "machine.toml")["modules"]["disks"]["mounts"]
    assert "mac-backups" not in mounts
    assert mounts["backups"]["fstype"] == "ext4"
    assert mounts["backups"]["uuid"] == "b93572e7-27ab-4390-be44-bb1089d013d7"


def test_overlay_enables_the_pinned_apps_and_keeps_the_decisions_off():
    modules = load(PC / "machine.toml")["modules"]
    apps = modules["user-local-apps"]["apps"]
    assert set(apps) == {"google-chrome", "blender", "node", "snapmaker-orca"}
    for name, app in apps.items():
        assert re.fullmatch(r"[0-9a-f]{64}", app["sha256"]), name
        assert app["version"] not in ("latest", "stable", "current"), name
    assert modules["user-local-apps"]["enabled"] is True
    assert modules["chrome-userns-apparmor"]["enabled"] is True
    assert modules["chrome-userns-apparmor"]["accept_user_writable_binary"] is True  # the default path is under HOME
    assert modules["service-diet"]["enabled"] is True
    for undecided in ("apt-updates", "nvidia-power", "webkit-test-deps"):
        assert undecided not in modules, f"{undecided} is a decision the owner has not made"


def test_service_diet_lists_only_the_modem_manager_and_never_what_the_module_keeps():
    disable = load(PC / "machine.toml")["modules"]["service-diet"]["disable"]
    assert disable == ["ModemManager.service"]  # avahi/cups-browsed wait for the owner's mDNS decision (comment in machine.toml)
    assert not {"bluetooth.service", "cups.service", "snapd.service", "NetworkManager.service"} & set(disable)


def test_zshrc_sources_autosuggestions_only_when_the_package_is_there():
    text = (PC / "files/.zshrc").read_text(encoding="utf-8")
    assert "[ -r /usr/share/zsh-autosuggestions/zsh-autosuggestions.zsh ] && source" in text


def test_the_orca_launcher_has_one_owner_the_user_local_apps_module():
    assert not (PC / "files/.local/share/applications/snapmaker-orca.desktop").exists()
    assert ".local/share/applications/snapmaker-orca.desktop" not in load(PROFILE / "profile.toml")["capture"]["machine_files"]
    assert "snapmaker-orca" in load(PC / "machine.toml")["modules"]["user-local-apps"]["apps"]
