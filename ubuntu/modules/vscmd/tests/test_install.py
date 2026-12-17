"""modules/vscmd/install.sh against a throwaway HOME and a fake VS Code CLI.

The module tree is copied into a scratch "repository" (bin/ + ubuntu/modules/vscmd/), so a test can delete the
VSIX or the shims without touching the real checkout. Nothing here uses the real $HOME, the network or the
real VS Code. `TestVsixIsCurrent` runs against the real tree: it fails when the committed VSIX no longer
matches the extension sources.
"""

import hashlib
import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
import zipfile

MODULE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(MODULE)))

FAKE_CODE = """#!/bin/sh
# fake VS Code CLI. FAKE_STATE holds the installed version of hyperide.window-control ('' = none)
echo "code $*" >> "$HOME/calls.log"
case "$1" in
  --version) [ "${FAKE_BROKEN:-}" = 1 ] && exit 1; echo 1.99.0; exit 0 ;;
  --list-extensions)
    [ "${FAKE_LIST_FAILS:-}" = 1 ] && exit 1
    echo "ms-python.python@2024.1.0"
    [ -s "$FAKE_STATE" ] && echo "hyperide.window-control@$(cat "$FAKE_STATE")"
    exit 0 ;;
  --install-extension)
    v=$(basename "$2" .vsix | sed 's/^hyperide.window-control-//')
    printf '%s' "$v" > "$FAKE_STATE"
    echo "Extension was successfully installed."
    exit 0 ;;
esac
exit 64
"""

# what install.sh runs besides builtins (bash itself is called by absolute path)
TOOLS = ("python3", "timeout", "readlink", "tr", "sed", "ln", "chmod", "sort", "mkdir", "head", "dirname", "awk", "sha256sum", "cut", "mv", "cat", "env", "basename")  # the last two serve the fake code CLI

NETWORK_TRAP = """#!/bin/sh
echo "$(basename "$0") $*" >> "$HOME/network.log"
exit 1
"""


def version_of(root):
    with open(os.path.join(root, "ubuntu/modules/vscmd/extension/package.json")) as fh:
        return json.load(fh)["version"]


class VscmdInstall(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home = os.path.join(self.tmp, "home")
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(self.home)
        os.makedirs(os.path.join(self.repo, "bin"))
        shutil.copy2(os.path.join(REPO, "bin", "vscmd"), os.path.join(self.repo, "bin", "vscmd"))
        self.module = os.path.join(self.repo, "ubuntu/modules/vscmd")
        shutil.copytree(
            MODULE, self.module, ignore=shutil.ignore_patterns("tests", "node_modules", "__pycache__", "test")
        )
        self.version = version_of(self.repo)
        self.vsix = os.path.join(self.module, "dist", "hyperide.window-control-%s.vsix" % self.version)
        self.assertTrue(os.path.isfile(self.vsix), "the module ships its VSIX")
        self.state = os.path.join(self.tmp, "installed-version")
        self.code = self.make_cli("fake-code", FAKE_CODE)
        # a hermetic PATH: traps for every network-capable tool, a stub node, and symlinks to exactly the tools
        # install.sh needs. Never /usr/bin as a whole: a real `code` or `node` there must not leak into a test.
        self.bin = os.path.join(self.tmp, "pathbin")
        os.makedirs(self.bin)
        for tool in ("npm", "npx", "curl", "wget", "git", "pip", "pip3"):
            self.make_cli(os.path.join(self.bin, tool), NETWORK_TRAP)
        self.make_cli(os.path.join(self.bin, "node"), "#!/bin/sh\nexit 0\n")
        for tool in TOOLS:
            found = shutil.which(tool)
            self.assertIsNotNone(found, tool + " is needed by the test")
            os.symlink(found, os.path.join(self.bin, tool))
        self.path = self.bin
        self.assertIsNone(shutil.which("code", path=self.path), "the sandbox PATH must not hold a real code")

    def make_cli(self, name, body):
        path = name if os.path.isabs(name) else os.path.join(self.tmp, name)
        with open(path, "w") as fh:
            fh.write(body)
        os.chmod(path, 0o755)
        return path

    def run_script(self, *args, config=None, **extra):
        env = {
            "HOME": self.home,
            "PATH": self.path,
            "FAKE_STATE": self.state,
            "VSCMD_SNAP_ROOT": os.path.join(self.tmp, "no-snap"),
            "UBUNTU_TWEAK_MODULE_CONFIG": json.dumps({k: v for k, v in {"code_bin": self.code, **(config or {})}.items() if v is not None}),
            **extra,
        }
        return subprocess.run(
            [shutil.which("bash"), os.path.join(self.module, "install.sh"), *args], env=env, capture_output=True, text=True, check=False
        )

    def calls(self):
        path = os.path.join(self.home, "calls.log")
        if not os.path.exists(path):
            return []
        with open(path) as fh:
            return fh.read().splitlines()

    def installs(self):
        return [c for c in self.calls() if c.startswith("code --install-extension")]

    def read(self, path):
        with open(path) as fh:
            return fh.read()

    def set_installed(self, version):
        with open(self.state, "w") as fh:
            fh.write(version)

    def stamp(self):
        return os.path.join(self.home, ".local", "state", "vscmd", "installed-vsix.sha256")

    def link(self):
        return os.path.join(self.home, ".local", "bin", "vscmd")

    # -- check / plan ---------------------------------------------------------------------------

    def test_check_is_drift_while_nothing_is_installed(self):
        res = self.run_script("--check")
        self.assertEqual(res.returncode, 3, res.stdout + res.stderr)
        self.assertIn("hyperide.window-control is not installed", res.stdout)
        self.assertIn("vscmd is missing", res.stdout)
        self.assertEqual(self.installs(), [])

    def test_plan_names_the_install_and_changes_nothing(self):
        res = self.run_script("--plan")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("--install-extension " + self.vsix + " --force", res.stdout)
        self.assertFalse(os.path.lexists(self.link()))
        self.assertEqual(self.installs(), [])

    # -- install ---------------------------------------------------------------------------------

    def test_install_links_the_shim_and_installs_the_extension_then_check_is_green(self):
        res = self.run_script()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(os.path.realpath(self.link()), os.path.realpath(os.path.join(self.repo, "bin/vscmd")))
        self.assertEqual(self.installs(), ["code --install-extension %s --force" % self.vsix])
        self.assertEqual(self.read(self.state), self.version)
        self.assertIn("ONE manual reload", res.stdout)
        self.assertEqual(self.run_script("--check").returncode, 0)

    def test_install_is_idempotent(self):
        self.assertEqual(self.run_script().returncode, 0)
        before = self.calls()
        second = self.run_script()
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual(len(self.installs()), 1, "no second --install-extension")
        self.assertIn("already installed", second.stdout)
        self.assertTrue(all(c.startswith(("code --version", "code --list-extensions")) for c in self.calls()[len(before):]))

    def test_an_older_extension_is_upgraded(self):
        self.set_installed("0.0.1")
        check = self.run_script("--check")
        self.assertEqual(check.returncode, 3)
        self.assertIn("installed as 0.0.1", check.stdout)
        self.assertEqual(self.run_script().returncode, 0)
        self.assertEqual(self.read(self.state), self.version)

    def test_install_never_touches_the_network_or_a_package_manager(self):
        self.run_script()
        self.run_script("--check")
        self.assertFalse(os.path.exists(os.path.join(self.home, "network.log")), "npm/npx/curl/wget/git/pip/node were called")

    def test_a_shim_that_lost_its_exec_bit_is_drift_and_install_repairs_it(self):
        shim = os.path.join(self.repo, "bin/vscmd")
        os.chmod(shim, 0o644)
        self.assertEqual(self.run_script("--check").returncode, 3)
        self.assertEqual(self.run_script().returncode, 0)
        self.assertTrue(os.stat(shim).st_mode & stat.S_IXUSR)

    # -- resolution of the VS Code CLI ------------------------------------------------------------

    def test_the_newest_snap_revision_wins_and_a_broken_wrapper_is_skipped(self):
        snap = os.path.join(self.tmp, "snap-code")
        for rev in ("283", "284"):
            cli = os.path.join(snap, rev, "usr/share/code/bin/code")
            os.makedirs(os.path.dirname(cli))
            self.make_cli(cli, FAKE_CODE.replace('echo "code $*"', 'echo "code-%s $*"' % rev))
        self.make_cli(os.path.join(self.bin, "code"), "#!/bin/sh\nexit 1\n")  # the broken /snap/bin/code wrapper
        res = self.run_script(config={"code_bin": None}, VSCMD_SNAP_ROOT=snap)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertTrue(any(c.startswith("code-284 --install-extension") for c in self.calls()), self.calls())
        self.assertFalse(any(c.startswith("code-283") for c in self.calls()), "an older revision was used")

    def test_a_code_on_path_is_used_when_no_snap_exists(self):
        self.make_cli(os.path.join(self.bin, "code"), FAKE_CODE.replace('echo "code $*"', 'echo "code-path $*"'))
        res = self.run_script(config={"code_bin": None})
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertTrue(any(c.startswith("code-path --install-extension") for c in self.calls()), self.calls())

    def test_no_vscode_and_no_node_is_still_inert(self):
        os.remove(os.path.join(self.bin, "node"))
        for args in ((), ("--check",), ("--plan",)):
            res = self.run_script(*args, config={"code_bin": None})
            self.assertEqual(res.returncode, 0, (args, res.stdout, res.stderr))
        self.assertEqual(self.installs(), [])

    def test_the_legacy_macos_driver_lives_in_the_module_not_on_path(self):
        driver = os.path.join(self.module, "libexec", "vscmd-mac-fallback")
        self.assertTrue(os.path.isfile(driver))
        self.assertFalse(os.path.exists(os.path.join(self.repo, "bin", "vscmd-mac-fallback")))
        os.chmod(driver, 0o644)
        self.assertEqual(self.run_script("--check").returncode, 3)
        self.assertEqual(self.run_script().returncode, 0)
        self.assertTrue(os.stat(driver).st_mode & stat.S_IXUSR)

    def test_no_vscode_at_all_is_inert_not_an_error(self):
        for args in ((), ("--check",), ("--plan",)):
            res = self.run_script(*args, config={"code_bin": None})
            self.assertEqual(res.returncode, 0, (args, res.stdout, res.stderr))
        self.assertIn("no VS Code CLI", self.run_script("--check", config={"code_bin": None}).stdout)
        self.assertEqual(self.installs(), [])
        # the shim link is still made: it is harmless and wanted the day VS Code arrives
        self.assertTrue(os.path.islink(self.link()))

    def test_a_cli_that_exists_but_does_not_run_is_a_manual_step(self):
        res = self.run_script(FAKE_BROKEN="1")
        self.assertEqual(res.returncode, 10, res.stdout + res.stderr)
        self.assertIn("needs manual", res.stderr)
        self.assertEqual(self.run_script("--check", FAKE_BROKEN="1").returncode, 3)
        self.assertEqual(self.installs(), [])

    def test_a_cli_that_cannot_list_extensions_breaks_the_check_not_the_drift_verdict(self):
        res = self.run_script("--check", FAKE_LIST_FAILS="1")
        self.assertEqual(res.returncode, 1)
        self.assertIn("cannot decide", res.stderr)

    def test_a_configured_code_bin_is_the_only_candidate_and_never_silently_replaced(self):
        # a typo or a lost exec bit must not make the module install through some OTHER VS Code
        self.make_cli(os.path.join(self.bin, "code"), FAKE_CODE.replace('echo "code $*"', 'echo "code-path $*"'))
        missing = os.path.join(self.tmp, "no-such-code")
        res = self.run_script(config={"code_bin": missing})
        self.assertEqual(res.returncode, 10, res.stdout + res.stderr)
        self.assertIn(missing, res.stderr)
        check = self.run_script("--check", config={"code_bin": missing})
        self.assertEqual(check.returncode, 3)
        self.assertIn(missing, check.stdout)
        not_executable = self.make_cli("plain-file", "#!/bin/sh\n")
        os.chmod(not_executable, 0o644)
        self.assertEqual(self.run_script(config={"code_bin": not_executable}).returncode, 10)
        self.assertEqual(self.installs(), [])
        self.assertFalse(any(c.startswith("code-path") for c in self.calls()), "the PATH code was used instead")

    def test_a_rebuilt_vsix_with_the_same_version_is_reinstalled(self):
        self.assertEqual(self.run_script().returncode, 0)
        self.assertEqual(self.read(self.stamp()).strip(), hashlib.sha256(open(self.vsix, "rb").read()).hexdigest())
        with open(self.vsix, "ab") as fh:  # same version, different bytes: a fix rebuilt without a version bump
            fh.write(b"\0rebuilt")
        check = self.run_script("--check")
        self.assertEqual(check.returncode, 3)
        self.assertIn("not the committed VSIX", check.stdout)
        self.assertEqual(self.run_script().returncode, 0)
        self.assertEqual(len(self.installs()), 2)
        self.assertEqual(self.run_script("--check").returncode, 0)
        self.assertEqual(self.run_script().returncode, 0)
        self.assertEqual(len(self.installs()), 2, "an unchanged VSIX is not installed again")

    def test_an_extension_installed_by_hand_without_a_stamp_is_reinstalled_once(self):
        self.set_installed(self.version)
        self.assertEqual(self.run_script("--check").returncode, 3)
        self.assertEqual(self.run_script().returncode, 0)
        self.assertEqual(len(self.installs()), 1)
        self.assertEqual(self.run_script("--check").returncode, 0)

    def test_a_missing_node_is_drift_because_the_shim_cannot_run_without_it(self):
        os.remove(os.path.join(self.bin, "node"))
        check = self.run_script("--check")
        self.assertEqual(check.returncode, 3)
        self.assertIn("node", check.stdout)
        install = self.run_script()
        self.assertEqual(install.returncode, 10)
        self.assertIn("node", install.stderr)
        self.assertEqual(len(self.installs()), 1, "the other facts are still made true")

    def test_a_python3_that_lives_only_in_the_users_local_bin_is_found(self):
        real = os.path.realpath(os.path.join(self.bin, "python3"))
        os.remove(os.path.join(self.bin, "python3"))
        os.makedirs(os.path.join(self.home, ".local", "bin"))
        os.symlink(real, os.path.join(self.home, ".local", "bin", "python3"))
        res = self.run_script("--check")
        self.assertIn(res.returncode, (0, 3), res.stdout + res.stderr)
        self.assertNotIn("python3 is not installed", res.stderr)

    def test_help_prints_the_whole_header(self):
        res = self.run_script("--help")
        self.assertEqual(res.returncode, 0)
        for word in ("--plan", "code_bin", "VSCMD_SNAP_ROOT", "Exit codes"):
            self.assertIn(word, res.stdout)

    # -- repository state ------------------------------------------------------------------------

    def test_a_missing_vsix_is_a_manual_step_and_drift(self):
        os.remove(self.vsix)
        res = self.run_script()
        self.assertEqual(res.returncode, 10, res.stdout + res.stderr)
        self.assertIn("build-vsix.sh", res.stderr)
        self.assertEqual(self.run_script("--check").returncode, 3)
        self.assertEqual(self.installs(), [])

    def test_a_foreign_file_at_the_link_path_is_never_replaced(self):
        os.makedirs(os.path.dirname(self.link()))
        with open(self.link(), "w") as fh:
            fh.write("mine")
        res = self.run_script()
        self.assertEqual(res.returncode, 10)
        self.assertIn("needs manual", res.stderr)
        self.assertEqual(self.read(self.link()), "mine")

    def test_a_link_into_a_removed_checkout_is_repaired_but_a_foreign_dangling_link_is_not(self):
        os.makedirs(os.path.dirname(self.link()))
        os.symlink("/nonexistent/removed-worktree/bin/vscmd", self.link())
        self.assertEqual(self.run_script("--check").returncode, 3)
        res = self.run_script()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(os.path.realpath(self.link()), os.path.realpath(os.path.join(self.repo, "bin", "vscmd")))
        os.remove(self.link())
        os.symlink("/nonexistent/some-other-tool", self.link())
        res = self.run_script()
        self.assertEqual(res.returncode, 10)
        self.assertEqual(os.readlink(self.link()), "/nonexistent/some-other-tool")

    def test_options_are_validated(self):
        self.assertEqual(self.run_script(config={"bogus": 1}).returncode, 1)
        self.assertEqual(self.run_script(config={"code_bin": "relative/code"}).returncode, 1)


class TestVsixIsCurrent(unittest.TestCase):
    """The committed VSIX is what installs run: it must carry exactly the sources next to it."""

    def test_the_vsix_matches_the_extension_sources(self):
        version = version_of(REPO)
        vsix = os.path.join(MODULE, "dist", "hyperide.window-control-%s.vsix" % version)
        self.assertTrue(os.path.isfile(vsix), "dist/hyperide.window-control-%s.vsix is not committed" % version)
        ext = os.path.join(MODULE, "extension")
        with zipfile.ZipFile(vsix) as zf:
            names = set(zf.namelist())
            # vsce lower-cases README.md inside the package
            shipped = {"package.json": "package.json", "README.md": "readme.md"}
            shipped.update({"src/" + n: "src/" + n for n in ("core.js", "window-control.js", "server.js", "extension.js")})
            for rel, packed in shipped.items():
                self.assertIn("extension/" + packed, names, rel)
                with open(os.path.join(ext, rel), "rb") as fh:
                    self.assertEqual(zf.read("extension/" + packed), fh.read(), rel + " differs: rebuild with build-vsix.sh")
            self.assertFalse([n for n in names if n.startswith("extension/test/")], "tests must not ship")
            expected = {"[Content_Types].xml", "extension.vsixmanifest"} | {"extension/" + packed for packed in shipped.values()}
            self.assertEqual(names - expected, set(), "the VSIX carries files that nothing declares")
        stale = [f for f in os.listdir(os.path.join(MODULE, "dist")) if f.endswith(".vsix") and f != os.path.basename(vsix)]
        self.assertEqual(stale, [], "old VSIX files left in dist/")


if __name__ == "__main__":
    unittest.main()
