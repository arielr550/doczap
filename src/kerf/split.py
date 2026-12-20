"""Split a PDF into individual pages or user-selected page ranges."""

from __future__ import annotations

import re
import tempfile
import threading
from pathlib import Path

from pypdf import PdfWriter
from pypdf.errors import PyPdfError

from kerf.merge import copy_layers, read_pdf
from kerf.process import check_cancelled
from kerf.utils.file_ops import FileIdentity, file_identity, validate_input_path, validate_output_path
from kerf.utils.save_pdf import save_pdf


def parse_page_ranges(text: str, count: int) -> list[tuple[int, int]]:
    """Return inclusive, one-based page pairs in the requested order."""
    if not count:
        raise ValueError("This PDF has no pages to split.")
    if not text.strip():
        return [(page, page) for page in range(1, count + 1)]

    ranges = []
    for item in text.split(","):
        match = re.fullmatch(r"(\d+)\s*(?:-\s*(\d+))?", item.strip())
        if not match:
            raise ValueError("Enter pages or ranges separated by commas, like 1-3, 4, 5-7.")
        first = int(match[1])
        last = int(match[2] or match[1])
        if not 1 <= first <= last <= count:
            raise ValueError(f"Choose pages from 1 to {count}, with each range in ascending order.")
        ranges.append((first, last))
    if len(set(ranges)) != len(ranges):
        raise ValueError("Enter each page or range only once.")
    return ranges


def split_pdf(
    source: str | Path,
    destination_dir: str | Path,
    ranges: str = "",
    *,
    cancel: threading.Event | None = None,
) -> list[Path]:
    """Save one file per comma-separated range, or one per page if blank."""
    check_cancelled(cancel)
    path = Path(source).expanduser().resolve()
    validate_input_path(path)
    if path.suffix.lower() != ".pdf":
        raise ValueError(f"{path.name} is not a PDF.")
    folder = Path(destination_dir).expanduser().resolve()
    reader = read_pdf(path)
    count = len(reader.pages)
    parts = parse_page_ranges(ranges, count)
    digits = max(3, len(str(count)))
    outputs = []
    for first, last in parts:
        check_cancelled(cancel)
        label = f"{first:0{digits}d}"
        if last != first:
            label += f"-{last:0{digits}d}"
        output = folder / f"{path.stem} - {label}.pdf"
        validate_output_path(output, overwrite=False, input_path=path)
        outputs.append(output)

    # Finish every part before publishing any. Each final rename is exclusive
    # in case another program creates a file after the preflight check.
    with tempfile.TemporaryDirectory(prefix=".kerf_", dir=folder) as temp_dir:
        for (first, last), output in zip(parts, outputs):
            check_cancelled(cancel)
            writer = PdfWriter()
            try:
                writer.append(reader, pages=(first - 1, last))
                copy_layers([(path, reader)], writer)
                with (Path(temp_dir) / output.name).open("wb") as stream:
                    writer.write(stream)
            except PyPdfError as exc:
                raise ValueError(f"Could not split {path.name} ({exc}).") from exc
            finally:
                writer.close()

        check_cancelled(cancel)
        published: list[tuple[Path, FileIdentity | None]] = []
        try:
            for output in outputs:
                staged = Path(temp_dir) / output.name
                staged_identity = file_identity(staged)
                save_pdf(staged, output, input_path=path, overwrite=False)
                published.append((output, staged_identity))
        except BaseException:
            # Roll back any parts created during this publish loop, only if they
            # are still the exact files Kerf just published.
            for created, identity in reversed(published):
                try:
                    if identity is not None and file_identity(created) == identity:
                        created.unlink()
                except OSError:
                    pass
            raise
    return outputs
