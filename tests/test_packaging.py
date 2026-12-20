"""Tests for desktop packaging notices and Windows Authenticode checks."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import build_app
import check_app

PSF_SUBJECT = (
    "CN=Python Software Foundation, O=Python Software Foundation, "
    "L=Beaverton, S=Oregon, C=US"
)
MICROSOFT_SUBJECT = (
    "CN=Microsoft Windows, O=Microsoft Corporation, "
    "L=Redmond, S=Washington, C=US"
)


def valid_windows_records() -> list[dict[str, str]]:
    return [
        {"path": "Kerf.exe", "status": "NotSigned", "signature_type": "None", "subject": ""},
        {
            "path": "_internal/cryptography/hazmat/bindings/_rust.pyd",
            "status": "NotSigned",
            "signature_type": "None",
            "subject": "",
        },
        {
            "path": "_internal/_cffi_backend.cp314-win_amd64.pyd",
            "status": "NotSigned",
            "signature_type": "None",
            "subject": "",
        },
        {
            "path": "_internal/PIL/_imaging.cp314-win_amd64.pyd",
            "status": "NotSigned",
            "signature_type": "None",
            "subject": "",
        },
        {
            "path": "_internal/VCRUNTIME140.dll",
            "status": "Valid",
            "signature_type": "Catalog",
            "subject": MICROSOFT_SUBJECT,
        },
        {
            "path": "_internal/python3.dll",
            "status": "Valid",
            "signature_type": "Authenticode",
            "subject": PSF_SUBJECT,
        },
        {
            "path": "_internal/python314.dll",
            "status": "Valid",
            "signature_type": "Authenticode",
            "subject": PSF_SUBJECT,
        },
        {
            "path": "_internal/_ctypes.pyd",
            "status": "Valid",
            "signature_type": "Authenticode",
            "subject": PSF_SUBJECT,
        },
        {
            "path": "_internal/_lzma.pyd",
            "status": "Valid",
            "signature_type": "Authenticode",
            "subject": PSF_SUBJECT,
        },
        {
            "path": "_internal/_elementtree.pyd",
            "status": "Valid",
            "signature_type": "Authenticode",
            "subject": PSF_SUBJECT,
        },
        {
            "path": "_internal/_tkinter.pyd",
            "status": "Valid",
            "signature_type": "Authenticode",
            "subject": PSF_SUBJECT,
        },
    ]


class NoticeNamesTests(unittest.TestCase):
    def test_macos_notices_use_python_build_standalone_set(self) -> None:
        names = build_app.notice_names("darwin")
        self.assertIn("Kerf.txt", names)
        self.assertIn("Tk.txt", names)
        self.assertIn("Pillow.txt", names)
        self.assertIn("Python/LICENSE.cpython.txt", names)
        self.assertNotIn("Python/LICENSE.txt", names)

    def test_windows_notices_use_psf_license_and_supplementary_c_libs(self) -> None:
        names = build_app.notice_names("win32")
        self.assertIn("Kerf.txt", names)
        self.assertIn("Tk.txt", names)
        self.assertIn("Pillow.txt", names)
        self.assertIn("Python/LICENSE.txt", names)
        for extra in build_app.WINDOWS_EXTRA_PYTHON_NOTICES:
            self.assertIn(f"Python/{extra}", names)
        # POSIX-only libraries from python-build-standalone do not belong on Windows.
        self.assertNotIn("Python/LICENSE.libedit.txt", names)
        self.assertNotIn("Python/LICENSE.ncurses.txt", names)
        self.assertNotIn("Python/LICENSE.libuuid.txt", names)


class WindowsSignatureValidationTests(unittest.TestCase):
    def test_valid_psf_and_microsoft_bundle_passes(self) -> None:
        counts = check_app.validate_windows_signatures(valid_windows_records())
        self.assertEqual(counts, (6, 1, 4))

    def test_pillow_allowlist_matches_future_python_minor(self) -> None:
        records = valid_windows_records()
        records[3]["path"] = "_internal/PIL/_imaging.cp315-win_amd64.pyd"
        counts = check_app.validate_windows_signatures(records)
        self.assertEqual(counts, (6, 1, 4))

    def test_signed_kerf_executable_is_also_accepted(self) -> None:
        records = valid_windows_records()
        records[0] = {
            "path": "Kerf.exe",
            "status": "Valid",
            "signature_type": "Authenticode",
            "subject": "CN=SignPath Foundation, O=SignPath Foundation",
        }
        counts = check_app.validate_windows_signatures(records)
        self.assertEqual(counts, (6, 1, 3))

    def test_unsigned_python_module_is_rejected(self) -> None:
        records = valid_windows_records()
        for record in records:
            if record["path"] == "_internal/_ctypes.pyd":
                record["status"] = "NotSigned"
                record["signature_type"] = "None"
                record["subject"] = ""
        with self.assertRaisesRegex(RuntimeError, r"_internal/_ctypes\.pyd"):
            check_app.validate_windows_signatures(records)

    def test_catalog_only_psf_binary_is_rejected(self) -> None:
        records = valid_windows_records()
        for record in records:
            if record["path"] == "_internal/_lzma.pyd":
                record["signature_type"] = "Catalog"
        with self.assertRaisesRegex(RuntimeError, r"embedded Authenticode"):
            check_app.validate_windows_signatures(records)

    def test_missing_required_psf_binary_is_rejected(self) -> None:
        records = [r for r in valid_windows_records() if r["path"] != "_internal/_elementtree.pyd"]
        with self.assertRaisesRegex(RuntimeError, r"_internal/_elementtree\.pyd"):
            check_app.validate_windows_signatures(records)

    def test_unexpected_unsigned_binary_is_rejected(self) -> None:
        records = valid_windows_records()
        records.append(
            {
                "path": "_internal/extra_unsigned.dll",
                "status": "NotSigned",
                "signature_type": "None",
                "subject": "",
            }
        )
        with self.assertRaisesRegex(RuntimeError, r"extra_unsigned\.dll"):
            check_app.validate_windows_signatures(records)

    def test_corrupt_signature_on_allowlisted_binary_is_rejected(self) -> None:
        records = valid_windows_records()
        records[0]["status"] = "HashMismatch"
        with self.assertRaisesRegex(RuntimeError, r"HashMismatch"):
            check_app.validate_windows_signatures(records)


class WindowsBuildPythonCheckTests(unittest.TestCase):
    def _make_fake_python(self, root: Path, *, include_license: bool = True) -> None:
        (root / "DLLs").mkdir(parents=True)
        dll_name = f"python{sys.version_info.major}{sys.version_info.minor}.dll"
        for rel in ("python.exe", dll_name, "DLLs/_ctypes.pyd"):
            (root / rel).write_bytes(b"")
        if include_license:
            (root / "LICENSE.txt").write_text(
                "\n".join(build_app.WINDOWS_LICENSE_MARKERS) + "\n",
                encoding="utf-8",
            )

    def test_accepts_psf_signed_python(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self._make_fake_python(root)
            fake_sigs = lambda paths: [
                {
                    "path": str(path),
                    "status": "Valid",
                    "signature_type": "Authenticode",
                    "subject": PSF_SUBJECT,
                }
                for path in paths
            ]
            with (
                mock.patch.object(build_app.sys, "base_prefix", str(root)),
                mock.patch.object(build_app, "authenticode_signatures", side_effect=fake_sigs),
            ):
                build_app.check_windows_python("3.14.10")

    def test_rejects_unsigned_python(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self._make_fake_python(root)
            fake_sigs = lambda paths: [
                {
                    "path": str(path),
                    "status": "NotSigned",
                    "signature_type": "None",
                    "subject": "",
                }
                for path in paths
            ]
            with (
                mock.patch.object(build_app.sys, "base_prefix", str(root)),
                mock.patch.object(build_app, "authenticode_signatures", side_effect=fake_sigs),
            ):
                with self.assertRaises(SystemExit) as ctx:
                    build_app.check_windows_python("3.14.10")
            self.assertIn("--no-managed-python", str(ctx.exception))

    def test_rejects_python_without_license(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self._make_fake_python(root, include_license=False)
            with mock.patch.object(build_app.sys, "base_prefix", str(root)):
                with self.assertRaises(SystemExit) as ctx:
                    build_app.check_windows_python("3.14.10")
            self.assertIn("LICENSE.txt", str(ctx.exception))

    def test_libreoffice_source_notice_clears_psmodulepath(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            libreoffice = root / "LibreOffice"
            (libreoffice / "program").mkdir(parents=True)
            (libreoffice / "program" / "soffice.exe").write_bytes(b"")
            (libreoffice / "LICENSE.html").write_text("license", encoding="utf-8")
            (libreoffice / "NOTICE").write_text("notice", encoding="utf-8")
            notices = root / "Licenses"
            notices.mkdir()

            with (
                mock.patch.dict(build_app.os.environ, {"PSModulePath": r"C:\pwsh\Modules"}, clear=False),
                mock.patch.object(build_app.subprocess, "check_output", return_value="26.2.7.3\n") as run,
            ):
                build_app.write_libreoffice_source_notice(libreoffice, notices)

            env = run.call_args.kwargs["env"]
            self.assertFalse(any(key.lower() == "psmodulepath" for key in env))
            self.assertIn("LibreOffice 26.2.7.3", (notices / "LibreOffice-source.txt").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
