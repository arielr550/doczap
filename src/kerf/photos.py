"""Create one PDF page per photo, in the supplied order."""

from __future__ import annotations

import tempfile
import threading
from collections.abc import Iterable
from pathlib import Path
from typing import BinaryIO

from PIL import Image, ImageMath, ImageOps
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, NumberObject, StreamObject

from kerf.process import check_cancelled
from kerf.utils.file_ops import FileIdentity, validate_input_path, validate_output_path
from kerf.utils.save_pdf import save_pdf

IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tif", ".tiff")
_FORMATS = ("JPEG", "PNG", "WEBP", "BMP", "GIF", "TIFF")


def _jpeg_bytes(image: Image.Image, source: BinaryIO) -> bytes | None:
    """Return the raw JPEG stream if the image can pass through without re-encoding."""
    if image.format == "JPEG":
        source.seek(0)
        return source.read()
    if image.format == "MPO":
        # Modern phone photos (HDR gain maps, portrait depth maps) are often MPOs.
        # Embed only the primary JPEG frame when its bounds are clean.
        mpinfo = getattr(image, "mpinfo", None)
        entries = mpinfo.get(0xB002) if isinstance(mpinfo, dict) else None
        if not entries or not isinstance(entries[0], dict):
            return None
        entry = entries[0]
        size = entry.get("Size")
        if entry.get("DataOffset") != 0 or not isinstance(size, int) or size <= 4:
            return None
        source.seek(0)
        data = source.read(size)
        if len(data) == size and data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9"):
            return data
    return None


def _image_stream(path: Path) -> tuple[StreamObject, int]:
    # Restrict Pillow to raster decoders. Open only the first frame of a GIF, TIFF or MPO.
    with path.open("rb") as source, Image.open(source, formats=_FORMATS) as image:
        image.load()
        stream = DecodedStreamObject()
        gray = image.mode == "L"
        # Phone cameras often record rotation in EXIF. Rotate the PDF content
        # so those photos can keep their compact JPEG representation too.
        rotation = 0
        orientation = image.getexif().get(274, 1)
        angles = {1: 0, 3: 180, 6: 90, 8: 270}
        jpeg_data = (
            _jpeg_bytes(image, source)
            if image.mode in ("L", "RGB") and orientation in angles
            else None
        )
        if jpeg_data is not None:
            rotation = angles[orientation]
            # Embed the original JPEG without another lossy encoding pass.
            stream.set_data(jpeg_data)
            stream[NameObject("/Filter")] = NameObject("/DCTDecode")
        else:
            ImageOps.exif_transpose(image, in_place=True)
            if image.mode.startswith("I;16"):
                # A direct conversion clips all values above 255 to white.
                scaled = image.convert("I")
                pixels = scaled.point(lambda value: value / 257).convert("L")
                transparent = image.info.get("transparency") if image.has_transparency_data else None
                if isinstance(transparent, int):
                    mask = ImageMath.lambda_eval(
                        lambda args: (args["a"] != transparent) * 255, a=scaled
                    ).convert("L")
                    composited = Image.new("L", image.size, 255)
                    composited.paste(pixels, mask=mask)
                    pixels = composited
                gray = True
            elif image.has_transparency_data:
                rgba = image.convert("RGBA")
                pixels = Image.new("RGB", image.size, "white")
                pixels.paste(rgba, mask=rgba.getchannel("A"))
                gray = False
            else:
                pixels = image if gray or image.mode == "RGB" else image.convert("RGB")
            stream.set_data(pixels.tobytes())
            stream = stream.flate_encode(level=3)

        stream[NameObject("/Type")] = NameObject("/XObject")
        stream[NameObject("/Subtype")] = NameObject("/Image")
        stream[NameObject("/Width")] = NumberObject(image.width)
        stream[NameObject("/Height")] = NumberObject(image.height)
        stream[NameObject("/ColorSpace")] = NameObject("/DeviceGray" if gray else "/DeviceRGB")
        stream[NameObject("/BitsPerComponent")] = NumberObject(8)
        return stream, rotation


def _add_photo(writer: PdfWriter, path: Path) -> None:
    try:
        image, rotation = _image_stream(path)
    except Image.UnidentifiedImageError as exc:
        raise ValueError(f"Cannot read {path.name} as a supported image.") from exc
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise ValueError(f"Cannot read {path.name} as an image ({exc}).") from exc

    # Fit the long edge to 11 inches without resampling, cropping or adding margins.
    scale = 11 * 72 / max(image["/Width"], image["/Height"])
    width, height = image["/Width"] * scale, image["/Height"] * scale
    page = writer.add_blank_page(width, height)
    page["/Resources"][NameObject("/XObject")] = DictionaryObject(
        {NameObject("/Photo"): writer._add_object(image)}
    )
    contents = DecodedStreamObject()
    contents.set_data(f"q {width:.6f} 0 0 {height:.6f} 0 0 cm /Photo Do Q\n".encode("ascii"))
    page[NameObject("/Contents")] = writer._add_object(contents)
    if rotation:
        page.rotate(rotation)
        page.transfer_rotation_to_content()


def photos_to_pdf(
    sources: Iterable[str | Path],
    destination: str | Path,
    *,
    overwrite: bool = False,
    replace_only: FileIdentity | None = None,
    cancel: threading.Event | None = None,
) -> int:
    """Write one PDF page per photo to destination. Return the number of pages.

    replace_only limits overwrite to the existing file with that identity.
    """
    check_cancelled(cancel)
    paths = [Path(path).expanduser().resolve() for path in sources]
    if not paths:
        raise ValueError("Choose at least one image.")
    output = Path(destination).expanduser()
    output = output.parent.resolve() / output.name
    for path in paths:
        validate_input_path(path)
        if path.suffix.lower() not in IMAGE_EXTENSIONS:
            raise ValueError(f"{path.name} is not a supported image.")
    validate_output_path(output, overwrite=overwrite)
    writer = PdfWriter()
    try:
        for path in paths:
            check_cancelled(cancel)
            _add_photo(writer, path)
        check_cancelled(cancel)
        with tempfile.TemporaryDirectory(prefix=".kerf_", dir=output.parent) as folder:
            staged = Path(folder) / output.name
            with staged.open("wb") as file:
                writer.write(file)
            check_cancelled(cancel)
            save_pdf(
                staged,
                output,
                input_path=paths[0],
                overwrite=overwrite,
                replace_only=replace_only,
            )
    finally:
        writer.close()
    return len(paths)
