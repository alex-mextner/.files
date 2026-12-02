"""ubuntu-pc finish step `obsolete-cleanup`: twelve finished one-off files, removed on request and nothing else."""
import pathlib
import stat
import subprocess
import tomllib

ROOT = pathlib.Path(__file__).resolve().parent.parent
PROFILE = ROOT / "ubuntu"
SCRIPT = PROFILE / "machines/ubuntu-pc/scripts/obsolete-cleanup"
MACHINE = PROFILE / "machines/ubuntu-pc/machine.toml"

UNITS = [
    "rig-duty-20261027.service",
    "rig-duty-20261027.timer",
    "rig-duty-20261027-expiry.service",
    "rig-duty-20261027-expiry.timer",
    "chekhov-cutover-retry.service",
    "chekhov-cutover-retry.timer",
    "hsw-heartbeat-20261021.service",
    "hsw-heartbeat-20261021.timer",
]
UNIT_DROPIN = "guardian-glide-relogin-ha-20261027.service.d"
BINS = [
    "remove-firefox-snap.sh",
    "hypercal-stage-qa-pc.bak-20261028T151408Z",
    "hypercal-stage-qa-pc.bak-20261028T200719Z",
]
# Neighbours that look alike and must survive: a live unit with the same prefix, the live wrapper the backups came from.
UNITS_IN_ORDER = [
    "rig-duty-20261027.timer",
    "rig-duty-20261027-expiry.timer",
    "chekhov-cutover-retry.timer",
    "hsw-heartbeat-20261021.timer",
    "rig-duty-20261027.service",
    "rig-duty-20261027-expiry.service",
    "chekhov-cutover-retry.service",
    "hsw-heartbeat-20261021.service",
]
KEEP_UNITS = ["rig-duty.service", "hsw-heartbeat.timer", "chatgpt-guardian-home.service"]
KEEP_BINS = ["hypercal-stage-qa-pc", "remove-firefox-snap", "omp"]

FAKE_SYSTEMCTL = """#!/bin/sh
printf '%s\\n' "$*" >> "$FAKE_STATE/systemctl"
exit 0
"""


class Home:
    def __init__(self, base: pathlib.Path):
        self.home = base / "home"
        self.units = self.home / ".config/systemd/user"
        self.bin = self.home / ".local/bin"
        self.state = base / "state"
        self.fakes = base / "fakes"
        for directory in (self.units, self.bin, self.state, self.fakes):
            directory.mkdir(parents=True)
        for name in UNITS + KEEP_UNITS:
            (self.units / name).write_text("[Unit]\n", encoding="utf-8")
        (self.units / UNIT_DROPIN).mkdir()
        (self.units / UNIT_DROPIN / "90-verified-account-domain.conf").write_text("[Service]\n", encoding="utf-8")
        for name in BINS + KEEP_BINS:
            (self.bin / name).write_text("#!/bin/sh\n", encoding="utf-8")
        systemctl = self.fakes / "systemctl"
        systemctl.write_text(FAKE_SYSTEMCTL, encoding="utf-8")
        systemctl.chmod(systemctl.stat().st_mode | stat.S_IXUSR)

    def run(self, *args, stdin="", lang="en", **env):
        full = {
            "PATH": f"{self.fakes}:/usr/bin:/bin",
            "HOME": str(self.home),
            "FAKE_STATE": str(self.state),
            "UBUNTU_TWEAK_LANG": lang,
            **env,
        }
        return subprocess.run(
            [str(SCRIPT), *args], env=full, input=stdin, capture_output=True, text=True, timeout=30, check=False
        )

    def systemctl_calls(self):
        log = self.state / "systemctl"
        return log.read_text(encoding="utf-8").splitlines() if log.exists() else []

    def leftovers(self):
        return sorted(
            [name for name in UNITS + [UNIT_DROPIN] if (self.units / name).exists()]
            + [name for name in BINS if (self.bin / name).exists()]
        )


def test_check_names_every_leftover_and_fails(tmp_path):
    result = Home(tmp_path).run("check")
    assert result.returncode == 1
    assert result.stdout.count("still there:") == 12


def test_answer_y_removes_exactly_the_twelve_and_keeps_the_neighbours(tmp_path):
    home = Home(tmp_path)
    result = home.run("run", stdin="y\n")
    assert result.returncode == 0, result.stderr
    assert home.leftovers() == []
    assert sorted(p.name for p in home.units.iterdir()) == sorted(KEEP_UNITS)
    assert sorted(p.name for p in home.bin.iterdir()) == sorted(KEEP_BINS)
    assert home.run("check").returncode == 0


def test_every_existing_unit_is_stopped_and_disabled_one_by_one_before_the_files_go_and_the_manager_reloads(tmp_path):
    home = Home(tmp_path)
    home.run("run", stdin="Y\n")
    calls = home.systemctl_calls()
    assert calls[:-1] == [f"--user disable --now {unit}" for unit in UNITS_IN_ORDER]
    assert calls[-1] == "--user daemon-reload"


def test_a_unit_that_is_already_gone_does_not_keep_the_others_from_being_disabled(tmp_path):
    home = Home(tmp_path)
    (home.units / "chekhov-cutover-retry.timer").unlink()
    (home.units / "rig-duty-20261027.service").unlink()
    result = home.run("run", stdin="y\n")
    assert result.returncode == 0, result.stderr
    stopped = [call.rsplit(" ", 1)[1] for call in home.systemctl_calls() if "disable" in call]
    assert stopped == [u for u in UNITS_IN_ORDER if u not in ("chekhov-cutover-retry.timer", "rig-duty-20261027.service")]
    assert home.leftovers() == []


def test_a_failing_reload_is_not_a_failed_removal(tmp_path):
    home = Home(tmp_path)
    (home.fakes / "systemctl").write_text(
        "#!/bin/sh\nprintf '%s\\n' \"$*\" >> \"$FAKE_STATE/systemctl\"\ncase \"$*\" in *daemon-reload*) exit 1;; esac\nexit 0\n",
        encoding="utf-8",
    )
    result = home.run("run", stdin="y\n")
    assert result.returncode == 0
    assert home.leftovers() == []
    assert "could not be reloaded" in result.stdout
    assert "some removals failed" not in result.stdout


def test_a_dangling_symlink_leftover_is_found_and_removed(tmp_path):
    home = Home(tmp_path)
    (home.bin / "remove-firefox-snap.sh").unlink()
    (home.bin / "remove-firefox-snap.sh").symlink_to(tmp_path / "nowhere")
    assert "remove-firefox-snap.sh" in home.run("check").stdout
    home.run("run", stdin="y\n")
    assert not (home.bin / "remove-firefox-snap.sh").is_symlink()


def test_a_failing_removal_is_reported_and_exits_1(tmp_path):
    home = Home(tmp_path)
    (home.units / UNIT_DROPIN / "90-verified-account-domain.conf").chmod(0o000)
    (home.units / UNIT_DROPIN).chmod(0o500)
    try:
        result = home.run("run", stdin="y\n")
    finally:
        (home.units / UNIT_DROPIN).chmod(0o700)
    assert result.returncode == 1
    assert "some removals failed" in result.stdout


def test_any_other_answer_removes_nothing_and_stops_nothing(tmp_path):
    for index, answer in enumerate(("", "n\n", "yes please\n")):
        home = Home(tmp_path / f"answer-{index}")
        result = home.run("run", stdin=answer)
        assert result.returncode == 1
        assert len(home.leftovers()) == 12
        assert home.systemctl_calls() == []


def test_dry_run_only_shows(tmp_path):
    home = Home(tmp_path)
    result = home.run("run", UBUNTU_TWEAK_FINISH_DRY_RUN="1")
    assert result.returncode == 0
    assert "dry run: nothing was removed" in result.stdout
    assert len(home.leftovers()) == 12
    assert home.systemctl_calls() == []


def test_arguments_after_the_subcommand_cannot_add_paths(tmp_path):
    home = Home(tmp_path)
    victim = tmp_path / "victim"
    victim.write_text("keep me", encoding="utf-8")
    home.run("run", str(victim), stdin="y\n")
    assert victim.read_text(encoding="utf-8") == "keep me"
    assert home.leftovers() == []  # the real twelve went, so the run did not stop early


def test_a_second_run_finds_nothing_and_still_succeeds(tmp_path):
    home = Home(tmp_path)
    home.run("run", stdin="y\n")
    second = home.run("run", stdin="y\n")
    assert second.returncode == 0


def test_russian_prompt(tmp_path):
    result = Home(tmp_path).run("run", stdin="n\n", lang="ru")
    assert "Удалить? [y/N]" in result.stdout


def test_usage_error(tmp_path):
    assert Home(tmp_path).run("bogus").returncode == 2


def test_machine_toml_declares_the_step_with_the_script_as_check_and_run():
    machine = tomllib.loads(MACHINE.read_text(encoding="utf-8"))
    step = next(s for s in machine["finish"]["steps"] if s["id"] == "obsolete-cleanup")
    assert step["check"] == ["./machines/ubuntu-pc/scripts/obsolete-cleanup", "check"]
    assert step["run"] == ["./machines/ubuntu-pc/scripts/obsolete-cleanup", "run"]
    assert step["optional"] is True
    assert step["title_ru"] and step["why_ru"] and step["action_ru"]
