"""Installer failure tests with isolated apps and stubbed macOS tools."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


INSTALLER = Path(__file__).resolve().parents[1] / "install.sh"


@unittest.skipUnless(os.name == "posix" and shutil.which("sh"), "requires POSIX")
class InstallerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="kerf installer ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.apps = self.root / "Applications with spaces"
        self.apps.mkdir()
        self.app = self.apps / "Kerf.app"
        self.fixture = self.root / "release"
        self.fixture.mkdir()
        self.new_app = self.fixture / "Kerf.app"
        (self.new_app / "Contents" / "MacOS").mkdir(parents=True)
        (self.new_app / "Contents" / "Info.plist").write_text("io.github.arielr550.doczap")
        executable = self.new_app / "Contents" / "MacOS" / "Kerf"
        executable.write_text("new executable")
        executable.chmod(0o755)
        (self.new_app / "version").write_text("new")
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.env = os.environ.copy()
        self.env.update(
            PATH=f"{self.bin}{os.pathsep}{self.env['PATH']}",
            HOME=str(self.root),
            KERF_APPS_DIR=str(self.apps),
            KERF_ZIP_URL="https://example.invalid/test.zip",
            FIXTURE=str(self.fixture),
            REAL_MV=shutil.which("mv") or "mv",
        )
        self.tool("uname", 'case "$1" in -s) echo Darwin;; -m) echo arm64;; esac')
        self.tool("curl", ': > "$3"')
        self.tool("ditto", 'cp -R "$FIXTURE/Kerf.app" "$4/Kerf.app"')
        self.tool(
            "codesign",
            'test "$1" = --verify; test "$2" = --deep; test "$3" = --strict; '
            'test "${BAD_SIGNATURE:-0}" != 1',
        )
        self.tool(
            "plutil",
            'case "$2" in CFBundleExecutable) echo "${BUNDLE_EXECUTABLE:-Kerf}";; '
            'CFBundleIdentifier) cat "$6";; esac',
        )
        self.tool(
            "mv",
            '''
case "$1" in
    */Kerf.app)
        if [ "$1" != "${KERF_APPS_DIR:-${DOCZAP_APPS_DIR:-}}/Kerf.app" ]; then
            if [ "${SIGNAL_ON_INSTALL:-0}" = 1 ]; then
                kill -TERM "$PPID"
                exit 1
            fi
            if [ "${FAIL_INSTALL:-0}" = 1 ]; then exit 1; fi
        fi
        ;;
    */previous.app)
        if [ "${FAIL_RESTORE:-0}" = 1 ]; then exit 1; fi
        ;;
esac
exec "$REAL_MV" "$@"
''',
        )

    def tool(self, name: str, body: str) -> None:
        path = self.bin / name
        path.write_text(f"#!/bin/sh\nset -eu\n{body}\n")
        path.chmod(0o755)

    def existing_app(self) -> None:
        (self.app / "Contents").mkdir(parents=True)
        (self.app / "Contents/Info.plist").write_text("io.github.arielr550.doczap")
        (self.app / "version").write_text("old")

    def run_installer(self, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["sh", str(INSTALLER)],
            env={**self.env, **env},
            capture_output=True,
            text=True,
            timeout=15,
        )

    def assert_clean(self) -> None:
        self.assertEqual(list(self.apps.iterdir()), [self.app])

    def assert_preserved(self, result: subprocess.CompletedProcess[str]) -> None:
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.app / "version").read_text(), "old")
        self.assert_clean()

    def test_successful_update(self) -> None:
        self.existing_app()
        result = self.run_installer()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.app / "version").read_text(), "new")
        self.assert_clean()

    def test_unrelated_kerf_app_is_preserved(self) -> None:
        self.existing_app()
        (self.app / "Contents/Info.plist").write_text("org.example.kerf")
        self.assert_preserved(self.run_installer())

    def test_first_install(self) -> None:
        result = self.run_installer()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.app / "version").read_text(), "new")
        self.assert_clean()

    def test_migrates_genuine_doczap_installation(self) -> None:
        legacy = self.apps / "DocZap.app"
        (legacy / "Contents").mkdir(parents=True)
        (legacy / "Contents/Info.plist").write_text("io.github.arielr550.doczap")
        (legacy / "version").write_text("old")
        result = self.run_installer()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(legacy.exists())
        self.assertEqual((self.app / "version").read_text(), "new")
        self.assert_clean()

    def test_unrelated_doczap_without_plist_is_preserved(self) -> None:
        legacy = self.apps / "DocZap.app"
        legacy.mkdir()
        (legacy / "marker").write_text("unrelated")
        result = self.run_installer()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertEqual((legacy / "marker").read_text(), "unrelated")
        self.assertEqual((self.app / "version").read_text(), "new")
        self.assertCountEqual(self.apps.iterdir(), [self.app, legacy])

    def test_legacy_doczap_env_overrides_are_honored(self) -> None:
        seen_url = self.root / "seen-url.txt"
        self.tool("curl", f'printf "%s" "$4" > "{seen_url}"; : > "$3"')
        env = {k: v for k, v in self.env.items() if k not in ("KERF_APPS_DIR", "KERF_ZIP_URL")}
        env["DOCZAP_APPS_DIR"] = str(self.apps)
        env["DOCZAP_ZIP_URL"] = "https://example.invalid/legacy.zip"
        result = subprocess.run(
            ["sh", str(INSTALLER)],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(seen_url.read_text(), "https://example.invalid/legacy.zip")
        self.assertEqual((self.app / "version").read_text(), "new")
        self.assert_clean()

    def test_validation_and_download_failures_preserve_installed_app(self) -> None:
        cases = [
            ("failed download", lambda: self.tool("curl", "exit 1"), {}),
            ("failed extraction", lambda: self.tool("ditto", "exit 1"), {}),
            ("missing bundle", lambda: self.tool("ditto", ":"), {}),
            ("missing executable", lambda: (self.new_app / "Contents" / "MacOS" / "Kerf").unlink(), {}),
            ("non-executable binary", lambda: (self.new_app / "Contents" / "MacOS" / "Kerf").chmod(0o644), {}),
            ("invalid plist", lambda: self.tool("plutil", "exit 1"), {}),
            ("unexpected executable", lambda: None, {"BUNDLE_EXECUTABLE": "OtherApp"}),
            ("invalid signature", lambda: None, {"BAD_SIGNATURE": "1"}),
            ("failed staging", lambda: self.tool("mktemp", 'echo "Permission denied" >&2; exit 1'), {}),
        ]
        for label, break_it, extra_env in cases:
            with self.subTest(case=label):
                self.setUp()
                self.existing_app()
                break_it()
                self.assert_preserved(self.run_installer(**extra_env))

    def test_failed_final_move_restores_installed_app(self) -> None:
        self.existing_app()
        self.assert_preserved(self.run_installer(FAIL_INSTALL="1"))

    def test_signal_during_final_move_restores_installed_app(self) -> None:
        self.existing_app()
        self.assert_preserved(self.run_installer(SIGNAL_ON_INSTALL="1"))

    def test_failed_restore_keeps_backup(self) -> None:
        self.existing_app()
        result = self.run_installer(FAIL_INSTALL="1", FAIL_RESTORE="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.app.exists())
        backups = list(self.apps.glob(".kerf-install.*/previous.app"))
        self.assertEqual(len(backups), 1)
        self.assertEqual((backups[0] / "version").read_text(), "old")
        self.assertIn(str(backups[0]), result.stderr)
        self.assertFalse((self.apps / ".doczap-install.lock").exists())

    def test_destination_guards_and_lock_are_preserved(self) -> None:
        with self.subTest("symlink destination"):
            other = self.root / "Other.app"
            other.mkdir()
            (other / "version").write_text("other")
            self.app.symlink_to(other, target_is_directory=True)
            result = self.run_installer()
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue(self.app.is_symlink())
            self.assertEqual((other / "version").read_text(), "other")
            self.assert_clean()

        with self.subTest("regular file destination"):
            self.app.unlink()
            self.app.write_text("user file")
            result = self.run_installer()
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(self.app.read_text(), "user file")
            self.assert_clean()

        with self.subTest("existing installer lock"):
            self.app.unlink()
            self.existing_app()
            lock = self.apps / ".doczap-install.lock"
            lock.mkdir()
            result = self.run_installer()
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual((self.app / "version").read_text(), "old")
            self.assertTrue(lock.exists())
