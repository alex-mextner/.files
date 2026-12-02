"""modules/solidcraft/install.sh against a throwaway HOME, a fake AppImage and a fake curl.

Nothing here touches the real $HOME or the network. The fake AppImage is a shell script that answers
`--appimage-extract PATTERN` like the real runtime (it writes squashfs-root/ into the working directory) and
otherwise records that it was STARTED, which the module must never do. The fake curl copies the fake AppImage
to the -o target. The pin (version and SHA-256) is a pin.conf next to a copy of install.sh in the fixture, so
the tests pin the fake and never weaken the real pin.
"""

import hashlib
import os
import shutil
import stat
import subprocess
import tempfile
import unittest

MODULE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

ICON_SIZES = ("16x16", "48x48", "512x512")

FAKE_APPIMAGE = """#!/bin/sh
# fake SolidCraft AppImage %(tag)s
if [ "$1" = --appimage-extract ]; then
  mkdir -p squashfs-root/usr/share/applications squashfs-root/usr/share/icons/hicolor
  case "$2" in
  usr/share/applications/*)
    printf '[Desktop Entry]\\nType=Application\\nName=SolidCraft\\nExec=solidcraft %%%%f\\nTryExec=solidcraft\\nIcon=io.tangencylabs.solidcraft\\n' \\
      > squashfs-root/usr/share/applications/io.tangencylabs.solidcraft.desktop ;;
  usr/share/icons/*)
    for s in 16x16 48x48 512x512; do
      mkdir -p "squashfs-root/usr/share/icons/hicolor/$s/apps"
      echo "icon %(tag)s $s" > "squashfs-root/usr/share/icons/hicolor/$s/apps/io.tangencylabs.solidcraft.png"
    done ;;
  esac
  exit 0
fi
echo "STARTED $*" >> "$STUB_LOG"
"""

CURL = """#!/bin/sh
echo "curl $*" >> "$STUB_LOG"
[ -z "${CURL_FAIL:-}" ] || exit "$CURL_FAIL"
while [ $# -gt 0 ]; do
  if [ "$1" = -o ]; then out=$2; fi
  shift
done
cp "$FAKE_DOWNLOAD" "$out"
"""

CACHE = """#!/bin/sh
echo "gtk-update-icon-cache $*" >> "$STUB_LOG"
"""


def write_exe(path, text):
    with open(path, "w") as fh:
        fh.write(text)
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)


def sha(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


class SolidCraft(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home = os.path.join(self.tmp, "home")
        self.stubs = os.path.join(self.tmp, "stubs")
        self.module = os.path.join(self.tmp, "module")
        for d in (self.home, self.stubs, self.module):
            os.makedirs(d)
        self.log = os.path.join(self.tmp, "calls.log")
        open(self.log, "w").close()
        self.download = os.path.join(self.tmp, "download.AppImage")
        write_exe(self.download, FAKE_APPIMAGE % {"tag": "v1"})
        write_exe(os.path.join(self.stubs, "curl"), CURL)
        write_exe(os.path.join(self.stubs, "gtk-update-icon-cache"), CACHE)
        shutil.copy(os.path.join(MODULE, "install.sh"), self.module)
        self.pin(self.download)
        self.script = os.path.join(self.module, "install.sh")
        self.app = os.path.join(self.home, "Applications/SolidCraft.AppImage")
        self.desktop = os.path.join(self.home, ".local/share/applications/io.tangencylabs.solidcraft.desktop")
        self.cli = os.path.join(self.home, ".local/bin/solidcraft-cli")

    def pin(self, appimage):
        digest = sha(appimage)
        with open(os.path.join(self.module, "pin.conf"), "w") as fh:
            fh.write("VERSION=9.9.9\nSHA256_x86_64=%s\nSHA256_aarch64=%s\n" % (digest, digest))

    def run_script(self, *args, **env):
        full = {
            "HOME": self.home,
            "PATH": self.stubs + ":/usr/bin:/bin",
            "STUB_LOG": self.log,
            "FAKE_DOWNLOAD": self.download,
            "TMPDIR": self.tmp,
        }
        full.update(env)
        return subprocess.run(["sh", self.script, *args], env=full, capture_output=True, text=True, check=False)

    def calls(self):
        with open(self.log) as fh:
            return fh.read().splitlines()

    def icon(self, size):
        return os.path.join(self.home, ".local/share/icons/hicolor", size, "apps/io.tangencylabs.solidcraft.png")

    def snapshot(self):
        seen = {}
        for root, _dirs, files in os.walk(self.home):
            for name in files:
                path = os.path.join(root, name)
                seen[path] = (sha(path), os.stat(path).st_mode)
        return seen

    def test_install_writes_the_appimage_launcher_icons_and_wrapper_and_check_passes(self):
        res = self.run_script()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertTrue(os.access(self.app, os.X_OK))
        self.assertEqual(sha(self.app), sha(self.download))
        with open(self.desktop) as fh:
            desktop = fh.read()
        self.assertIn('Exec="%s" %%F\n' % self.app, desktop)
        self.assertNotIn("TryExec", desktop)
        self.assertIn("Icon=io.tangencylabs.solidcraft", desktop)
        for size in ICON_SIZES:
            with open(self.icon(size)) as fh:
                self.assertEqual(fh.read(), "icon v1 %s\n" % size)
        with open(self.cli) as fh:
            self.assertEqual(
                fh.read(),
                '#!/bin/sh\n# solidcraft-cli wrapper written by the SolidCraft AppImage\nSOLIDCRAFT_APPIMAGE_CLI=1 exec "%s" "$@"\n' % self.app,
            )
        self.assertTrue(os.access(self.cli, os.X_OK))
        self.assertEqual(self.run_script("--check").returncode, 0)
        # the GUI was never started, only asked to list its own files
        self.assertEqual([c for c in self.calls() if c.startswith("STARTED")], [])
        self.assertEqual([c for c in self.calls() if c.startswith("gtk-update-icon-cache")],
                         ["gtk-update-icon-cache -f -t %s" % os.path.join(self.home, ".local/share/icons/hicolor")])

    def test_check_on_a_bare_machine_is_drift_and_changes_nothing(self):
        res = self.run_script("--check")
        self.assertEqual(res.returncode, 3, res.stdout + res.stderr)
        self.assertIn("MISSING: %s" % self.app, res.stdout)
        self.assertEqual(os.listdir(self.home), [])
        self.assertEqual(self.calls(), [])

    def test_plan_is_read_only_and_names_the_download_and_its_hash(self):
        res = self.run_script("--plan")
        self.assertEqual(res.returncode, 0)
        self.assertIn("download https://github.com/tangency-labs/solidcraft/releases/download/v9.9.9/", res.stdout)
        self.assertIn(sha(self.download), res.stdout)
        self.assertEqual(os.listdir(self.home), [])
        self.assertEqual(self.calls(), [])

    def test_second_run_downloads_and_writes_nothing(self):
        self.run_script()
        before, calls = self.snapshot(), self.calls()
        mtimes = {p: os.stat(p).st_mtime_ns for p in before}
        res = self.run_script()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual({p: os.stat(p).st_mtime_ns for p in before}, mtimes)
        self.assertEqual(self.calls(), calls)
        self.assertIn("nothing to do", self.run_script("--plan").stdout)

    def test_a_download_with_the_wrong_hash_replaces_nothing(self):
        self.run_script()
        with open(self.app, "a") as fh:
            fh.write("# tampered\n")
        tampered = sha(self.app)
        write_exe(self.download, FAKE_APPIMAGE % {"tag": "evil"})  # no longer what pin.conf pins
        res = self.run_script()
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn("pinned", res.stderr)
        self.assertEqual(sha(self.app), tampered, "the existing file was replaced by an unverified download")
        self.assertEqual([n for n in os.listdir(os.path.dirname(self.app)) if ".part" in n], [])

    def test_a_different_appimage_is_drift_and_install_replaces_it_with_the_pinned_one(self):
        self.run_script()
        with open(self.app, "a") as fh:
            fh.write("# an older release\n")
        res = self.run_script("--check")
        self.assertEqual(res.returncode, 3)
        self.assertIn("DIFFERENT: %s" % self.app, res.stdout)
        self.assertEqual(self.run_script().returncode, 0)
        self.assertEqual(sha(self.app), sha(self.download))
        self.assertEqual(self.run_script("--check").returncode, 0)

    def test_missing_or_changed_launcher_icon_and_wrapper_are_each_drift_and_repaired(self):
        self.run_script()
        os.remove(self.desktop)
        os.remove(self.icon("48x48"))
        with open(self.icon("16x16"), "w") as fh:
            fh.write("stale\n")
        with open(self.cli, "w") as fh:
            fh.write("#!/bin/sh\n# solidcraft-cli wrapper written by the SolidCraft AppImage\nexit 1\n")
        res = self.run_script("--check")
        self.assertEqual(res.returncode, 3)
        for path in (self.desktop, self.icon("48x48"), self.icon("16x16"), self.cli):
            self.assertIn("MISSING: %s" % path, res.stdout)
        self.assertEqual(len(res.stdout.splitlines()), 4)
        downloads = [c for c in self.calls() if c.startswith("curl")]
        self.assertEqual(self.run_script().returncode, 0)
        self.assertEqual([c for c in self.calls() if c.startswith("curl")], downloads, "an intact AppImage was downloaded again")
        self.assertEqual(self.run_script("--check").returncode, 0)

    def test_a_foreign_wrapper_is_blocked_never_overwritten(self):
        self.run_script()
        with open(self.cli, "w") as fh:
            fh.write("#!/bin/sh\necho mine\n")
        res = self.run_script("--check")
        self.assertEqual(res.returncode, 3)
        self.assertIn("BLOCKED: %s" % self.cli, res.stdout)
        res = self.run_script()
        self.assertEqual(res.returncode, 10, res.stdout + res.stderr)
        with open(self.cli) as fh:
            self.assertIn("echo mine", fh.read())

    def test_a_stray_chrome_web_app_launcher_is_flagged_and_removed_but_other_entries_stay(self):
        self.run_script()
        apps = os.path.dirname(self.desktop)
        stray = os.path.join(apps, "chrome-hifjfjbippedfmikeojkmlokohdnfmkk-Default.desktop")
        other = os.path.join(apps, "chrome-abcdef-Default.desktop")
        with open(stray, "w") as fh:
            fh.write("[Desktop Entry]\nName=SolidCraft\nExec=/opt/chrome --profile-directory=Default --app-id=hifjfjbippedfmikeojkmlokohdnfmkk\n")
        with open(other, "w") as fh:
            fh.write("[Desktop Entry]\nName=Something Else\nExec=/opt/chrome --app-id=abcdef\n")
        res = self.run_script("--check")
        self.assertEqual(res.returncode, 3)
        self.assertIn("STRAY: %s" % stray, res.stdout)
        self.assertNotIn(other, res.stdout)
        self.assertEqual(self.run_script().returncode, 0)
        self.assertFalse(os.path.exists(stray))
        self.assertTrue(os.path.exists(other))
        self.assertTrue(os.path.exists(self.desktop))

    def test_a_network_failure_is_the_transient_exit_and_leaves_nothing_behind(self):
        res = self.run_script(CURL_FAIL="6")
        self.assertEqual(res.returncode, 75, res.stdout + res.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.home, ".local")))
        self.assertEqual(os.listdir(os.path.join(self.home, "Applications")), [])

    def test_an_http_error_is_final(self):
        res = self.run_script(CURL_FAIL="22")
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)

    def test_a_missing_gtk_update_icon_cache_is_tolerated(self):
        os.remove(os.path.join(self.stubs, "gtk-update-icon-cache"))
        tools = os.path.join(self.tmp, "tools")
        os.makedirs(tools)
        for name in ("sh", "mkdir", "cp", "mv", "rm", "cmp", "dirname", "mktemp", "cat", "sed", "grep", "find", "sort", "tr", "cut",
                     "sha256sum", "chmod", "uname"):
            found = shutil.which(name, path="/usr/bin:/bin")
            if found:
                os.symlink(found, os.path.join(tools, name))
        os.symlink(os.path.join(self.stubs, "curl"), os.path.join(tools, "curl"))
        res = self.run_script(PATH=tools)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertTrue(os.path.exists(self.icon("512x512")))

    def stale_cache(self):
        hicolor = os.path.join(self.home, ".local/share/icons/hicolor")
        os.makedirs(hicolor)
        path = os.path.join(hicolor, "icon-theme.cache")
        with open(path, "w") as fh:
            fh.write("a cache that lacks SolidCraft\n")
        return path

    def test_a_stale_icon_cache_is_removed_when_the_updater_fails(self):
        # GTK trusts an existing cache over the directories, so one that lacks the new icons would keep hiding them
        cache = self.stale_cache()
        write_exe(os.path.join(self.stubs, "gtk-update-icon-cache"), "#!/bin/sh\nexit 1\n")
        res = self.run_script()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertFalse(os.path.exists(cache))
        self.assertIn("could not be rebuilt", res.stderr)

    def test_a_stale_icon_cache_is_removed_when_there_is_no_updater(self):
        cache = self.stale_cache()
        os.remove(os.path.join(self.stubs, "gtk-update-icon-cache"))
        tools = os.path.join(self.tmp, "tools")
        os.makedirs(tools)
        for name in ("sh", "mkdir", "cp", "mv", "rm", "cmp", "dirname", "mktemp", "cat", "sed", "grep", "find", "sort", "tr", "cut",
                     "sha256sum", "chmod", "uname"):
            found = shutil.which(name, path="/usr/bin:/bin")
            if found:
                os.symlink(found, os.path.join(tools, name))
        os.symlink(os.path.join(self.stubs, "curl"), os.path.join(tools, "curl"))
        res = self.run_script(PATH=tools)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertFalse(os.path.exists(cache))

    def test_the_stale_cache_is_gone_before_the_icons_are_written_and_the_updater_rebuilds_it(self):
        cache = self.stale_cache()
        self.run_script()
        self.assertFalse(os.path.exists(cache))
        self.assertEqual([c for c in self.calls() if c.startswith("gtk-update-icon-cache")],
                         ["gtk-update-icon-cache -f -t %s" % os.path.join(self.home, ".local/share/icons/hicolor")])

    def test_no_temporary_file_is_left_behind(self):
        self.run_script()
        leftovers = [n for _r, _d, files in os.walk(self.home) for n in files if ".tmp" in n or ".part" in n]
        self.assertEqual(leftovers, [])

    def test_a_symlinked_old_appimage_is_replaced_and_the_files_name_the_new_one(self):
        old = os.path.join(self.tmp, "old.AppImage")
        write_exe(old, FAKE_APPIMAGE % {"tag": "old"})
        os.makedirs(os.path.dirname(self.app))
        os.symlink(old, self.app)
        res = self.run_script()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertFalse(os.path.islink(self.app))
        with open(self.desktop) as fh:
            self.assertIn('Exec="%s" %%F\n' % os.path.realpath(self.app), fh.read())
        self.assertEqual(self.run_script("--check").returncode, 0)

    def test_a_cancel_stops_the_installation_before_it_deletes_anything(self):
        self.run_script()
        stray = os.path.join(os.path.dirname(self.desktop), "chrome-zzz.desktop")
        with open(stray, "w") as fh:
            fh.write("[Desktop Entry]\nName=SolidCraft\nExec=/opt/chrome --app-id=zzz\n")
        os.remove(self.icon("16x16"))  # makes the installer rebuild the icon cache, where the stub cancels it
        write_exe(os.path.join(self.stubs, "gtk-update-icon-cache"), "#!/bin/sh\nkill -TERM $PPID\nsleep 1\n")
        res = self.run_script()
        self.assertNotEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertTrue(os.path.exists(stray), "the installation went on after the cancel")

    def test_a_symlinked_applications_directory_gets_the_canonical_path_like_the_AppRun_does(self):
        # AppRun writes `readlink -f $APPIMAGE` into Exec= and the wrapper; a different spelling would be rewritten at every GUI start
        real = os.path.join(self.tmp, "storage/apps")
        os.makedirs(real)
        os.symlink(real, os.path.join(self.home, "Applications"))
        res = self.run_script()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        with open(self.desktop) as fh:
            self.assertIn('Exec="%s" %%F\n' % os.path.join(real, "SolidCraft.AppImage"), fh.read())
        with open(self.cli) as fh:
            self.assertIn('exec "%s"' % os.path.join(real, "SolidCraft.AppImage"), fh.read())
        self.assertEqual(self.run_script("--check").returncode, 0)

    def test_launcher_names_with_glob_characters_or_spaces_never_delete_other_files(self):
        self.run_script()
        apps = os.path.dirname(self.desktop)
        pwa = "[Desktop Entry]\nName=SolidCraft\nExec=/opt/chrome --app-id=zzz\n"
        bystanders = []
        for name in ("chrome-a.desktop", "chrome-b.desktop"):
            path = os.path.join(apps, name)
            with open(path, "w") as fh:
                fh.write("[Desktop Entry]\nName=Other\n")
            bystanders.append(path)
        odd = os.path.join(apps, "chrome-[ab].desktop")
        spaced = os.path.join(apps, "chrome-x y.desktop")
        for path in (odd, spaced):
            with open(path, "w") as fh:
                fh.write(pwa)
        res = self.run_script("--check")
        self.assertEqual(res.returncode, 3)
        self.assertIn("STRAY: %s " % odd, res.stdout)
        self.assertIn("STRAY: %s " % spaced, res.stdout)
        self.assertEqual(self.run_script().returncode, 0)
        self.assertFalse(os.path.exists(odd))
        self.assertFalse(os.path.exists(spaced))
        for path in bystanders:
            self.assertTrue(os.path.exists(path), path)

    def test_a_failed_copy_keeps_the_existing_file(self):
        self.run_script()
        with open(self.desktop, "w") as fh:
            fh.write("[Desktop Entry]\nName=old\n")
        write_exe(os.path.join(self.stubs, "cp"), "#!/bin/sh\nprintf 'partial' > \"$2\"\nexit 1\n")
        res = self.run_script()
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        with open(self.desktop) as fh:
            self.assertEqual(fh.read(), "[Desktop Entry]\nName=old\n")
        self.assertEqual([n for n in os.listdir(os.path.dirname(self.desktop)) if ".tmp" in n], [])

    def test_the_real_pin_names_a_release_asset_and_a_sha256(self):
        with open(os.path.join(MODULE, "pin.conf")) as fh:
            pin = dict(line.strip().split("=", 1) for line in fh if "=" in line and not line.startswith("#"))
        self.assertRegex(pin["VERSION"], r"^\d+\.\d+\.\d+$")
        for key in ("SHA256_x86_64", "SHA256_aarch64"):
            self.assertRegex(pin[key], r"^[0-9a-f]{64}$")

    def test_usage_error(self):
        self.assertEqual(self.run_script("--frobnicate").returncode, 2)


if __name__ == "__main__":
    unittest.main()
