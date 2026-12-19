"""Create one PDF page per photo, in the supplied order."""

from __future__ import annotations

import tempfile
import threading
from collections.abc import Iterable
from pathlib import Path

from PIL import Image, ImageOps
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, NumberObject, StreamObject

from kerf.process import check_cancelled
from kerf.utils.file_ops import validate_input_path, validate_output_path
from kerf.utils.save_pdf import save_pdf

IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tif", ".tiff")
_FORMATS = ("JPEG", "PNG", "WEBP", "BMP", "GIF", "TIFF")


def _image_stream(path: Path) -> tuple[StreamObject, int]:
    # Restrict Pillow to raster decoders. Open only the first frame of a GIF or TIFF.
    with path.open("rb") as source, Image.open(source, formats=_FORMATS) as image:
        image.load()
        stream = DecodedStreamObject()
        gray = image.mode == "L"
        # Phone cameras often record rotation in EXIF. Rotate the PDF content
        # so those photos can keep their compact JPEG representation too.
        rotation = 0
        orientation = image.getexif().get(274, 1)
        angles = {1: 0, 3: 180, 6: 90, 8: 270}
        if image.format == "JPEG" and image.mode in ("L", "RGB") and orientation in angles:
            rotation = angles[orientation]
            # Embed the original JPEG without another lossy encoding pass.
            source.seek(0)
            stream.set_data(source.read())
            stream[NameObject("/Filter")] = NameObject("/DCTDecode")
        else:
            ImageOps.exif_transpose(image, in_place=True)
            if image.mode.startswith("I;16"):
                # A direct conversion clips all values above 255 to white.
                pixels = image.convert("I").point(lambda value: value / 257).convert("L")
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
    cancel: threading.Event | None = None,
) -> int:
    """Publish a new PDF without replacing any file. Return the number of pages."""
    check_cancelled(cancel)
    paths = [Path(path).expanduser() for path in sources]
    if not paths:
        raise ValueError("Choose at least one image.")
    output = Path(destination).expanduser()
    output = output.parent.resolve() / output.name
    validate_output_path(output, overwrite=False)
    writer = PdfWriter()
    try:
        for path in paths:
            check_cancelled(cancel)
            validate_input_path(path)
            if path.suffix.lower() not in IMAGE_EXTENSIONS:
                raise ValueError(f"{path.name} is not a supported image.")
            _add_photo(writer, path)
        check_cancelled(cancel)
        with tempfile.TemporaryDirectory(prefix=".kerf_", dir=output.parent) as folder:
            staged = Path(folder) / output.name
            with staged.open("wb") as file:
                writer.write(file)
            check_cancelled(cancel)
            save_pdf(staged, output, input_path=paths[0], overwrite=False)
    finally:
        writer.close()
    return len(paths)
