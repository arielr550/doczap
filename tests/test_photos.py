import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from pypdf import PdfReader, PdfWriter

from kerf.photos import photos_to_pdf
from kerf.process import ConversionCancelled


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

    def test_invalid_image_leaves_no_partial_output(self):
        broken = self.root / "broken.png"
        broken.write_bytes(b"broken")
        with self.assertRaisesRegex(ValueError, "broken.png"):
            photos_to_pdf([self.jpeg, broken], self.output)
        self.assertFalse(self.output.exists())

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
