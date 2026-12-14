from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

from doczap.converters.base import Converter
from doczap.process import check_cancelled, run_process
from doczap.utils.file_ops import FileIdentity, validate_output_path
from doczap.utils.save_pdf import save_pdf
from doczap.system import (
    bundled_soffice,
    cache_dir,
    soffice_candidates,
    soffice_environment,
    try_lock,
)

# Name the import filter explicitly. Without it LibreOffice falls back to its
# plain-text importer for unreadable files and "successfully" renders the raw
# bytes as a PDF instead of failing.
INPUT_FILTERS = {
    ".docx": "MS Word 2007 XML",
}


def find_soffice(binary: str = "soffice") -> str | None:
    # A build that ships its own LibreOffice always uses it: that copy is the
    # one the build was tested with.
    bundled = bundled_soffice()
    if bundled is not None and bundled.is_file():
        return str(bundled)
    found = shutil.which(binary)
    if found is not None:
        # Launching LibreOffice through a symlink such as /usr/local/bin/soffice
        # adds about 1.5 seconds of startup on macOS.
        return os.path.realpath(found)
    for candidate in soffice_candidates():
        if candidate.is_file():
            return str(candidate)
    return None


# soffice logs these harmless lines on every headless launch.
STDERR_NOISE = (
    "Task policy set failed",  # macOS
    "Could not find platform independent libraries",  # Windows
)


def clean_stderr(stderr: str) -> str:
    lines = [
        line for line in stderr.splitlines() if not any(noise in line for noise in STDERR_NOISE)
    ]
    return "\n".join(lines).strip()


OOR_NS = "http://openoffice.org/2001/registry"
XS_NS = "http://www.w3.org/2001/XMLSchema"
XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"
ET.register_namespace("oor", OOR_NS)
ET.register_namespace("xs", XS_NS)
ET.register_namespace("xsi", XSI_NS)

# LibreOffice downloads images that a document only links to on the web while
# rendering it, and can check for updates. Block both in DocZap's profile.
PROFILE_SETTINGS: tuple[tuple[str, str, str, str | None], ...] = (
    ("/org.openoffice.Office.Common/Security/Scripting", "BlockUntrustedRefererLinks", "true", None),
    (
        "/org.openoffice.Office.Jobs/Jobs/org.openoffice.Office.Jobs:Job['UpdateCheck']/Arguments",
        "AutoCheckEnabled",
        "false",
        "xs:boolean",
    ),
)
EMPTY_REGISTRY = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    f'<oor:items xmlns:oor="{OOR_NS}" xmlns:xs="{XS_NS}" xmlns:xsi="{XSI_NS}">\n'
    "</oor:items>\n"
)


def _uses_namespace(root: ET.Element, namespace: str) -> bool:
    prefix = f"{{{namespace}}}"
    return any(
        elem.tag.startswith(prefix) or any(attr.startswith(prefix) for attr in elem.attrib)
        for elem in root.iter()
    )


def block_remote_links(profile: Path) -> None:
    registry = profile / "user" / "registrymodifications.xcu"
    text = registry.read_text(encoding="utf-8") if registry.exists() else EMPTY_REGISTRY
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        root = ET.fromstring(EMPTY_REGISTRY)
    if root.tag != f"{{{OOR_NS}}}items":
        root = ET.fromstring(EMPTY_REGISTRY)

    oor_path = f"{{{OOR_NS}}}path"
    oor_name = f"{{{OOR_NS}}}name"
    oor_op = f"{{{OOR_NS}}}op"
    oor_type = f"{{{OOR_NS}}}type"

    for path, name, value, value_type in PROFILE_SETTINGS:
        # Remove any existing matching setting (even if LibreOffice reformatted
        # attributes or wrote a different value) before writing the canonical one.
        for item in list(root):
            if item.tag != "item" or item.get(oor_path) != path:
                continue
            props = [child for child in item if child.tag == "prop" and child.get(oor_name) == name]
            if not props:
                continue
            for prop in props:
                item.remove(prop)
            if len(item) == 0:
                root.remove(item)

        item = ET.SubElement(root, "item", {oor_path: path})
        prop_attrib = {oor_name: name, oor_op: "fuse"}
        if value_type is not None:
            prop_attrib[oor_type] = value_type
        prop = ET.SubElement(item, "prop", prop_attrib)
        val = ET.SubElement(prop, "value")
        val.text = value
        item.tail = "\n"

    # QNames in attribute values (oor:type="xs:boolean") need xmlns:xs declared,
    # which ElementTree only emits automatically when an element/attr uses XS_NS.
    if not _uses_namespace(root, XS_NS):
        root.set("xmlns:xs", XS_NS)

    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text(
        ET.tostring(root, encoding="unicode", xml_declaration=True) + "\n", encoding="utf-8"
    )


def profile_cache_dir() -> Path:
    return cache_dir() / "lo-profile"


@contextmanager
def libreoffice_profile() -> Iterator[Path]:
    """Yield a LibreOffice user profile directory for one soffice run.

    A reused profile skips LibreOffice's first-start setup. Two soffice
    processes must not share a profile, so the cached one is used only while
    holding its lock; a concurrent run gets a throwaway profile instead.
    """
    cache = profile_cache_dir()
    with ExitStack() as stack:
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            lock = stack.enter_context(open(cache.parent / "lo-profile.lock", "a"))
            locked = try_lock(lock)
        except OSError:
            locked = False
        if locked:
            profile = cache
        else:
            profile = Path(
                stack.enter_context(tempfile.TemporaryDirectory(prefix="doczap_lo_profile_"))
            )
        block_remote_links(profile)
        yield profile


class LibreOfficeConverter(Converter):
    def __init__(self, soffice_binary: str = "soffice", timeout_seconds: int = 60) -> None:
        resolved = find_soffice(soffice_binary)
        if resolved is None:
            raise RuntimeError(
                "LibreOffice binary 'soffice' was not found in PATH or its standard "
                "install location. Install LibreOffice and ensure 'soffice' is accessible."
            )
        self.soffice_binary = resolved
        self.timeout_seconds = timeout_seconds

    def convert(
        self, input_path: str, output_path: str, *, overwrite: bool = False,
        replace_only: FileIdentity | None = None,
        cancel: threading.Event | None = None,
    ) -> None:
        src = Path(input_path)
        dst = Path(output_path)
        validate_output_path(dst, overwrite=overwrite, input_path=src)

        # Always render into an empty directory: LibreOffice can exit 0 without
        # writing anything, so an existing PDF at dst must never count as output.
        with tempfile.TemporaryDirectory(prefix=".doczap_", dir=dst.parent) as temp_dir:
            temp_dir_path = Path(temp_dir)
            result = self._run_soffice(src, temp_dir_path, cancel=cancel)
            produced = temp_dir_path / f"{src.stem}.pdf"
            if not produced.is_file():
                raise RuntimeError(
                    f"LibreOffice did not produce a PDF for {src.name}. "
                    f"stderr='{clean_stderr(result.stderr)}'"
                )
            check_cancelled(cancel)
            save_pdf(produced, dst, input_path=src, overwrite=overwrite, replace_only=replace_only)

    def _run_soffice(
        self, input_file: Path, output_dir: Path, *, cancel: threading.Event | None = None
    ) -> subprocess.CompletedProcess[str]:
        with libreoffice_profile() as profile_dir:
            command = [
                self.soffice_binary,
                f"-env:UserInstallation={profile_dir.as_uri()}",
                "--headless",
            ]
            input_filter = INPUT_FILTERS.get(input_file.suffix.lower())
            if input_filter is not None:
                command.append(f"--infilter={input_filter}")
            command += [
                "--convert-to",
                "pdf",
                "--outdir",
                str(output_dir),
                str(input_file),
            ]
            try:
                result = run_process(
                    command,
                    timeout=self.timeout_seconds,
                    env={**os.environ, **soffice_environment()},
                    cancel=cancel,
                )
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError(
                    f"LibreOffice conversion timed out after {self.timeout_seconds} seconds."
                ) from exc
        if result.returncode != 0:
            stdout = result.stdout.strip()
            stderr = clean_stderr(result.stderr)
            raise RuntimeError(
                "LibreOffice conversion command failed "
                f"(exit={result.returncode}). stdout='{stdout}' stderr='{stderr}'"
            )
        return result
