"""Check a frozen app: its signatures, license notices, and real PDF workflows.

Usage: uv run python scripts/check_app.py dist/Kerf/Kerf.exe

On Windows, set LIBREOFFICE_BUILD to the bundled build, such as 26.2.7.3.
"""

from __future__ import annotations

import fnmatch
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image
from pypdf import PdfReader, PdfWriter

# Reuse the small DOCX fixture. Only the child app runs the workflows.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
from build_app import (
    PSF_SIGNER,
    WINDOWS_LICENSE_MARKERS,
    authenticode_signatures,
    notice_names,
)
from test_integration import write_minimal_docx

WINDOWS_BINARY_SUFFIXES = {".exe", ".dll", ".pyd"}
MICROSOFT_SIGNER = "O=Microsoft Corporation"
# Non-Python binaries outside LibreOffice that are not signed by PSF or Microsoft.
# If any of them is later signed (for example Kerf.exe via SignPath), a valid
# signature is accepted too.
WINDOWS_ALLOWED_UNSIGNED = (
    "kerf.exe",
    "_internal/cryptography/hazmat/bindings/_rust.pyd",
    "_internal/_cffi_backend.*.pyd",
    # Native codecs and image extensions in the pinned Pillow wheel.
    *(f"_internal/pil/_{module}.*.pyd" for module in (
        "avif", "imaging", "imagingcms", "imagingft", "imagingmath",
        "imagingmorph", "imagingtk", "webp",
    )),
)
WINDOWS_REQUIRED_PSF_BINARIES = (
    "_internal/python3.dll",
    "_internal/_ctypes.pyd",
    "_internal/_lzma.pyd",
    "_internal/_elementtree.pyd",
    "_internal/_tkinter.pyd",
)
WINDOWS_REQUIRED_PSF_DLL_PATTERN = re.compile(r"_internal/python3\d+\.dll")


def validate_windows_signatures(records: list[dict[str, str]]) -> tuple[int, int, int]:
    """Validate Authenticode records for Windows binaries outside LibreOffice."""
    problems: list[str] = []
    psf_files: set[str] = set()
    psf_signed = 0
    microsoft_signed = 0
    expected_unsigned = 0

    for record in records:
        rel = record["path"].replace("\\", "/").lower()
        status = record["status"]
        sig_type = record["signature_type"]
        subject = record["subject"]

        if any(fnmatch.fnmatch(rel, pattern) for pattern in WINDOWS_ALLOWED_UNSIGNED):
            if status == "NotSigned":
                expected_unsigned += 1
            elif status != "Valid":
                problems.append(f"{rel}: invalid signature ({status}, {subject or 'no signer'})")
            continue

        if status != "Valid":
            problems.append(f"{rel}: expected Valid signature, got {status} ({subject or 'unsigned'})")
            continue

        if PSF_SIGNER in subject:
            if sig_type != "Authenticode":
                problems.append(
                    f"{rel}: PSF binary must have an embedded Authenticode signature, got {sig_type}"
                )
            else:
                psf_signed += 1
                psf_files.add(rel)
        elif MICROSOFT_SIGNER in subject:
            microsoft_signed += 1
        else:
            problems.append(f"{rel}: unexpected signer {subject!r}")

    missing_required = [name for name in WINDOWS_REQUIRED_PSF_BINARIES if name not in psf_files]
    if not any(WINDOWS_REQUIRED_PSF_DLL_PATTERN.fullmatch(name) for name in psf_files):
        missing_required.insert(0, "_internal/python3*.dll")
    if missing_required:
        problems.append(f"missing required PSF-signed binaries: {', '.join(missing_required)}")

    if problems:
        raise RuntimeError(
            "Windows binary signature verification failed:\n  - " + "\n  - ".join(problems)
        )
    return psf_signed, microsoft_signed, expected_unsigned


def check_signatures(executable: Path) -> None:
    if sys.platform != "win32":
        return
    app_dir = executable.parent
    libreoffice_dir = app_dir / "LibreOffice"
    binaries = sorted(
        path
        for path in app_dir.rglob("*")
        if path.is_file()
        and path.suffix.lower() in WINDOWS_BINARY_SUFFIXES
        and not path.is_relative_to(libreoffice_dir)
    )
    records = [
        {**record, "path": Path(record["path"]).relative_to(app_dir).as_posix()}
        for record in authenticode_signatures(binaries)
    ]
    psf_signed, microsoft_signed, expected_unsigned = validate_windows_signatures(records)
    print(
        f"Windows binary signatures verified ({psf_signed} PSF, {microsoft_signed} Microsoft, "
        f"{expected_unsigned} expected unsigned)",
        flush=True,
    )


def check_notices(executable: Path) -> None:
    if sys.platform == "darwin":
        notices = executable.parents[1] / "Resources" / "Licenses"
    else:
        notices = executable.parent / "Licenses"
    missing = [name for name in notice_names() if not (notices / name).is_file()]
    if missing:
        raise RuntimeError(f"The packaged app is missing license notices: {missing}")
    if sys.platform == "win32":
        python_license = (notices / "Python" / "LICENSE.txt").read_text(encoding="utf-8")
        missing_markers = [m for m in WINDOWS_LICENSE_MARKERS if m not in python_license]
        if missing_markers:
            raise RuntimeError(
                f"The packaged Python LICENSE.txt is missing expected terms: {missing_markers}"
            )
        # The Windows app bundles LibreOffice, so it points to its source.
        source = (notices / "LibreOffice-source.txt").read_text(encoding="utf-8")
        build = os.environ.get("LIBREOFFICE_BUILD", "").strip()
        if not build:
            if not re.search(r"/libreoffice/old/\d+\.\d+\.\d+\.\d+/src/", source):
                raise RuntimeError("The LibreOffice source notice does not include a versioned source URL")
        elif f"/libreoffice/old/{build}/src/" not in source:
            raise RuntimeError(f"The LibreOffice source notice does not point to {build}")
        for name in ("LICENSE.html", "NOTICE"):
            if not (executable.parent / "LibreOffice" / name).is_file():
                raise RuntimeError(f"The bundled LibreOffice has no {name}")
    print(f"License notices present in {notices}", flush=True)


def main() -> None:
    executable = Path(sys.argv[1]).resolve()
    if not executable.is_file():
        raise SystemExit(f"App executable not found: {executable}")

    check_signatures(executable)
    check_notices(executable)

    def run(*arguments: str) -> int:
        result = subprocess.run(
            [str(executable), *arguments], capture_output=True, text=True, timeout=90
        )
        print(f"{' '.join(Path(argument).name for argument in arguments)}: exit {result.returncode}", flush=True)
        if result.stdout:
            print(result.stdout, flush=True)
        if result.stderr:
            print(result.stderr, flush=True)
        return result.returncode

    def convert(source: Path, output: Path, *, overwrite: bool = False) -> int:
        return run("--check-convert", str(source), str(output), *(["--overwrite"] if overwrite else []))

    with tempfile.TemporaryDirectory(prefix="kerf frozen check ") as temporary:
        folder = Path(temporary)
        source = folder / "résumé draft.docx"
        output = folder / "converted report.pdf"
        write_minimal_docx(source)
        original = source.read_bytes()
        if convert(source, output) != 0 or not output.read_bytes().startswith(b"%PDF"):
            raise RuntimeError("The packaged app could not convert a real DOCX")
        pdf = output.read_bytes()
        if convert(source, output) == 0 or output.read_bytes() != pdf:
            raise RuntimeError("The packaged app replaced a PDF without consent")
        source.write_bytes(b"unreadable DOCX")
        if convert(source, output, overwrite=True) == 0 or output.read_bytes() != pdf:
            raise RuntimeError("A failed packaged conversion damaged the old PDF")
        source.write_bytes(original)
        output.write_bytes(b"old PDF")
        if convert(source, output, overwrite=True) != 0 or not output.read_bytes().startswith(b"%PDF"):
            raise RuntimeError("The packaged app could not replace a PDF with consent")
        if source.read_bytes() != original:
            raise RuntimeError("The packaged app modified the source DOCX")

        # Use the image PDF as the second merge input, exercising the frozen codecs.
        jpeg = folder / "portrait.jpg"
        png = folder / "landscape.png"
        Image.new("RGB", (20, 40), "red").save(jpeg)
        Image.new("RGBA", (40, 20), "blue").save(png)
        second = folder / "photos.pdf"
        if run("--check-photos", str(second), str(jpeg), str(png)) != 0:
            raise RuntimeError("The packaged app could not combine images")
        if len(PdfReader(second).pages) != 2:
            raise RuntimeError("The packaged image PDF lost pages")
        photos_pdf = second.read_bytes()
        if run("--check-photos", str(second), str(jpeg), str(png)) == 0 or second.read_bytes() != photos_pdf:
            raise RuntimeError("The packaged app replaced a photos PDF without consent")
        # Also verify an AES-encrypted PDF with an empty user password merges.
        aes_pdf = folder / "aes-restricted.pdf"
        aes_writer = PdfWriter()
        aes_writer.add_blank_page(width=100, height=100)
        aes_writer.encrypt("", "owner", algorithm="AES-256")
        with aes_pdf.open("wb") as handle:
            aes_writer.write(handle)
        merged = folder / "merged ü.pdf"
        if run("--check-merge", str(merged), str(output), str(second), str(aes_pdf)) != 0:
            raise RuntimeError("The packaged app could not merge PDFs")
        expected_pages = len(PdfReader(output).pages) + len(PdfReader(second).pages) + 1
        if len(PdfReader(merged).pages) != expected_pages:
            raise RuntimeError("The packaged merge lost pages")
        merged_pdf = merged.read_bytes()
        if run("--check-merge", str(merged), str(output), str(second)) == 0 or merged.read_bytes() != merged_pdf:
            raise RuntimeError("The packaged app replaced a merged PDF without consent")

        parts = folder / "split"
        parts.mkdir()
        if run("--check-split", str(merged), str(parts)) != 0:
            raise RuntimeError("The packaged app could not split the merged PDF")
        files = list(parts.iterdir())
        if len(files) != expected_pages or any(len(PdfReader(path).pages) != 1 for path in files):
            raise RuntimeError("The packaged split produced unexpected pages")
        first_part = files[0]
        first_part_bytes = first_part.read_bytes()
        if run("--check-split", str(merged), str(parts)) == 0 or first_part.read_bytes() != first_part_bytes:
            raise RuntimeError("The packaged app replaced a split PDF without consent")

        expected = sorted(path.name for path in (source, output, jpeg, png, second, aes_pdf, merged, parts))
        if sorted(path.name for path in folder.iterdir()) != expected:
            raise RuntimeError("The packaged app left temporary files")
    print("Packaged PDF workflow checks passed", flush=True)


if __name__ == "__main__":
    main()
