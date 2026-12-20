"""Build the Kerf desktop app with PyInstaller.

macOS writes dist/Kerf.app and a zip for releases. Only DOCX conversion
needs LibreOffice installed:

    uv run --managed-python --group build python scripts/build_app.py

Windows writes a portable dist/Kerf folder with LibreOffice inside, plus a
zip of it. Use an official Python Software Foundation Windows Python (from
python.org, so the bundled Python binaries are Authenticode-signed) and pass
the official LibreOffice installer to take LibreOffice from:

    uv run --no-managed-python --python 3.14.10 --group build python scripts/build_app.py --libreoffice-msi LibreOffice.msi

On macOS, uv-managed Python is required because it includes Tk, which
Homebrew's Python does not.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
from importlib.metadata import distribution
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DIST_DIR = PROJECT_ROOT / "dist"
BUILD_DIR = PROJECT_ROOT / "build"
ICON_PATH = PROJECT_ROOT / "assets" / "logo.png"
# The tile inside the 1024 px icon, without the margin macOS icons keep.
ICON_TILE = (100, 100, 924, 924)
APP_NAME = "Kerf"
# Preserve the macOS identity across the DocZap rename.
BUNDLE_ID = "io.github.arielr550.doczap"
ENTRY_SCRIPT = "from kerf.desktop import main\n\nraise SystemExit(main())\n"
# Per-language settings in LibreOffice's share/registry.
LANGUAGE_SETTINGS = ("Langpack-", "cjk_", "ctl_", "ctlseqcheck_")
# The dictionaries (spelling and hyphenation) of a default English install.
KEPT_EXTENSIONS = {"dict-en", "dict-es", "dict-fr"}
PYTHON_NOTICES = PROJECT_ROOT / "licenses" / "python"
PSF_SIGNER = "CN=Python Software Foundation"
WINDOWS_LICENSE_MARKERS = (
    "PYTHON SOFTWARE FOUNDATION LICENSE VERSION 2",
    "Additional Conditions for this Windows binary build",
)
# C libraries bundled into official PSF Windows Python whose licenses are not
# appended to Python's own LICENSE.txt.
WINDOWS_EXTRA_PYTHON_NOTICES = (
    "LICENSE.expat.txt",
    "LICENSE.liblzma.txt",
    "LICENSE.mpdecimal.txt",
    "LICENSE.zlib-ng.txt",
)
# The Python packages inside the app, and the license files each one ships.
# PyInstaller's bootloader and runtime hooks are part of every frozen app.
BUNDLED_PACKAGES: dict[str, tuple[str, ...]] = {
    "pypdf": ("LICENSE",),
    "Pillow": ("LICENSE",),
    "cryptography": ("LICENSE", "LICENSE.APACHE", "LICENSE.BSD"),
    "cffi": ("LICENSE",),
    "pycparser": ("LICENSE",),
    "PyInstaller": ("COPYING.txt",),
}


def project_version() -> str:
    pyproject = (PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'^version = "([^"]+)"', pyproject, re.MULTILINE)
    if match is None:
        raise RuntimeError("Could not read the version from pyproject.toml")
    return match.group(1)


def _windows_powershell_env(**extra: str) -> dict[str, str]:
    # PowerShell 7 (pwsh) exports its own PSModulePath, which breaks module
    # autoloading in Windows PowerShell 5.1 (powershell.exe).
    env = {k: v for k, v in os.environ.items() if k.lower() != "psmodulepath"}
    env.update(extra)
    return env


def authenticode_signatures(paths: list[Path]) -> list[dict[str, str]]:
    """Query Windows Authenticode signatures for one or more files."""
    if not paths:
        return []
    script = (
        "$ErrorActionPreference = 'Stop'; "
        "$paths = Get-Content -LiteralPath $env:KERF_SIG_PATHS -Raw -Encoding UTF8 | ConvertFrom-Json; "
        "$results = @(foreach ($p in $paths) { "
        "  $sig = Get-AuthenticodeSignature -LiteralPath ([string]$p); "
        "  [PSCustomObject]@{ "
        "    path = [string]$p; "
        "    status = $sig.Status.ToString(); "
        "    signature_type = $sig.SignatureType.ToString(); "
        "    subject = if ($sig.SignerCertificate) { $sig.SignerCertificate.Subject } else { '' } "
        "  } "
        "}); "
        "$json = ConvertTo-Json -InputObject $results -Compress; "
        "[IO.File]::WriteAllText($env:KERF_SIG_OUT, $json, [Text.UTF8Encoding]::new($false))"
    )
    with tempfile.TemporaryDirectory(prefix="kerf-sig-") as temporary:
        paths_file = Path(temporary) / "paths.json"
        out_file = Path(temporary) / "out.json"
        paths_file.write_text(json.dumps([str(path) for path in paths]), encoding="utf-8")
        env = _windows_powershell_env(KERF_SIG_PATHS=str(paths_file), KERF_SIG_OUT=str(out_file))
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"Could not inspect Windows Authenticode signatures: {result.stderr.strip()}"
            )
        raw = out_file.read_text(encoding="utf-8").strip() if out_file.is_file() else ""
    parsed = json.loads(raw) if raw else []
    if isinstance(parsed, dict):
        parsed = [parsed]
    if len(parsed) != len(paths):
        raise RuntimeError(
            f"Expected {len(paths)} Authenticode signature results, got {len(parsed)} "
            f"(stderr: {result.stderr.strip()!r})"
        )
    return parsed


def windows_python_license() -> Path:
    return Path(sys.base_prefix) / "LICENSE.txt"


def check_windows_python(expected: str) -> None:
    base = Path(sys.base_prefix)
    hint = (
        f"Install Python {expected} (64-bit) from python.org and run with "
        f"`uv run --no-managed-python --python {expected} --group build python "
        "scripts/build_app.py --libreoffice-msi LibreOffice.msi`."
    )
    license_path = windows_python_license()
    if not license_path.is_file():
        raise SystemExit(
            f"This Windows Python ({base}) has no LICENSE.txt, so it does not look "
            f"like an official Python Software Foundation distribution. {hint}"
        )
    license_text = license_path.read_text(encoding="utf-8", errors="replace")
    missing_markers = [m for m in WINDOWS_LICENSE_MARKERS if m not in license_text]
    if missing_markers:
        raise SystemExit(
            f"{license_path} does not look like an official Windows PSF Python license "
            f"(missing {missing_markers!r}). {hint}"
        )

    dll_name = f"python{sys.version_info.major}{sys.version_info.minor}.dll"
    required = [base / "python.exe", base / dll_name, base / "DLLs" / "_ctypes.pyd"]
    missing = [str(path) for path in required if not path.is_file()]
    if missing:
        raise SystemExit(
            f"Expected official Windows Python binaries are missing: {missing}. {hint}"
        )

    bad = [
        f"{Path(rec['path']).name} ({rec['status']}, {rec['signature_type']}, {rec['subject'] or 'unsigned'})"
        for rec in authenticode_signatures(required)
        if rec["status"] != "Valid"
        or rec["signature_type"] != "Authenticode"
        or PSF_SIGNER not in rec["subject"]
    ]
    if bad:
        raise SystemExit(
            "Windows builds require an official Python Software Foundation Python with "
            f"Authenticode-signed binaries (not uv-managed Python). Failed checks: "
            f"{', '.join(bad)}. {hint}"
        )


def check_python() -> None:
    expected = python_notices_version()
    try:
        import tkinter  # noqa: F401
    except ImportError:
        if sys.platform == "win32":
            raise SystemExit(
                "This Python has no Tk, so the app window cannot be built. Install "
                f"official Python {expected} from python.org with Tcl/Tk and run with "
                f"`uv run --no-managed-python --python {expected} --group build python "
                "scripts/build_app.py --libreoffice-msi LibreOffice.msi`."
            ) from None
        raise SystemExit(
            "This Python has no Tk, so the app window cannot be built. Run with "
            "`uv run --managed-python --group build python scripts/build_app.py`."
        ) from None
    # The bundled Python's notices are only right for the build they came from.
    if platform.python_version() != expected:
        raise SystemExit(
            f"The Python notices in licenses/python are for Python {expected}, not "
            f"{platform.python_version()}. Build with `--python {expected}`, or refresh "
            "them with scripts/update_python_notices.py."
        )
    if sys.platform == "win32":
        check_windows_python(expected)


def python_notices_version() -> str:
    source = (PYTHON_NOTICES / "SOURCE.txt").read_text(encoding="utf-8")
    return source.split()[1]


def notice_names(platform_name: str | None = None) -> list[str]:
    """The files every packaged app carries in its Licenses folder."""
    if platform_name is None:
        platform_name = sys.platform
    if platform_name == "win32":
        python = [
            "Python/LICENSE.txt",
            *(f"Python/{name}" for name in WINDOWS_EXTRA_PYTHON_NOTICES),
        ]
    else:
        python = sorted(f"Python/{path.name}" for path in PYTHON_NOTICES.glob("LICENSE.*.txt"))
    return ["Kerf.txt", *(f"{name}.txt" for name in BUNDLED_PACKAGES), "Tk.txt", *python]


def copy_license_notices(destination: Path) -> None:
    destination.mkdir()
    shutil.copyfile(PROJECT_ROOT / "LICENSE", destination / "Kerf.txt")
    shutil.copyfile(PROJECT_ROOT / "licenses" / "Tk.txt", destination / "Tk.txt")
    if sys.platform == "win32":
        # Official PSF Windows Python ships its own LICENSE.txt (covering PSF,
        # Microsoft Distributable Code, bzip2, libffi, zstd, OpenSSL, Tcl, and
        # Tk). Supplement it with the remaining C libraries bundled into it.
        python_dir = destination / "Python"
        python_dir.mkdir()
        shutil.copyfile(windows_python_license(), python_dir / "LICENSE.txt")
        for filename in WINDOWS_EXTRA_PYTHON_NOTICES:
            shutil.copyfile(PYTHON_NOTICES / filename, python_dir / filename)
    else:
        # uv-managed Python, with the libraries built into it (OpenSSL, SQLite,
        # Tcl and others), as listed by python-build-standalone.
        shutil.copytree(PYTHON_NOTICES, destination / "Python", ignore=shutil.ignore_patterns("SOURCE.txt"))
    for component, filenames in BUNDLED_PACKAGES.items():
        package = distribution(component)
        parts = []
        for filename in filenames:
            notice = next(
                path for path in package.files or () if path.parts[-2:] == ("licenses", filename)
            )
            parts.append(Path(package.locate_file(notice)).read_text(encoding="utf-8").rstrip())
        (destination / f"{component}.txt").write_text("\n\n".join(parts) + "\n", encoding="utf-8")
    missing = [name for name in notice_names() if not (destination / name).is_file()]
    if missing:
        raise RuntimeError(f"Missing license notices: {missing}")


def run_pyinstaller(icon: Path, *extra: str) -> None:
    from PyInstaller.__main__ import run

    # Launching through a module inside the package keeps kerf's data files
    # (the window logo) where kerf.desktop expects them.
    entry = BUILD_DIR / f"{APP_NAME}.py"
    entry.write_text(ENTRY_SCRIPT, encoding="utf-8")
    run(
        [
            str(entry),
            "--name", APP_NAME,
            "--windowed",
            "--icon", str(icon),
            "--collect-data", "kerf",
            "--distpath", str(DIST_DIR),
            "--workpath", str(BUILD_DIR / "pyinstaller"),
            "--specpath", str(BUILD_DIR),
            "--noconfirm",
            "--clean",
            "--log-level", "WARN",
            *extra,
        ]
    )


# macOS


def build_macos() -> Path:
    run_pyinstaller(ICON_PATH, "--osx-bundle-identifier", BUNDLE_ID)
    app = DIST_DIR / f"{APP_NAME}.app"

    plist_path = app / "Contents" / "Info.plist"
    with plist_path.open("rb") as plist_file:
        info = plistlib.load(plist_file)
    version = project_version()
    info.update(
        {
            "CFBundleDisplayName": APP_NAME,
            "CFBundleShortVersionString": version,
            "CFBundleVersion": version,
            "NSHumanReadableCopyright": "MIT License",
            # Lets people drop documents on the Dock icon or use "Open With".
            "CFBundleDocumentTypes": [
                {
                    "CFBundleTypeName": "Word Document",
                    "CFBundleTypeRole": "Viewer",
                    "LSHandlerRank": "Alternate",
                    "LSItemContentTypes": ["org.openxmlformats.wordprocessingml.document"],
                },
                {
                    "CFBundleTypeName": "PDF Document",
                    "CFBundleTypeRole": "Viewer",
                    "LSHandlerRank": "Alternate",
                    "LSItemContentTypes": ["com.adobe.pdf"],
                },
                {
                    "CFBundleTypeName": "Image",
                    "CFBundleTypeRole": "Viewer",
                    "LSHandlerRank": "Alternate",
                    "LSItemContentTypes": [
                        "public.jpeg", "public.png", "org.webmproject.webp",
                        "com.microsoft.bmp", "com.compuserve.gif", "public.tiff",
                    ],
                },
            ],
        }
    )
    with plist_path.open("wb") as plist_file:
        plistlib.dump(info, plist_file)
    copy_license_notices(app / "Contents" / "Resources" / "Licenses")

    # The updated metadata and notices need to be covered by the signature.
    result = subprocess.run(
        ["codesign", "--force", "--deep", "--sign", "-", str(app)],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"Could not sign {app.name}: {result.stderr.strip()}")

    # PyInstaller also leaves the unbundled folder next to the app.
    shutil.rmtree(DIST_DIR / APP_NAME, ignore_errors=True)

    # ditto keeps the app's symlinks and signature intact, unlike zipfile.
    archive = DIST_DIR / f"{APP_NAME}-macos-{platform.machine()}.zip"
    archive.unlink(missing_ok=True)
    subprocess.run(["ditto", "-c", "-k", "--keepParent", str(app), str(archive)], check=True)
    print(f"Built {app}")
    return archive


# Windows


def windows_icon() -> Path:
    from PIL import Image

    icon = BUILD_DIR / f"{APP_NAME}.ico"
    with Image.open(ICON_PATH) as image:
        # Windows icons fill their square, so drop the macOS margin.
        image.crop(ICON_TILE).save(icon, sizes=[(size, size) for size in (16, 24, 32, 48, 64, 128, 256)])
    return icon


def extract_libreoffice(msi: Path, destination: Path) -> None:
    """Unpack the LibreOffice installer into a folder without installing it.

    An administrative install (msiexec /a) only copies the files out, so the
    result runs from any folder and leaves no trace in the system.
    """
    image = BUILD_DIR / "libreoffice"
    shutil.rmtree(image, ignore_errors=True)
    log = BUILD_DIR / "msiexec.log"
    # msiexec wants the quotes inside the property, so this has to be a string.
    command = f'msiexec /a "{msi.resolve()}" /qn /l*v "{log}" TARGETDIR="{image}"'
    if subprocess.run(command, check=False).returncode != 0:
        raise RuntimeError(f"msiexec could not unpack {msi.name}; see {log}")

    soffice = next(image.rglob("program/soffice.exe"), None)
    if soffice is None:
        raise RuntimeError(f"No program/soffice.exe in the unpacked {msi.name}")
    shutil.rmtree(destination, ignore_errors=True)
    shutil.move(str(soffice.parent.parent), str(destination))
    # The administrative install keeps a copy of the installer database.
    for leftover in destination.glob("*.msi"):
        leftover.unlink()

    # The installer would put LibreOffice's fonts (Carlito, Caladea, Liberation
    # and others) into C:\Windows\Fonts. LibreOffice also loads fonts from its
    # own share/fonts/truetype, so they go there and stay inside the bundle.
    fonts = destination / "share" / "fonts" / "truetype"
    fonts.mkdir(parents=True, exist_ok=True)
    for font in (destination / "Fonts").iterdir():
        shutil.move(str(font), str(fonts / font.name))
    (destination / "Fonts").rmdir()

    # LibreOffice needs the Visual C++ runtime, which the installer would put
    # into C:\Windows\System32. Keeping the DLLs next to soffice.exe lets the
    # bundle run on PCs without that runtime installed.
    for dll in (destination / "System64").glob("*.dll"):
        target = destination / "program" / dll.name
        if not target.exists():
            shutil.move(str(dll), str(target))
    for system_dir in ("System", "System64"):
        shutil.rmtree(destination / system_dir, ignore_errors=True)

    keep_english_only(destination)


def keep_english_only(libreoffice: Path) -> None:
    """Remove what a default English install leaves out.

    The administrative install unpacks every language. LibreOffice reads all of
    their settings and dictionaries on each start, which made a conversion take
    about four seconds instead of under one. What remains matches a default
    install on an English system.
    """
    # Interface translations and help play no part in rendering a document.
    # program/resource/common stays: it holds OpenSymbol, the font for bullets.
    for translation in (libreoffice / "program" / "resource").iterdir():
        if translation.name != "common":
            shutil.rmtree(translation)
    shutil.rmtree(libreoffice / "help", ignore_errors=True)

    registry = libreoffice / "share" / "registry"
    for settings in registry.glob("*.xcd"):
        if settings.name.startswith(LANGUAGE_SETTINGS) and not settings.name.startswith("Langpack-en-"):
            settings.unlink()
    for settings in (registry / "res").glob("*.xcd"):
        if not re.search(r"_en-[A-Z]{2}$", settings.stem):
            settings.unlink()

    for extension in (libreoffice / "share" / "extensions").iterdir():
        if extension.name not in KEPT_EXTENSIONS:
            shutil.rmtree(extension)


def folder_size(folder: Path) -> str:
    size = sum(path.stat().st_size for path in folder.rglob("*") if path.is_file())
    return f"{size / 1_000_000:.0f} MB"


def write_libreoffice_source_notice(libreoffice: Path, notices: Path) -> None:
    # The executable's product version includes the build number used by
    # the source archive, even when the downloaded MSI has been renamed.
    soffice = libreoffice / "program" / "soffice.exe"
    version = subprocess.check_output(
        [
            "powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
            "(Get-Item -LiteralPath $env:KERF_SOFFICE).VersionInfo.ProductVersion",
        ],
        env=_windows_powershell_env(KERF_SOFFICE=str(soffice)),
        text=True,
    ).strip()
    if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", version) is None:
        raise RuntimeError(f"Could not identify the bundled LibreOffice version: {version!r}")
    missing = [name for name in ("LICENSE.html", "NOTICE") if not (libreoffice / name).is_file()]
    if missing:
        raise RuntimeError(f"The unpacked LibreOffice has no {', '.join(missing)}")
    (notices / "LibreOffice-source.txt").write_text(
        f"LibreOffice {version}\n"
        "License notices are in ../LibreOffice/LICENSE.html and ../LibreOffice/NOTICE.\n"
        "Corresponding source code is available from The Document Foundation.\n"
        f"https://downloadarchive.documentfoundation.org/libreoffice/old/{version}/src/\n",
        encoding="utf-8",
    )


def build_windows(msi: Path) -> Path:
    run_pyinstaller(windows_icon())
    app_dir = DIST_DIR / APP_NAME
    libreoffice = app_dir / "LibreOffice"
    extract_libreoffice(msi, libreoffice)
    notices = app_dir / "Licenses"
    copy_license_notices(notices)
    write_libreoffice_source_notice(libreoffice, notices)

    # No version in the name, so the "latest release" download link never changes.
    archive = DIST_DIR / f"{APP_NAME}-windows-x64"
    archive = Path(shutil.make_archive(str(archive), "zip", root_dir=DIST_DIR, base_dir=APP_NAME))
    print(
        f"{app_dir.name}: {folder_size(app_dir)}, of which LibreOffice "
        f"{folder_size(libreoffice)}; {archive.name}: "
        f"{archive.stat().st_size / 1_000_000:.0f} MB"
    )
    return archive


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the Kerf desktop app.")
    parser.add_argument(
        "--libreoffice-msi",
        type=Path,
        help="Windows only: the official LibreOffice .msi installer to bundle.",
    )
    args = parser.parse_args()

    check_python()
    BUILD_DIR.mkdir(exist_ok=True)
    if sys.platform == "darwin":
        built = build_macos()
    elif sys.platform == "win32":
        if args.libreoffice_msi is None:
            parser.error("--libreoffice-msi is required on Windows")
        built = build_windows(args.libreoffice_msi)
    else:
        raise SystemExit("The desktop app can be built on macOS and Windows only.")
    print(f"Built {built}")


if __name__ == "__main__":
    main()
