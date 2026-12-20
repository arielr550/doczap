"""Window tests. They need Tk and a display, so they skip on headless machines.

All tests share one Tk root, as the app does: creating a second Tk after
destroying the first can crash Tk on macOS.
"""

from __future__ import annotations

import io
import os
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import Mock, patch

from pypdf import PdfReader

try:
    import tkinter as tk
except ImportError:
    ROOT = None
else:
    from kerf import desktop

    try:
        ROOT = tk.Tk()
        ROOT.withdraw()
    except tk.TclError:
        ROOT = None


def tearDownModule() -> None:
    if ROOT is not None:
        ROOT.destroy()


def fake_convert(source, output, *, overwrite=False, replace_only=None, cancel=None):
    Path(output).write_bytes(b"%PDF")
    return Path(output)


@unittest.skipUnless(ROOT is not None, "Tk cannot open a window here")
class DesktopWindowTests(unittest.TestCase):
    def setUp(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.folder = Path(temp_dir.name).resolve()
        self.root = ROOT
        self.addCleanup(self.clear_root)
        soffice = patch("kerf.desktop.find_soffice", return_value="/usr/bin/soffice")
        soffice.start()
        self.addCleanup(soffice.stop)

    def clear_root(self) -> None:
        for child in self.root.winfo_children():
            child.destroy()

    def document(self, name: str) -> Path:
        path = self.folder / name
        path.write_bytes(b"docx")
        return path

    def wait_until_idle(self, app: desktop.App) -> None:
        deadline = time.monotonic() + 10
        while app.busy and time.monotonic() < deadline:
            self.root.update()
            time.sleep(0.01)
        self.assertFalse(app.busy)

    def test_only_word_documents_are_listed_once(self) -> None:
        report = self.document("report.docx")
        notes = self.folder / "notes.txt"
        notes.write_text("not a document")

        app = desktop.App(self.root, [str(report), str(report), str(notes)])

        self.assertEqual(app.sources, [report])
        self.assertIn("Ignored 1 file", app.status.get())

    def test_convert_saves_into_the_chosen_folder_and_clears_the_list(self) -> None:
        report = self.document("report.docx")
        out = self.folder / "out"
        out.mkdir()
        app = desktop.App(self.root, [str(report)])
        app.output_dir = out
        app.destination.set(desktop.FOLDER)

        with patch("kerf.batch.convert_document", side_effect=fake_convert):
            app.convert()
            self.wait_until_idle(app)

        self.assertTrue((out / "report.pdf").exists())
        self.assertEqual(app.sources, [])
        self.assertEqual(app.status.get(), "Created report.pdf.")

    def test_declining_or_cancelling_replace_preserves_existing_pdf(self) -> None:
        report = self.document("report.docx")
        report.with_suffix(".pdf").write_bytes(b"old")
        app = desktop.App(self.root, [str(report)])

        with (
            patch("kerf.desktop.messagebox.askyesnocancel", return_value=False),
            patch("kerf.batch.convert_document") as convert,
        ):
            app.convert()
        convert.assert_not_called()
        self.assertEqual(report.with_suffix(".pdf").read_bytes(), b"old")
        self.assertEqual(app.status.get(), "Skipped 1 existing PDF.")

        with (
            patch("kerf.desktop.messagebox.askyesnocancel", return_value=None),
            patch("kerf.batch.convert_document") as convert,
        ):
            app.convert()
        convert.assert_not_called()
        self.assertEqual(app.sources, [report])

    def test_conversion_uses_pdf_identity_from_before_the_prompt(self) -> None:
        report = self.document("report.docx")
        output = report.with_suffix(".pdf")
        output.write_bytes(b"old")
        agreed = desktop.file_identity(output)
        app = desktop.App(self.root, [str(report)])

        def confirm(*args, **kwargs):
            output.write_bytes(b"new PDF")
            return True

        with (
            patch("kerf.desktop.messagebox.askyesnocancel", side_effect=confirm),
            patch("kerf.batch.convert_document") as convert,
        ):
            app.convert()
            self.wait_until_idle(app)

        self.assertEqual(convert.call_args.kwargs["replace_only"], agreed)

    def test_duplicate_outputs_in_folder_only_ask_replace_once(self) -> None:
        dir_a = self.folder / "a"
        dir_b = self.folder / "b"
        out = self.folder / "out"
        for folder in (dir_a, dir_b, out):
            folder.mkdir()
        doc_a = dir_a / "report.docx"
        doc_b = dir_b / "report.docx"
        doc_a.write_bytes(b"docx")
        doc_b.write_bytes(b"docx")
        (out / "report.pdf").write_bytes(b"old")
        app = desktop.App(self.root, [str(doc_a), str(doc_b)])
        app.output_dir = out
        app.destination.set(desktop.FOLDER)

        with (
            patch("kerf.desktop.messagebox.askyesnocancel", return_value=False) as question,
            patch("kerf.batch.convert_document") as convert,
        ):
            app.convert()

        question.assert_called_once()
        self.assertIn("report.pdf already exists", question.call_args.args[1])
        convert.assert_not_called()
        self.assertEqual(app.status.get(), "Skipped 1 existing PDF.")

    def test_convert_fails_once_when_libreoffice_is_missing(self) -> None:
        doc_a = self.document("a.docx")
        doc_b = self.document("b.docx")
        app = desktop.App(self.root, [str(doc_a), str(doc_b)])

        with (
            patch("kerf.desktop.find_soffice", return_value=None),
            patch("kerf.desktop.messagebox.showerror") as error,
            patch("kerf.batch.convert_document") as convert,
        ):
            app.convert()

        error.assert_called_once()
        self.assertIn("LibreOffice", error.call_args.args[1])
        convert.assert_not_called()

    def pdf(self, name: str, *widths: int) -> Path:
        from test_merge import write_pdf

        return write_pdf(self.folder / name, *(widths or (100,)))

    def wait_for_merge(self, app: desktop.App) -> None:
        deadline = time.monotonic() + 10
        while (app.busy or app.worker.is_alive()) and time.monotonic() < deadline:
            self.root.update()
            time.sleep(0.01)
        self.root.update()
        self.assertFalse(app.busy)

    def test_split_from_window(self):
        source = self.pdf("pages.pdf", 100, 200, 300)
        app = desktop.App(self.root)
        self.assertTrue(app.merge_tab_selected())
        app.notebook.select(1)
        with patch("kerf.desktop.filedialog.askopenfilename", return_value=str(source)):
            app.add_on_current_tab()
        self.assertIn("3 pages", app.split_name.get())
        app.ranges.set("1-2, 3")
        with patch("kerf.desktop.filedialog.askdirectory", return_value=str(self.folder)):
            app.run_current_tab()
            self.wait_until_idle(app)
        self.assertEqual(app.split_status.get(), "Created 2 PDFs.")
        self.assertEqual(len(PdfReader(self.folder / "pages - 001-002.pdf").pages), 2)

    def test_photo_order_and_save_from_window(self):
        from PIL import Image

        portrait, landscape = self.folder / "one.JPG", self.folder / "two.png"
        Image.new("RGB", (10, 20)).save(portrait)
        Image.new("RGB", (20, 10)).save(landscape)
        app = desktop.App(self.root, [str(portrait), str(landscape)])
        app.photo_list.tree.selection_set(str(landscape))
        app.move_photos(-1)
        output = self.folder / "album.pdf"
        with patch("kerf.desktop.filedialog.asksaveasfilename", return_value=str(output)):
            app.run_current_tab()
            self.wait_until_idle(app)
        first, second = PdfReader(output).pages
        self.assertGreater(first.mediabox.width, second.mediabox.width)
        self.assertEqual(app.photos, [])

        app.add_photos([str(portrait)])
        app.photo_list.tree.selection_set(str(portrait))
        app.remove_photos()
        self.assertEqual(app.photo_status.get(), desktop.PHOTO_HINT)

    def test_opened_pdfs_go_to_the_merge_tab(self) -> None:
        report = self.document("report.docx")
        first, second = self.pdf("first.pdf"), self.pdf("second.pdf")
        notes = self.folder / "notes.txt"
        notes.write_text("not a PDF")

        app = desktop.App(self.root, [str(first), str(report), str(second), str(first)])
        self.assertEqual(app.sources, [report])
        self.assertEqual(app.pdfs, [first, second])

        app.add_pdfs([str(notes)])
        self.assertEqual(app.pdfs, [first, second])
        self.assertIn("Ignored 1 file that is not a PDF", app.merge_status.get())

        self.clear_root()
        pdfs_only = desktop.App(self.root, [str(first), str(second), str(notes)])
        self.assertEqual(pdfs_only.sources, [])
        self.assertEqual(pdfs_only.pdfs, [first, second])
        self.assertTrue(pdfs_only.merge_tab_selected())

    def test_add_pdfs_shows_page_counts_and_rejects_unreadable_immediately(self) -> None:
        first = self.pdf("first.pdf", 100, 110)
        second = self.pdf("second.pdf", 200)
        broken = self.folder / "broken.pdf"
        broken.write_bytes(b"not a pdf")

        with (
            patch("kerf.desktop.messagebox.showerror") as error,
            self.assertLogs("pypdf", level="WARNING"),
        ):
            app = desktop.App(self.root, [str(first), str(broken), str(second)])

        self.assertEqual(app.pdfs, [first, second])
        self.assertEqual(app.pdf_pages, {first: 2, second: 1})
        self.assertEqual(str(app.merge_list.tree.item(str(first), "values")[1]), "2")
        self.assertEqual(str(app.merge_list.tree.item(str(second), "values")[1]), "1")
        self.assertIn("3 pages total", app.merge_status.get())
        error.assert_called_once()
        self.assertIn("broken.pdf", error.call_args.args[1])

    def test_move_keeps_the_selected_pdfs_together(self) -> None:
        a, b, c, d = (self.pdf(f"{name}.pdf") for name in "abcd")
        app = desktop.App(self.root, [str(a), str(b), str(c), str(d)])

        app.merge_list.tree.selection_set([str(c), str(d)])
        app.update_controls()
        self.assertFalse(app.merge_list.move_up_button.instate(["disabled"]))
        self.assertTrue(app.merge_list.move_down_button.instate(["disabled"]))
        app.move_selected_pdfs(-1)
        self.assertEqual(app.pdfs, [a, c, d, b])
        app.move_selected_pdfs(-1)
        self.assertTrue(app.merge_list.move_up_button.instate(["disabled"]))
        self.assertFalse(app.merge_list.move_down_button.instate(["disabled"]))
        app.move_selected_pdfs(-1)  # Already at the top: nothing moves.
        self.assertEqual(app.pdfs, [c, d, a, b])
        self.assertEqual(set(app.merge_list.tree.selection()), {str(c), str(d)})

        app.merge_list.tree.selection_set([str(c)])
        app.move_selected_pdfs(1)
        self.assertEqual(app.pdfs, [d, c, a, b])

    def test_merge_saves_the_pages_in_list_order(self) -> None:
        from test_merge import page_widths

        first, second = self.pdf("first.pdf", 100, 110), self.pdf("second.pdf", 200)
        output = self.folder / "joined.pdf"
        app = desktop.App(self.root, [str(second), str(first)])
        self.assertTrue(app.merge_tab_selected())
        self.assertFalse(app.merge_list.run_button.instate(["disabled"]))

        with patch("kerf.desktop.filedialog.asksaveasfilename", return_value=str(output)):
            app.run_current_tab()
            self.wait_for_merge(app)

        self.assertEqual(page_widths(output), [200, 100, 110])
        self.assertEqual(app.pdfs, [])
        self.assertEqual(app.merge_status.get(), "Created joined.pdf (3 pages).")

    def test_merge_refuses_to_save_over_one_of_its_pdfs(self) -> None:
        first, second = self.pdf("first.pdf"), self.pdf("second.pdf")
        original = first.read_bytes()
        app = desktop.App(self.root, [str(first), str(second)])

        with (
            patch("kerf.desktop.filedialog.asksaveasfilename", return_value=str(first)),
            patch("kerf.desktop.messagebox.showerror") as error,
            patch("kerf.desktop.merge_pdfs") as merge,
        ):
            app.merge()

        error.assert_called_once()
        merge.assert_not_called()
        self.assertEqual(first.read_bytes(), original)

    def test_merge_asks_before_replacing_a_pdf_the_dialog_did_not_confirm(self) -> None:
        first, second = self.pdf("first.pdf"), self.pdf("second.pdf")
        (self.folder / "joined.pdf").write_bytes(b"old")
        app = desktop.App(self.root, [str(first), str(second)])

        # The dialog returned a name without .pdf, so it asked about a different file.
        with (
            patch("kerf.desktop.filedialog.asksaveasfilename", return_value=str(self.folder / "joined")),
            patch("kerf.desktop.messagebox.askyesno", return_value=False) as question,
            patch("kerf.desktop.merge_pdfs") as merge,
        ):
            app.merge()

        question.assert_called_once()
        merge.assert_not_called()
        self.assertEqual((self.folder / "joined.pdf").read_bytes(), b"old")


@unittest.skipUnless("desktop" in globals(), "Tk module is unavailable")
class DesktopShutdownTests(unittest.TestCase):
    """Shutdown coordination needs no display: only the worker and Tk callbacks."""
    def app(self):
        app = desktop.App.__new__(desktop.App)
        app.root = Mock()
        app.status = Mock()
        app.merge_status = Mock()
        app.photo_status = Mock()
        app.split_status = Mock()
        app.worker = Mock()
        app.worker.is_alive.return_value = True
        app.cancel = threading.Event()
        app.closing = False
        app.busy = True
        app.active_task = "convert"
        return app

    def test_confirmed_quit_during_merge_updates_merge_status(self) -> None:
        app = self.app()
        app.active_task = "merge"
        with patch("kerf.desktop.messagebox.askokcancel", return_value=True):
            app.quit()
        self.assertTrue(app.cancel.is_set())
        self.assertTrue(app.closing)
        app.merge_status.set.assert_called_once_with("Stopping merge…")
        app.status.set.assert_not_called()

    def test_confirmed_quit_during_photos_and_split_updates_status(self) -> None:
        for task, attr in (("photos", "photo_status"), ("split", "split_status")):
            with self.subTest(task=task):
                app = self.app()
                app.active_task = task
                with patch("kerf.desktop.messagebox.askokcancel", return_value=True):
                    app.quit()
                self.assertTrue(app.cancel.is_set())
                self.assertTrue(app.closing)
                getattr(app, attr).set.assert_called_once_with("Stopping…")

    def test_confirmed_quit_cancels_then_waits_for_worker(self) -> None:
        app = self.app()
        with patch("kerf.desktop.messagebox.askokcancel", return_value=True) as question:
            app.quit()
            app.quit()
        self.assertEqual(question.call_count, 1)
        self.assertTrue(app.cancel.is_set())
        self.assertTrue(app.closing)
        app.root.destroy.assert_not_called()
        app.poll()
        app.root.after.assert_called_once_with(50, app.poll_shutdown)
        app.root.destroy.assert_not_called()
        app.worker.is_alive.return_value = False
        app.poll_shutdown()
        app.root.destroy.assert_called_once_with()

    def test_declined_or_idle_quit(self) -> None:
        app = self.app()
        with patch("kerf.desktop.messagebox.askokcancel", return_value=False):
            app.quit()
        self.assertFalse(app.cancel.is_set())
        self.assertFalse(app.closing)
        app.root.destroy.assert_not_called()

        app.busy = False
        with patch("kerf.desktop.messagebox.askokcancel") as question:
            app.quit()
        question.assert_not_called()
        app.root.destroy.assert_called_once_with()


@unittest.skipUnless("desktop" in globals(), "Tk module is unavailable")
class MergeConsentTests(unittest.TestCase):
    """Consent to replace a file covers only that file. Needs no display."""

    def setUp(self) -> None:
        from test_merge import write_pdf

        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.folder = Path(temp_dir.name).resolve()
        self.output = self.folder / "joined.pdf"
        self.app = desktop.App.__new__(desktop.App)
        self.app.root = Mock()
        self.app.merge_status = Mock()
        self.app.events = desktop.queue.Queue()
        self.app.busy = False
        self.app.active_task = None
        self.app.cancel = threading.Event()
        self.app.worker = None
        self.app.pdfs = [write_pdf(self.folder / "first.pdf", 100), write_pdf(self.folder / "second.pdf", 200)]
        self.app.set_busy = Mock()

    def merge(self, answer: bool = True) -> tuple:
        with (
            patch("kerf.desktop.filedialog.asksaveasfilename", return_value=str(self.output)) as dialog,
            patch("kerf.desktop.messagebox.askyesno", return_value=answer) as self.question,
        ):
            self.app.merge()
        # Kerf asks itself, so the dialog must not ask as well (Windows, Linux).
        self.assertIs(dialog.call_args.kwargs["confirmoverwrite"], False)
        if self.app.worker is None:
            return ()
        self.app.worker.join(10)
        return self.app.events.get_nowait()

    def test_a_file_that_appears_after_the_dialog_is_not_replaced(self) -> None:
        self.app.set_busy.side_effect = lambda busy: self.output.write_bytes(b"someone else's")

        event = self.merge()

        self.question.assert_not_called()
        self.assertEqual(event[0], "merge failed")
        self.assertIn("joined.pdf was created or changed", event[1])
        self.assertEqual(self.output.read_bytes(), b"someone else's")
        self.assertFalse([p for p in self.folder.iterdir() if p.name.startswith(".kerf_")])

    def test_a_file_that_changes_after_consent_is_kept(self) -> None:
        from test_merge import write_pdf

        self.output.write_bytes(b"old")

        def replace_file(busy: bool) -> None:
            # Another program saves a new file under the same name.
            write_pdf(self.folder / "other.pdf", 300).replace(self.output)

        self.app.set_busy.side_effect = replace_file
        event = self.merge()

        self.question.assert_called_once()
        self.assertEqual(event[0], "merge failed")
        self.assertEqual(PdfReader(self.output).pages[0].mediabox.width, 300)

    def test_confirmed_replacement_replaces_the_file(self) -> None:
        self.output.write_bytes(b"old")

        event = self.merge(answer=True)

        self.question.assert_called_once()
        self.assertIn("joined.pdf", self.question.call_args.args[1])
        self.assertEqual(event[0], "merged")
        self.assertEqual([int(p.mediabox.width) for p in PdfReader(self.output).pages], [100, 200])

    def test_declined_replacement_does_nothing(self) -> None:
        self.output.write_bytes(b"old")

        self.assertEqual(self.merge(answer=False), ())

        self.app.set_busy.assert_not_called()
        self.assertEqual(self.output.read_bytes(), b"old")

    def test_a_file_removed_after_consent_is_created_new(self) -> None:
        self.output.write_bytes(b"old")
        self.app.set_busy.side_effect = lambda busy: self.output.unlink()

        event = self.merge()

        self.assertEqual(event[0], "merged")
        self.assertEqual(len(PdfReader(self.output).pages), 2)

    def test_invalid_or_unreadable_destination_fails_before_replace_prompt(self) -> None:
        with self.subTest("hard link to source"):
            os.link(self.app.pdfs[0], self.output)
            with patch("kerf.desktop.messagebox.showerror") as error:
                self.assertEqual(self.merge(), ())
            self.question.assert_not_called()
            error.assert_called_once()
            self.assertIn("one of the PDFs being merged", error.call_args.args[1])
            self.output.unlink()

        with self.subTest("oserror checking output"):
            with (
                patch("kerf.desktop.validate_output_path", side_effect=PermissionError("denied")),
                patch("kerf.desktop.messagebox.showerror") as error,
            ):
                self.assertEqual(self.merge(), ())
            self.question.assert_not_called()
            self.assertEqual(error.call_args.args[0], "Could not check output file")

        with self.subTest("symlink"):
            target = self.folder / "other.pdf"
            target.write_bytes(b"target")
            try:
                self.output.symlink_to(target)
            except OSError as exc:
                if os.name == "nt":
                    self.skipTest(f"Windows user cannot create symlinks: {exc}")
                raise
            with patch("kerf.desktop.messagebox.showerror") as error:
                self.assertEqual(self.merge(), ())
            self.question.assert_not_called()
            self.assertIn("symbolic link", error.call_args.args[1])
            self.assertEqual(target.read_bytes(), b"target")

    def test_cancelled_merge_preserves_existing_pdf(self) -> None:
        self.output.write_bytes(b"old")
        self.app.set_busy.side_effect = lambda busy: None
        self.app.cancel.set()
        # Simulate cancellation triggered right after merge_work starts.
        with patch("kerf.desktop.merge_pdfs", side_effect=desktop.ConversionCancelled("cancelled")):
            event = self.merge(answer=True)

        self.assertEqual(event, ("merge cancelled",))
        self.assertEqual(self.output.read_bytes(), b"old")


@unittest.skipUnless("desktop" in globals(), "Tk module is unavailable")
class PhotoAndRoutingUiTests(unittest.TestCase):
    """Photo save validation, busy guards, and routing checks. Need no display."""

    def setUp(self) -> None:
        from PIL import Image

        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.folder = Path(temp_dir.name).resolve()
        self.photo = self.folder / "photo.JPG"
        Image.new("RGB", (10, 10), "red").save(self.photo)

        self.app = desktop.App.__new__(desktop.App)
        self.app.root = Mock()
        self.app.notebook = Mock()
        self.app.notebook.index.return_value = 0
        self.app.sources = []
        self.app.pdfs = []
        self.app.photos = [self.photo]
        self.app.split_source = None
        self.app.split_page_count = 0
        self.app.split_name = Mock()
        self.app.ranges = Mock()
        self.app.photo_status = Mock()
        self.app.split_status = Mock()
        self.app.split_reveal = Mock()
        self.app.photo_list = Mock()
        self.app.photo_list.output = None
        self.app.busy = False
        self.app.set_busy = Mock()
        self.app.refresh_photos = Mock()
        self.app.update_controls = Mock()
        self.app.start_tool = Mock()

    def test_create_pdf_declined_replacement_preserves_file_and_previous_output(self) -> None:
        existing = self.folder / "existing.pdf"
        existing.write_bytes(b"keep")
        previous = self.folder / "previous.pdf"
        self.app.photo_list.output = previous

        with (
            patch("kerf.desktop.filedialog.asksaveasfilename", return_value=str(existing)),
            patch("kerf.desktop.messagebox.askyesno", return_value=False) as question,
        ):
            self.app.create_pdf()

        question.assert_called_once()
        self.assertIn("existing.pdf", question.call_args.args[1])
        self.app.start_tool.assert_not_called()
        self.assertEqual(self.app.photo_list.output, previous)
        self.assertEqual(existing.read_bytes(), b"keep")

    def test_create_pdf_confirmed_replacement_passes_replace_only(self) -> None:
        existing = self.folder / "existing.pdf"
        existing.write_bytes(b"keep")
        agreed = desktop.file_identity(existing)

        with (
            patch("kerf.desktop.filedialog.asksaveasfilename", return_value=str(existing)),
            patch("kerf.desktop.messagebox.askyesno", return_value=True) as question,
        ):
            self.app.create_pdf()

        question.assert_called_once()
        self.app.start_tool.assert_called_once()
        kwargs = self.app.start_tool.call_args.kwargs
        self.assertIs(kwargs["overwrite"], True)
        self.assertEqual(kwargs["replace_only"], agreed)
        self.assertEqual(kwargs["output"], existing)

    def test_create_pdf_rejects_symlink_before_prompt(self) -> None:
        target = self.folder / "target.pdf"
        target.write_bytes(b"target")
        link = self.folder / "link.pdf"
        try:
            link.symlink_to(target)
        except OSError as exc:
            if os.name == "nt":
                self.skipTest(f"Windows user cannot create symlinks: {exc}")
            raise

        with (
            patch("kerf.desktop.filedialog.asksaveasfilename", return_value=str(link)),
            patch("kerf.desktop.messagebox.askyesno") as question,
            patch("kerf.desktop.messagebox.showerror") as error,
        ):
            self.app.create_pdf()

        question.assert_not_called()
        error.assert_called_once()
        self.assertIn("symbolic link", error.call_args.args[1])
        self.app.start_tool.assert_not_called()

    def test_split_rejects_empty_pdf_and_invalid_ranges_before_folder_dialog(self) -> None:
        from pypdf import PdfWriter

        empty = self.folder / "empty.pdf"
        with empty.open("wb") as handle:
            PdfWriter().write(handle)
        with patch("kerf.desktop.messagebox.showerror") as error:
            self.app.set_split_source(empty)
        error.assert_called_once()
        self.assertIn("no pages", error.call_args.args[1])
        self.assertIsNone(self.app.split_source)

        self.app.split_source = self.folder / "pages.pdf"
        self.app.split_page_count = 3
        self.app.ranges.get.return_value = "3-1"
        with (
            patch("kerf.desktop.filedialog.askdirectory") as dialog,
            patch("kerf.desktop.messagebox.showerror") as error,
        ):
            self.app.split()
        dialog.assert_not_called()
        error.assert_called_once()
        self.assertEqual(error.call_args.args[0], "Invalid page ranges")
        self.app.start_tool.assert_not_called()

    def test_finish_tool_updates_photo_output_only_on_success(self) -> None:
        previous = self.folder / "previous.pdf"
        new_output = self.folder / "album.pdf"
        self.app.photo_list.output = previous

        with patch("kerf.desktop.messagebox.showerror") as error:
            self.app.finish_tool("photos", None, new_output, "boom")
        self.assertEqual(error.call_args.args[0], "Could not create PDF")
        self.assertEqual(self.app.photo_list.output, previous)

        self.app.finish_tool("photos", 1, new_output, None)
        self.assertEqual(self.app.photo_list.output, new_output)
        self.app.photo_list.reveal_button.grid.assert_called_once_with()

    def test_add_photos_is_ignored_while_busy(self) -> None:
        self.app.photos = []
        self.app.busy = True
        self.app.add_photos([str(self.photo)])
        self.assertEqual(self.app.photos, [])
        self.app.refresh_photos.assert_not_called()

    def test_open_files_does_not_switch_tabs_for_missing_photos_or_pdfs(self) -> None:
        self.app.photos = []
        self.app.pdfs = []
        self.app.add_pdfs = Mock()
        self.app.open_files([str(self.folder / "missing.jpg"), str(self.folder / "missing.pdf")])
        self.app.notebook.select.assert_not_called()

    def test_choose_photos_includes_uppercase_extensions_on_linux(self) -> None:
        with (
            patch("kerf.desktop.sys.platform", "linux"),
            patch("kerf.desktop.filedialog.askopenfilenames", return_value=()) as dialog,
        ):
            self.app.choose_photos()
        filetypes = dialog.call_args.kwargs["filetypes"]
        self.assertIn("*.JPG", filetypes[0][1])
        self.assertIn("*.jpg", filetypes[0][1])
        self.assertEqual(dialog.call_args.kwargs["initialdir"], self.photo.parent)


@unittest.skipUnless("desktop" in globals(), "requires Tk module")
class DesktopEntryTests(unittest.TestCase):
    def test_convert_check_mode_does_not_open_a_window(self) -> None:
        with (
            patch("sys.argv", ["Kerf", "--check-convert", "report.docx", "report.pdf", "--overwrite"]),
            patch("kerf.conversion.convert_document", return_value=Path("report.pdf")) as convert,
            patch("kerf.desktop.tk.Tk") as window,
        ):
            self.assertEqual(desktop.main(), 0)
        window.assert_not_called()
        convert.assert_called_once_with("report.docx", "report.pdf", overwrite=True)

        with (
            patch("sys.argv", ["Kerf", "--check-convert", "report.docx", "report.pdf"]),
            patch("kerf.conversion.convert_document", side_effect=FileExistsError("exists")),
            patch("kerf.desktop.tk.Tk") as window,
            redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(desktop.main(), 1)
        window.assert_not_called()

    def test_merge_check_mode_merges_without_replacing(self) -> None:
        from test_merge import write_pdf

        with tempfile.TemporaryDirectory() as temp_dir:
            folder = Path(temp_dir)
            pdfs = [str(write_pdf(folder / name, width)) for name, width in (("a.pdf", 100), ("b.pdf", 200))]
            output = folder / "joined.pdf"
            with patch("kerf.desktop.tk.Tk") as window:
                with patch("sys.argv", ["Kerf", "--check-merge", str(output), *pdfs]):
                    self.assertEqual(desktop.main(), 0)
                self.assertEqual([page.mediabox.width for page in PdfReader(output).pages], [100, 200])

                output.write_bytes(b"old")
                with (
                    patch("sys.argv", ["Kerf", "--check-merge", str(output), *pdfs]),
                    redirect_stderr(io.StringIO()),
                ):
                    self.assertEqual(desktop.main(), 1)
            window.assert_not_called()
            self.assertEqual(output.read_bytes(), b"old")

    def test_photos_check_mode_creates_and_refuses_to_replace(self) -> None:
        from PIL import Image

        with tempfile.TemporaryDirectory() as temp_dir:
            folder = Path(temp_dir)
            photo = folder / "photo.jpg"
            Image.new("RGB", (10, 10), "red").save(photo)
            output = folder / "album.pdf"
            with patch("kerf.desktop.tk.Tk") as window:
                with patch("sys.argv", ["Kerf", "--check-photos", str(output), str(photo)]):
                    self.assertEqual(desktop.main(), 0)
                self.assertEqual(len(PdfReader(output).pages), 1)

                output.write_bytes(b"old")
                stderr = io.StringIO()
                with (
                    patch("sys.argv", ["Kerf", "--check-photos", str(output), str(photo)]),
                    redirect_stderr(stderr),
                ):
                    self.assertEqual(desktop.main(), 1)
                self.assertTrue(stderr.getvalue().strip())
            window.assert_not_called()
            self.assertEqual(output.read_bytes(), b"old")

    def test_split_check_mode_splits_and_refuses_to_replace(self) -> None:
        from test_merge import write_pdf

        with tempfile.TemporaryDirectory() as temp_dir:
            folder = Path(temp_dir)
            source = write_pdf(folder / "doc.pdf", 100, 200)
            parts = folder / "parts"
            parts.mkdir()
            with patch("kerf.desktop.tk.Tk") as window:
                with patch("sys.argv", ["Kerf", "--check-split", str(source), str(parts)]):
                    self.assertEqual(desktop.main(), 0)
                first = parts / "doc - 001.pdf"
                self.assertEqual(len(PdfReader(first).pages), 1)

                first.write_bytes(b"old")
                stderr = io.StringIO()
                with (
                    patch("sys.argv", ["Kerf", "--check-split", str(source), str(parts)]),
                    redirect_stderr(stderr),
                ):
                    self.assertEqual(desktop.main(), 1)
                self.assertTrue(stderr.getvalue().strip())
            window.assert_not_called()
            self.assertEqual(first.read_bytes(), b"old")


if __name__ == "__main__":
    unittest.main()
