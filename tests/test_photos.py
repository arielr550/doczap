import io
import struct
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from pypdf import PdfReader, PdfWriter

from kerf.photos import photos_to_pdf
from kerf.process import ConversionCancelled
from kerf.utils.file_ops import file_identity


class PhotoTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.output = self.root / "album.pdf"
        self.jpeg = self.root / "photo.JPG"
        Image.new("RGB", (18, 12), "blue").save(self.jpeg)

    def test_order_jpeg_passthrough_and_transparency(self):
        png = self.root / "scan.png"
        image = Image.new("RGBA", (10, 20))
        image.putpixel((0, 0), (12, 34, 56, 255))
        image.save(png)
        self.assertEqual(photos_to_pdf([png, self.jpeg], self.output), 2)
        first, second = PdfReader(self.output).pages
        self.assertEqual(first.mediabox.width, first.mediabox.height / 2)
        self.assertIn(b"/Photo Do", first.get_contents().get_data())
        pixels = first.images[0].image
        self.assertEqual(pixels.getpixel((0, 0)), (12, 34, 56))
        self.assertEqual(pixels.getpixel((1, 0)), (255, 255, 255))
        self.assertEqual(second.images[0].data, self.jpeg.read_bytes())

    def test_orientation_and_first_frame(self):
        rotated = self.root / "portrait.jpg"
        exif = Image.Exif()
        exif[274] = 6
        Image.new("RGB", (20, 10)).save(rotated, exif=exif)
        gif = self.root / "animation.gif"
        Image.new("RGB", (8, 8), "red").save(
            gif, save_all=True, append_images=[Image.new("RGB", (8, 8), "blue")]
        )
        photos_to_pdf([rotated, gif], self.output)
        first, second = PdfReader(self.output).pages
        self.assertEqual(first["/Resources"]["/XObject"]["/Photo"].get_data(), rotated.read_bytes())
        self.assertGreater(first.mediabox.height, first.mediabox.width)
        self.assertEqual(second.images[0].image.convert("RGB").getpixel((0, 0)), (255, 0, 0))

    def test_16_bit_grayscale_scan(self):
        scan = self.root / "scan.png"
        Image.new("I;16", (10, 10), 32768).save(scan)
        photos_to_pdf([scan], self.output)
        pixels = PdfReader(self.output).pages[0].images[0].image
        self.assertAlmostEqual(pixels.getpixel((0, 0)), 128, delta=1)

    def test_16_bit_grayscale_transparency_composites_onto_white(self):
        for transparent_value in (0, 32768):
            with self.subTest(transparent=transparent_value):
                scan = self.root / f"scan_{transparent_value}.png"
                output = self.root / f"scan_{transparent_value}.pdf"
                image = Image.new("I;16", (10, 10), transparent_value)
                opaque_value = 32768 if transparent_value != 32768 else 16384
                image.putpixel((2, 2), opaque_value)
                image.putpixel((4, 4), 100)
                image.save(scan, transparency=transparent_value)

                photos_to_pdf([scan], output)
                pixels = PdfReader(output).pages[0].images[0].image
                self.assertEqual(pixels.getpixel((0, 0)), 255)
                self.assertAlmostEqual(pixels.getpixel((2, 2)), opaque_value // 257, delta=1)
                self.assertEqual(pixels.getpixel((4, 4)), 0)

    def test_invalid_image_leaves_no_partial_output(self):
        broken = self.root / "broken.png"
        broken.write_bytes(b"broken")
        with self.assertRaisesRegex(ValueError, "broken.png") as ctx:
            photos_to_pdf([self.jpeg, broken], self.output)
        self.assertNotIn("BufferedReader", str(ctx.exception))
        self.assertFalse(self.output.exists())

    def test_inputs_are_validated_before_decoding(self):
        missing = self.root / "missing.png"
        with patch("kerf.photos._add_photo") as add_photo:
            with self.assertRaises(FileNotFoundError):
                photos_to_pdf([self.jpeg, missing], self.output)
        add_photo.assert_not_called()

    def test_mpo_primary_jpeg_passes_through_without_trailing_frames(self):
        first_buf, second_buf = io.BytesIO(), io.BytesIO()
        Image.new("RGB", (20, 10), "red").save(first_buf, format="JPEG")
        Image.new("RGB", (20, 10), "blue").save(second_buf, format="JPEG")
        j1, j2 = first_buf.getvalue(), second_buf.getvalue()

        # Minimal valid APP2 MPF header pointing to two embedded JPEG images.
        j1_len = len(j1) + 90
        j2_offset = j1_len - 10
        mp_body = bytearray()
        mp_body += b"II" + struct.pack("<HI", 42, 8)
        mp_body += struct.pack("<H", 3)
        mp_body += struct.pack("<HHI4s", 0xB000, 7, 4, b"0100")
        mp_body += struct.pack("<HHII", 0xB001, 4, 1, 2)
        mp_body += struct.pack("<HHII", 0xB002, 7, 32, 50)
        mp_body += struct.pack("<I", 0)
        mp_body += struct.pack("<IIIHH", 0x030000, j1_len, 0, 0, 0)
        mp_body += struct.pack("<IIIHH", 0x010002, len(j2), j2_offset, 0, 0)
        payload = b"MPF\x00" + bytes(mp_body)
        app2 = b"\xff\xe2" + struct.pack(">H", len(payload) + 2) + payload
        primary = j1[:2] + app2 + j1[2:]
        mpo = self.root / "iphone.jpg"
        mpo.write_bytes(primary + j2)

        photos_to_pdf([mpo], self.output)
        xobj = PdfReader(self.output).pages[0]["/Resources"]["/XObject"]["/Photo"].get_object()
        self.assertEqual(xobj["/Filter"], "/DCTDecode")
        self.assertEqual(xobj.get_data(), primary)

    def test_overwrite_respects_replace_only_identity(self):
        self.output.write_bytes(b"old")
        agreed = file_identity(self.output)
        self.output.write_bytes(b"changed by another app")
        with self.assertRaises(FileExistsError):
            photos_to_pdf([self.jpeg], self.output, overwrite=True, replace_only=agreed)
        self.assertEqual(self.output.read_bytes(), b"changed by another app")

        agreed = file_identity(self.output)
        self.assertEqual(
            photos_to_pdf([self.jpeg], self.output, overwrite=True, replace_only=agreed), 1
        )
        self.assertEqual(len(PdfReader(self.output).pages), 1)

    def test_cancel_before_publish(self):
        cancel = threading.Event()
        with patch.object(PdfWriter, "write", side_effect=lambda file: cancel.set()):
            with self.assertRaises(ConversionCancelled):
                photos_to_pdf([self.jpeg], self.output, cancel=cancel)
        self.assertEqual(list(self.root.iterdir()), [self.jpeg])

    def test_existing_file_is_kept(self):
        self.output.write_bytes(b"keep")
        with self.assertRaises(FileExistsError):
            photos_to_pdf([self.jpeg], self.output)
        self.assertEqual(self.output.read_bytes(), b"keep")
