import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from pypdf import PdfWriter

from kerf.process import ConversionCancelled
from kerf.split import split_pdf
from test_merge import hidden_layers, page_widths, write_layered_pdf, write_pdf


class SplitTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.source = write_pdf(self.folder / "Report.pdf", 100, 200, 300, 400)

    def test_blank_splits_every_page(self):
        outputs = split_pdf(self.source, self.folder)
        self.assertEqual([p.name for p in outputs], [f"Report - 00{i}.pdf" for i in range(1, 5)])
        self.assertEqual([page_widths(p) for p in outputs], [[100], [200], [300], [400]])

    def test_one_file_per_requested_range_in_order(self):
        outputs = split_pdf(self.source, self.folder, "4, 1 - 2")
        self.assertEqual([p.name for p in outputs], ["Report - 004.pdf", "Report - 001-002.pdf"])
        self.assertEqual([page_widths(p) for p in outputs], [[400], [100, 200]])

    def test_hidden_layer_stays_hidden(self):
        source = write_layered_pdf(self.folder / "layers.pdf", 200, hidden=True)
        output, = split_pdf(source, self.folder)
        self.assertEqual(hidden_layers(output), [True])

    def test_invalid_ranges_create_nothing(self):
        for ranges in ("0", "1-5", "4-2", "1,", "1-2-3", "1, 01-1", "-2", "abc"):
            with self.subTest(ranges=ranges), self.assertRaises(ValueError):
                split_pdf(self.source, self.folder, ranges)
        self.assertEqual(list(self.folder.iterdir()), [self.source])

    def test_late_name_collision_blocks_entire_split(self):
        existing = self.folder / "Report - 004.pdf"
        existing.write_bytes(b"keep")
        with self.assertRaises(FileExistsError):
            split_pdf(self.source, self.folder)
        self.assertEqual(existing.read_bytes(), b"keep")
        self.assertCountEqual(self.folder.iterdir(), [self.source, existing])

    def test_cancel_during_writing_discards_staged_files(self):
        cancel = threading.Event()
        write = PdfWriter.write

        def stop_after_write(writer, stream):
            write(writer, stream)
            cancel.set()

        with patch.object(PdfWriter, "write", stop_after_write), self.assertRaises(ConversionCancelled):
            split_pdf(self.source, self.folder, cancel=cancel)
        self.assertEqual(list(self.folder.iterdir()), [self.source])
