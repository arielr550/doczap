"""Local PDF tools and Word conversion."""

from __future__ import annotations

import queue
import sys
import threading
import tkinter as tk
import webbrowser
from collections.abc import Iterable
from pathlib import Path
from tkinter import filedialog, font, messagebox, ttk

from kerf import system
from kerf.batch import Job, Result, format_summary, output_key, plan_jobs, plural, run_jobs
from kerf.converters.libreoffice import find_soffice
from kerf.merge import merge_pdfs, pdf_page_count
from kerf.photos import IMAGE_EXTENSIONS, photos_to_pdf
from kerf.split import parse_page_ranges, split_pdf
from kerf.process import ConversionCancelled
from kerf.utils.file_ops import SUPPORTED_INPUTS, FileIdentity, file_identity, validate_output_path

LOGO_PATH = Path(__file__).parent / "assets" / "logo.png"
LIBREOFFICE_DOWNLOAD_URL = "https://www.libreoffice.org/download/download-libreoffice/"
WORD_FILE_TYPES = [("Word documents", " ".join(f"*{suffix}" for suffix in sorted(SUPPORTED_INPUTS)))]
PDF_FILE_TYPES = [("PDF documents", "*.pdf")]
EMPTY_HINT = "Add the Word documents you want to turn into PDFs."
MERGE_HINT = "Add the PDFs to merge. Their pages follow the list order, top to bottom."
PHOTO_HINT = "Each photo becomes one page, in list order."
BESIDE, FOLDER = "beside", "folder"


def display_folder(folder: Path) -> str:
    """Show a folder the way people read it, with ~ for the home folder on macOS and Linux."""
    if sys.platform != "win32":
        try:
            return str(Path("~") / folder.relative_to(Path.home()))
        except ValueError:
            pass
    return str(folder)


def enable(widget: ttk.Widget, enabled: bool) -> None:
    widget.state(["!disabled"] if enabled else ["disabled"])


class OrderedList:
    """Shared file order and save controls for merging PDFs and collecting photos."""

    def __init__(self, page, heading_font, *, photos, choose, remove, move, run, status, update):
        self.output: Path | None = None
        kind = "Photos" if photos else "PDFs"
        page.columnconfigure(0, weight=1)
        page.rowconfigure(1, weight=1)
        ttk.Label(page, text=f"{kind}, in order", font=heading_font).grid(row=0, column=0, sticky="w")
        list_frame = ttk.Frame(page)
        list_frame.grid(row=1, column=0, sticky="nsew", pady=(6, 8))
        list_frame.columnconfigure(0, weight=1)
        list_frame.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(
            list_frame, columns=("name", "pages", "folder"), show="headings", height=6, selectmode="extended"
        )
        self.tree.heading("name", text="Name", anchor="w")
        self.tree.heading("pages", text="Page" if photos else "Pages", anchor="e")
        self.tree.heading("folder", text="Folder", anchor="w")
        self.tree.column("name", width=190, anchor="w")
        self.tree.column("pages", width=60, anchor="e", stretch=False)
        self.tree.column("folder", width=230, anchor="w")
        self.tree.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(list_frame, orient="vertical", command=self.tree.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.bind("<<TreeviewSelect>>", lambda event: update())
        self.tree.bind("<Delete>", lambda event: remove())
        self.tree.bind("<BackSpace>", lambda event: remove())

        buttons = ttk.Frame(page)
        buttons.grid(row=2, column=0, sticky="w")
        self.add_button = ttk.Button(buttons, text=f"Add {kind}…", command=choose)
        self.add_button.grid(row=0, column=0)
        self.remove_button = ttk.Button(buttons, text="Remove", command=remove)
        self.remove_button.grid(row=0, column=1, padx=(8, 0))
        self.move_up_button = ttk.Button(buttons, text="Move Up", command=lambda: move(-1))
        self.move_up_button.grid(row=0, column=2, padx=(8, 0))
        self.move_down_button = ttk.Button(
            buttons, text="Move Down", command=lambda: move(1)
        )
        self.move_down_button.grid(row=0, column=3, padx=(8, 0))

        ttk.Separator(page).grid(row=3, column=0, sticky="ew", pady=16)
        footer = ttk.Frame(page)
        footer.grid(row=4, column=0, sticky="ew")
        footer.columnconfigure(0, weight=1)
        ttk.Label(footer, textvariable=status, wraplength=260).grid(row=0, column=0, sticky="w")
        self.reveal_button = ttk.Button(
            footer, text=f"Show in {system.file_manager_name()}", command=self.reveal
        )
        self.reveal_button.grid(row=0, column=1, padx=(8, 0))
        self.reveal_button.grid_remove()
        self.run_button = ttk.Button(footer, text="Create PDF" if photos else "Merge PDFs", command=run)
        self.run_button.grid(row=0, column=2, padx=(8, 0))

    def reveal(self) -> None:
        if self.output is not None:
            system.reveal(self.output)

    def update(self, paths: list[Path], idle: bool, minimum: int) -> None:
        selected = self.tree.selection()
        enable(self.add_button, idle)
        enable(self.remove_button, idle and bool(selected))
        enable(self.move_up_button, idle and bool(selected) and str(paths[0]) not in selected)
        enable(self.move_down_button, idle and bool(selected) and str(paths[-1]) not in selected)
        ready = idle and len(paths) >= minimum
        enable(self.run_button, ready)
        self.run_button.configure(default="active" if ready else "normal")

    def move(self, paths: list[Path], step: int, refresh) -> None:
        selected = self.tree.selection()
        positions = [i for i, path in enumerate(paths) if str(path) in selected]
        if not positions or positions[0] + step < 0 or positions[-1] + step >= len(paths):
            return
        for i in positions if step < 0 else reversed(positions):
            paths[i], paths[i + step] = paths[i + step], paths[i]
        refresh()
        self.tree.selection_set(selected)
        self.tree.see(selected[0])


class App:
    def __init__(self, root: tk.Tk, files: Iterable[str] = ()) -> None:
        self.root = root
        self.sources: list[Path] = []
        self.output_dir: Path | None = None
        self.destination = tk.StringVar(value=BESIDE)
        self.folder_label = tk.StringVar(value="No folder chosen")
        self.status = tk.StringVar(value=EMPTY_HINT)
        self.pdfs: list[Path] = []
        self.pdf_pages: dict[Path, int] = {}
        self.merge_status = tk.StringVar(value=MERGE_HINT)
        self.photos: list[Path] = []
        self.split_source: Path | None = None
        self.split_page_count = 0
        self.split_name = tk.StringVar(value="Choose a PDF to see its page count.")
        self.ranges = tk.StringVar()
        self.split_status = tk.StringVar(value="Save the new PDFs in a folder of your choice.")
        self.photo_status = tk.StringVar(value=PHOTO_HINT)
        self.events: queue.Queue[tuple] = queue.Queue()
        self.busy = False
        self.active_task: str | None = None
        self.closing = False
        self.cancel = threading.Event()
        self.worker: threading.Thread | None = None
        self.started = 0
        self.last_output: Path | None = None

        self.build()
        self.open_files(files)

    # Layout

    def build(self) -> None:
        root = self.root
        root.title("Kerf")
        root.minsize(560, 520)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(0, weight=1)
        root.protocol("WM_DELETE_WINDOW", self.quit)

        base = font.nametofont("TkDefaultFont").actual()
        self.title_font = font.Font(root, family=base["family"], size=abs(base["size"]) + 9, weight="bold")
        self.heading_font = font.Font(root, family=base["family"], size=abs(base["size"]), weight="bold")

        window = ttk.Frame(root, padding=20)
        window.grid(sticky="nsew")
        window.columnconfigure(0, weight=1)
        window.rowconfigure(1, weight=1)

        header = ttk.Frame(window)
        header.grid(row=0, column=0, sticky="w", pady=(0, 16))
        self.logo = tk.PhotoImage(file=str(LOGO_PATH))
        ttk.Label(header, image=self.logo).grid(row=0, column=0, rowspan=2, padx=(0, 12))
        ttk.Label(header, text="Kerf", font=self.title_font).grid(row=0, column=1, sticky="sw")
        ttk.Label(
            header, text="Work with PDFs offline. Your files stay on this computer."
        ).grid(row=1, column=1, sticky="nw")
        if sys.platform != "darwin":
            # macOS takes the Dock icon from the app bundle; elsewhere Tk shows its own.
            root.iconphoto(True, self.logo)

        self.notebook = ttk.Notebook(window)
        self.notebook.grid(row=1, column=0, sticky="nsew")
        self.tools = {}
        for title, build, choose, run in (
            ("Merge PDFs", self.build_merge, self.choose_pdfs, self.merge),
            ("Split PDF", self.build_split, self.choose_split, self.split),
            ("Photos to PDF", self.build_photos, self.choose_photos, self.create_pdf),
            ("DOCX to PDF", self.build_convert, self.choose_files, self.convert),
        ):
            page = ttk.Frame(self.notebook, padding=16)
            self.notebook.add(page, text=title)
            self.tools[str(page)] = (choose, run)
            build(page)

        modifier = "Command" if sys.platform == "darwin" else "Control"
        root.bind(f"<{modifier}-o>", lambda event: self.add_on_current_tab())
        root.bind("<Return>", lambda event: self.run_current_tab())
        if sys.platform == "darwin":
            # Documents dropped on the Dock icon or opened with "Open With".
            root.createcommand("::tk::mac::OpenDocument", lambda *paths: self.open_files(paths))
            root.createcommand("::tk::mac::Quit", self.quit)

        self.refresh_list()
        self.refresh_merge_list()

    def merge_tab_selected(self) -> bool:
        return self.notebook.index("current") == 0

    def add_on_current_tab(self) -> None:
        choose, _ = self.tools[self.notebook.select()]
        choose()

    def run_current_tab(self) -> None:
        _, run = self.tools[self.notebook.select()]
        run()

    def open_files(self, files: Iterable[str]) -> None:
        """Route files opened from the command line or Dock by file type."""
        if self.busy:
            return
        pdfs, photos, documents = [], [], []
        for name in files:
            suffix = Path(name).suffix.lower()
            if suffix == ".pdf":
                pdfs.append(name)
            elif suffix in IMAGE_EXTENSIONS:
                photos.append(name)
            else:
                documents.append(name)
        if documents:
            self.add_files(documents)
            if self.sources:
                self.notebook.select(3)
        if photos:
            self.add_photos(photos)
            if self.photos:
                self.notebook.select(2)
        if pdfs:
            if len(pdfs) == 1 and self.notebook.index("current") == 1:
                self.set_split_source(Path(pdfs[0]))
            else:
                self.add_pdfs(pdfs)
                if self.pdfs:
                    self.notebook.select(0)

    def build_convert(self, page: ttk.Frame) -> None:
        heading_font = self.heading_font
        page.columnconfigure(0, weight=1)
        row = 0
        self.libreoffice_notice = ttk.Frame(page)
        self.libreoffice_notice.grid(row=row, column=0, sticky="ew", pady=(0, 16))
        self.libreoffice_notice.columnconfigure(0, weight=1)
        ttk.Label(
            self.libreoffice_notice,
            text="LibreOffice is not installed. Kerf uses it to lay out your documents.",
            wraplength=380,
        ).grid(row=0, column=0, sticky="w")
        ttk.Button(
            self.libreoffice_notice,
            text="Download LibreOffice",
            command=lambda: webbrowser.open(LIBREOFFICE_DOWNLOAD_URL),
        ).grid(row=0, column=1, padx=(12, 0))
        if find_soffice() is not None:
            self.libreoffice_notice.grid_remove()
        row += 1

        ttk.Label(page, text="Documents", font=heading_font).grid(row=row, column=0, sticky="w")
        list_frame = ttk.Frame(page)
        list_frame.grid(row=row + 1, column=0, sticky="nsew", pady=(6, 8))
        page.rowconfigure(row + 1, weight=1)
        list_frame.columnconfigure(0, weight=1)
        list_frame.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(
            list_frame, columns=("name", "folder"), show="headings", height=6, selectmode="extended"
        )
        self.tree.heading("name", text="Name", anchor="w")
        self.tree.heading("folder", text="Folder", anchor="w")
        self.tree.column("name", width=200, anchor="w")
        self.tree.column("folder", width=280, anchor="w")
        self.tree.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(list_frame, orient="vertical", command=self.tree.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.bind("<<TreeviewSelect>>", lambda event: self.update_controls())
        self.tree.bind("<Delete>", lambda event: self.remove_selected())
        self.tree.bind("<BackSpace>", lambda event: self.remove_selected())

        list_buttons = ttk.Frame(page)
        list_buttons.grid(row=row + 2, column=0, sticky="w", pady=(0, 16))
        self.add_button = ttk.Button(list_buttons, text="Add Documents…", command=self.choose_files)
        self.add_button.grid(row=0, column=0)
        self.remove_button = ttk.Button(list_buttons, text="Remove", command=self.remove_selected)
        self.remove_button.grid(row=0, column=1, padx=(8, 0))

        ttk.Label(page, text="Save PDFs", font=heading_font).grid(row=row + 3, column=0, sticky="w")
        self.beside_option = ttk.Radiobutton(
            page,
            text="Next to each document",
            variable=self.destination,
            value=BESIDE,
            command=self.update_controls,
        )
        self.beside_option.grid(row=row + 4, column=0, sticky="w", pady=(6, 2))
        folder_row = ttk.Frame(page)
        folder_row.grid(row=row + 5, column=0, sticky="ew")
        folder_row.columnconfigure(1, weight=1)
        self.folder_option = ttk.Radiobutton(
            folder_row,
            text="In this folder:",
            variable=self.destination,
            value=FOLDER,
            command=self.folder_option_selected,
        )
        self.folder_option.grid(row=0, column=0, sticky="w")
        self.folder_entry = ttk.Entry(folder_row, textvariable=self.folder_label, state="readonly")
        self.folder_entry.grid(row=0, column=1, sticky="ew", padx=8)
        self.choose_folder_button = ttk.Button(folder_row, text="Choose…", command=self.choose_folder)
        self.choose_folder_button.grid(row=0, column=2)

        ttk.Separator(page).grid(row=row + 6, column=0, sticky="ew", pady=16)
        footer = ttk.Frame(page)
        footer.grid(row=row + 7, column=0, sticky="ew")
        footer.columnconfigure(0, weight=1)
        self.progress = ttk.Progressbar(footer, mode="determinate")
        self.progress.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, 8))
        self.progress.grid_remove()
        ttk.Label(footer, textvariable=self.status, wraplength=300).grid(row=1, column=0, sticky="w")
        self.reveal_button = ttk.Button(
            footer, text=f"Show in {system.file_manager_name()}", command=self.reveal
        )
        self.reveal_button.grid(row=1, column=1, padx=(8, 0))
        self.reveal_button.grid_remove()
        self.convert_button = ttk.Button(
            footer, text="Convert to PDF", command=self.convert, default="active"
        )
        self.convert_button.grid(row=1, column=2, padx=(8, 0))

    def build_merge(self, page: ttk.Frame) -> None:
        self.merge_list = OrderedList(
            page, self.heading_font, photos=False, choose=self.choose_pdfs,
            remove=self.remove_selected_pdfs, move=self.move_selected_pdfs,
            run=self.merge, status=self.merge_status, update=self.update_controls,
        )

    def build_photos(self, page: ttk.Frame) -> None:
        self.photo_list = OrderedList(
            page, self.heading_font, photos=True, choose=self.choose_photos,
            remove=self.remove_photos, move=self.move_photos,
            run=self.create_pdf, status=self.photo_status, update=self.update_controls,
        )

    def build_split(self, page: ttk.Frame) -> None:
        page.columnconfigure(0, weight=1)
        page.rowconfigure(5, weight=1)
        ttk.Label(page, text="Source PDF", font=self.heading_font).grid(row=0, column=0, sticky="w")
        self.split_choose = ttk.Button(page, text="Choose PDF…", command=self.choose_split)
        self.split_choose.grid(row=1, column=1, sticky="e")
        ttk.Label(page, textvariable=self.split_name, wraplength=350).grid(row=1, column=0, sticky="w")
        ttk.Label(page, text="Page ranges (optional)", font=self.heading_font).grid(
            row=2, column=0, sticky="w", pady=(24, 6)
        )
        self.range_entry = ttk.Entry(page, textvariable=self.ranges)
        self.range_entry.grid(row=3, column=0, columnspan=2, sticky="ew")
        ttk.Label(
            page, text="Leave blank for one PDF per page.\nEnter 1-3, 4, 5-7 to save three separate PDFs.",
            justify="left",
        ).grid(row=4, column=0, columnspan=2, sticky="w", pady=8)
        ttk.Separator(page).grid(row=6, column=0, columnspan=2, sticky="ew", pady=16)
        footer = ttk.Frame(page)
        footer.grid(row=7, column=0, columnspan=2, sticky="ew")
        footer.columnconfigure(0, weight=1)
        ttk.Label(footer, textvariable=self.split_status, wraplength=260).grid(row=0, column=0, sticky="w")
        self.split_reveal = ttk.Button(footer, text=f"Show in {system.file_manager_name()}")
        self.split_reveal.grid(row=0, column=1, padx=8)
        self.split_reveal.grid_remove()
        self.split_button = ttk.Button(footer, text="Split PDF…", command=self.split)
        self.split_button.grid(row=0, column=2)

    def choose_split(self) -> None:
        if self.busy:
            return
        initial = self.split_source.parent if self.split_source else Path.home()
        name = filedialog.askopenfilename(
            parent=self.root, title="Choose PDF", initialdir=initial, filetypes=PDF_FILE_TYPES
        )
        if name:
            self.set_split_source(Path(name))

    def set_split_source(self, path: Path) -> None:
        try:
            path = path.expanduser().resolve()
            count = pdf_page_count(path)
        except (ValueError, OSError) as exc:
            messagebox.showerror("Cannot open PDF", str(exc), parent=self.root)
            return
        if count == 0:
            messagebox.showerror("Cannot split PDF", "This PDF has no pages to split.", parent=self.root)
            return
        self.split_source = path
        self.split_page_count = count
        self.split_name.set(f"{path.name} ({plural(count, 'page')})")
        self.ranges.set("")
        self.split_reveal.grid_remove()
        self.split_status.set("Existing files will be kept.")
        self.update_controls()

    def split(self) -> None:
        if self.busy or self.split_source is None:
            return
        try:
            parse_page_ranges(self.ranges.get(), self.split_page_count)
        except ValueError as exc:
            messagebox.showerror("Invalid page ranges", str(exc), parent=self.root)
            return
        folder = filedialog.askdirectory(
            parent=self.root, title="Save split PDFs in", initialdir=self.split_source.parent, mustexist=True
        )
        if folder:
            self.split_status.set("Splitting PDF…")
            self.start_tool("split", split_pdf, self.split_source, Path(folder), self.ranges.get())

    def choose_photos(self) -> None:
        if self.busy:
            return
        extensions = (
            IMAGE_EXTENSIONS
            if sys.platform in ("darwin", "win32")
            else tuple(variant for ext in IMAGE_EXTENSIONS for variant in (ext, ext.upper()))
        )
        patterns = " ".join(f"*{ext}" for ext in extensions)
        initial = self.photos[-1].parent if self.photos else Path.home()
        files = filedialog.askopenfilenames(
            parent=self.root, title="Add photos", initialdir=initial, filetypes=[("Images", patterns)]
        )
        if files:
            self.add_photos(files)

    def add_photos(self, files: Iterable[str]) -> None:
        if self.busy:
            return
        for name in files:
            path = Path(name).expanduser().resolve()
            if path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS and path not in self.photos:
                self.photos.append(path)
        self.refresh_photos()

    def refresh_photos(self) -> None:
        tree = self.photo_list.tree
        tree.delete(*tree.get_children())
        for page, path in enumerate(self.photos, 1):
            tree.insert("", "end", iid=str(path), values=(path.name, page, display_folder(path.parent)))
        if self.photos:
            self.photo_status.set(f"{plural(len(self.photos), 'photo')} · One page per photo")
        else:
            self.photo_status.set(PHOTO_HINT)
        self.photo_list.reveal_button.grid_remove()
        self.update_controls()

    def remove_photos(self) -> None:
        if not self.busy:
            selected = set(self.photo_list.tree.selection())
            self.photos = [path for path in self.photos if str(path) not in selected]
            self.refresh_photos()

    def move_photos(self, step: int) -> None:
        if not self.busy:
            self.photo_list.move(self.photos, step, self.refresh_photos)
            self.update_controls()

    def create_pdf(self) -> None:
        if self.busy or not self.photos:
            return
        name = filedialog.asksaveasfilename(
            parent=self.root, title="Save photos as PDF", initialdir=self.photos[0].parent,
            initialfile=f"{self.photos[0].stem} photos.pdf", defaultextension=".pdf",
            filetypes=PDF_FILE_TYPES, confirmoverwrite=False,
        )
        if not name:
            return
        try:
            output = Path(name)
            if output.suffix.lower() != ".pdf":
                output = output.with_name(f"{output.name}.pdf")
            output = output.parent.resolve() / output.name
            validate_output_path(output, overwrite=True)
            # Consent covers only the file the user was asked about. A file that
            # appears later is never replaced, and one that changes is kept.
            existing = file_identity(output)
        except ValueError as exc:
            messagebox.showerror("Cannot save here", str(exc), parent=self.root)
            return
        except OSError as exc:
            messagebox.showerror("Could not check output file", str(exc), parent=self.root)
            return
        if existing is not None and not messagebox.askyesno(
            "Replace existing PDF?",
            f"{output.name} already exists.",
            detail=f"It is in {display_folder(output.parent)}. Replace it?",
            icon=messagebox.WARNING,
            default=messagebox.NO,
            parent=self.root,
        ):
            return
        self.photo_status.set("Creating PDF…")
        self.start_tool(
            "photos",
            photos_to_pdf,
            list(self.photos),
            output,
            output=output,
            overwrite=existing is not None,
            replace_only=existing,
        )

    def start_tool(self, task, operation, *args, output: Path | None = None, **kwargs) -> None:
        def work():
            try:
                result = operation(*args, cancel=self.cancel, **kwargs)
            except FileExistsError as exc:
                if task == "photos" and output is not None:
                    message = (
                        f"{output.name} was created or changed while Kerf was creating the PDF, "
                        "so it was left as it is. Create the PDF again to choose what to do."
                    )
                else:
                    message = str(exc)
                self.events.put(("tool result", task, None, output, message))
            except Exception as exc:
                self.events.put(("tool result", task, None, output, str(exc)))
            else:
                self.events.put(("tool result", task, result, output, None))

        self.set_busy(True)
        self.active_task = task
        self.cancel.clear()
        self.worker = threading.Thread(target=work)
        self.worker.start()
        self.root.after(100, self.poll)

    def finish_tool(self, task, result, output, error) -> None:
        self.set_busy(False)
        if error is not None:
            status = self.photo_status if task == "photos" else self.split_status
            status.set("Check the files and try again.")
            title = "Could not create PDF" if task == "photos" else "Could not split PDF"
            messagebox.showerror(title, error, parent=self.root)
        elif task == "photos":
            self.photos.clear()
            self.refresh_photos()
            self.photo_status.set(f"Created {plural(result, 'page')} in one PDF.")
            self.photo_list.output = output
            self.photo_list.reveal_button.grid()
        else:
            self.split_status.set(f"Created {plural(len(result), 'PDF')}.")
            self.split_reveal.configure(command=lambda: system.reveal(result[0]))
            self.split_reveal.grid()

    # Documents

    def choose_files(self) -> None:
        if self.busy:
            return
        initial = self.sources[-1].parent if self.sources else Path.home()
        files = filedialog.askopenfilenames(
            parent=self.root,
            title="Add Word documents",
            initialdir=initial,
            filetypes=WORD_FILE_TYPES,
        )
        self.add_files(files)

    def add_files(self, files: Iterable[str]) -> None:
        if self.busy:
            return
        added = ignored = 0
        for name in files:
            path = Path(name).expanduser().resolve()
            if path.suffix.lower() not in SUPPORTED_INPUTS or not path.is_file():
                ignored += 1
            elif path not in self.sources:
                self.sources.append(path)
                added += 1
        self.refresh_list()
        if ignored:
            kind = "is not a Word document" if ignored == 1 else "are not Word documents"
            self.status.set(f"Ignored {plural(ignored, 'file')} that {kind}.")
        elif added:
            self.status.set("")

    def remove_selected(self) -> None:
        if self.busy:
            return
        selected = {Path(item) for item in self.tree.selection()}
        self.sources = [path for path in self.sources if path not in selected]
        self.refresh_list()
        if not self.sources:
            self.status.set(EMPTY_HINT)

    def refresh_list(self) -> None:
        self.tree.delete(*self.tree.get_children())
        for path in self.sources:
            self.tree.insert("", "end", iid=str(path), values=(path.name, display_folder(path.parent)))
        self.update_controls()

    # Destination

    def folder_option_selected(self) -> None:
        if self.output_dir is None:
            self.choose_folder()
        self.update_controls()

    def choose_folder(self) -> None:
        folder = filedialog.askdirectory(
            parent=self.root,
            title="Save PDFs in",
            initialdir=self.output_dir or Path.home(),
            mustexist=True,
        )
        if folder:
            self.output_dir = Path(folder).resolve()
            self.folder_label.set(display_folder(self.output_dir))
            self.destination.set(FOLDER)
        elif self.output_dir is None:
            self.destination.set(BESIDE)
        self.update_controls()

    def chosen_output_dir(self) -> Path | None:
        return self.output_dir if self.destination.get() == FOLDER else None

    # Conversion

    def convert(self) -> None:
        if self.busy or not self.sources:
            return
        if find_soffice() is None:
            self.libreoffice_notice.grid()
            messagebox.showerror(
                "LibreOffice not found",
                "Install LibreOffice to convert Word documents to PDF. Merge, Split, and Photos do not need it.",
                parent=self.root,
            )
            return
        self.libreoffice_notice.grid_remove()
        output_dir = self.chosen_output_dir()
        if output_dir is not None and not output_dir.is_dir():
            messagebox.showerror(
                "Folder not found",
                f"{output_dir} no longer exists. Choose another folder.",
                parent=self.root,
            )
            return

        jobs = plan_jobs(self.sources, output_dir)
        try:
            for job in jobs:
                job.replace_only = file_identity(job.output)
        except OSError as exc:
            messagebox.showerror("Could not check output files", str(exc), parent=self.root)
            return
        seen_outputs: set[str] = set()
        existing: list[Job] = []
        for job in jobs:
            key = output_key(job.output)
            if job.replace_only is not None and key not in seen_outputs:
                seen_outputs.add(key)
                existing.append(job)
        skipped = 0
        if existing:
            replace = self.ask_replace(existing)
            if replace is None:
                return
            if not replace:
                jobs = [job for job in jobs if job.replace_only is None]
                skipped = len(existing)
        if not jobs:
            self.status.set(format_summary(Result(), skipped))
            return

        self.set_busy(True)
        self.active_task = "convert"
        self.progress.grid()
        self.started = 0
        self.progress.configure(maximum=len(jobs), value=0)
        self.cancel.clear()
        self.worker = threading.Thread(target=self.work, args=(jobs, skipped))
        self.worker.start()
        self.root.after(100, self.poll)

    def ask_replace(self, existing: list[Job]) -> bool | None:
        """Ask once for all existing PDFs. None means the user cancelled."""
        if len(existing) == 1:
            job = existing[0]
            message = f"{job.output.name} already exists."
            detail = f"It is in {display_folder(job.output.parent)}. Replace it?"
        else:
            names = "\n".join(job.output.name for job in existing[:8])
            more = f"\n…and {len(existing) - 8} more" if len(existing) > 8 else ""
            message = f"{len(existing)} PDFs already exist."
            detail = f"{names}{more}\n\nReplace them? Choose No to skip these documents."
        return messagebox.askyesnocancel(
            "Replace existing PDFs?",
            message,
            detail=detail,
            icon=messagebox.WARNING,
            default=messagebox.NO,
            parent=self.root,
        )

    def work(self, jobs: list[Job], skipped: int) -> None:
        # Runs on a background thread, so it only talks to the window through the queue.
        result = run_jobs(
            jobs, on_start=lambda job: self.events.put(("start", job)), cancel=self.cancel
        )
        self.events.put(("done", result, skipped))

    def poll(self) -> None:
        if self.closing:
            self.poll_shutdown()
            return
        while True:
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                break
            if event[0] == "start":
                self.progress.configure(value=self.started)
                self.started += 1
                total = int(self.progress["maximum"])
                self.status.set(f"Converting {event[1].source.name} ({self.started} of {total})…")
            elif event[0] == "done":
                self.finish(event[1], event[2])
                return
            elif event[0] == "tool result":
                self.finish_tool(*event[1:])
                return
            else:
                self.finish_merge(event)
                return
        self.root.after(100, self.poll)

    def finish(self, result: Result, skipped: int) -> None:
        self.set_busy(False)
        # Converted documents leave the list; failed and skipped ones stay to try again.
        done = {job.source for job in result.converted}
        self.sources = [path for path in self.sources if path not in done]
        self.refresh_list()
        self.status.set(format_summary(result, skipped))
        if result.converted:
            self.last_output = result.converted[-1].output
            self.reveal_button.grid()
        if result.errors:
            messagebox.showerror(
                "Some documents were not converted",
                "\n\n".join(result.errors),
                parent=self.root,
            )

    def reveal(self) -> None:
        if self.last_output is not None:
            system.reveal(self.last_output)

    # Merging

    def choose_pdfs(self) -> None:
        if self.busy:
            return
        initial = self.pdfs[-1].parent if self.pdfs else Path.home()
        files = filedialog.askopenfilenames(
            parent=self.root, title="Add PDFs", initialdir=initial, filetypes=PDF_FILE_TYPES
        )
        self.add_pdfs(files)

    def add_pdfs(self, files: Iterable[str]) -> None:
        if self.busy:
            return
        added = ignored = 0
        unreadable: list[str] = []
        for name in files:
            path = Path(name).expanduser().resolve()
            if path.suffix.lower() != ".pdf" or not path.is_file():
                ignored += 1
            elif path not in self.pdfs:
                try:
                    pages = pdf_page_count(path)
                except ValueError as exc:
                    unreadable.append(str(exc))
                    continue
                self.pdfs.append(path)
                self.pdf_pages[path] = pages
                added += 1
        self.refresh_merge_list()
        if unreadable:
            self.merge_status.set(self.merge_hint())
            messagebox.showerror(
                "Some PDFs could not be added",
                "\n\n".join(unreadable),
                parent=self.root,
            )
        elif ignored:
            kind = "is not a PDF" if ignored == 1 else "are not PDFs"
            self.merge_status.set(f"Ignored {plural(ignored, 'file')} that {kind}.")
        elif added:
            self.merge_status.set(self.merge_hint())

    def merge_hint(self) -> str:
        if not self.pdfs:
            return MERGE_HINT
        total = sum(self.pdf_pages.get(path, 0) for path in self.pdfs)
        if len(self.pdfs) == 1:
            return f"1 PDF ({plural(total, 'page')}). Add at least one more PDF."
        return f"{len(self.pdfs)} PDFs ({plural(total, 'page')} total)."

    def remove_selected_pdfs(self) -> None:
        if self.busy:
            return
        selected = {Path(item) for item in self.merge_list.tree.selection()}
        self.pdfs = [path for path in self.pdfs if path not in selected]
        for path in selected:
            self.pdf_pages.pop(path, None)
        self.refresh_merge_list()
        self.merge_status.set(self.merge_hint())

    def move_selected_pdfs(self, step: int) -> None:
        if not self.busy:
            self.merge_list.move(self.pdfs, step, self.refresh_merge_list)
            self.update_controls()

    def refresh_merge_list(self) -> None:
        self.merge_list.tree.delete(*self.merge_list.tree.get_children())
        for path in self.pdfs:
            pages = self.pdf_pages.get(path)
            self.merge_list.tree.insert(
                "",
                "end",
                iid=str(path),
                values=(path.name, "" if pages is None else str(pages), display_folder(path.parent)),
            )
        self.update_controls()

    def merge(self) -> None:
        if self.busy or len(self.pdfs) < 2:
            return
        first = self.pdfs[0]
        name = filedialog.asksaveasfilename(
            parent=self.root,
            title="Save merged PDF as",
            initialdir=first.parent,
            initialfile=f"{first.stem} merged.pdf",
            defaultextension=".pdf",
            filetypes=PDF_FILE_TYPES,
            # Kerf asks below, about the exact file it will write. Windows and
            # Linux honour this; macOS ignores it and its panel always asks too.
            confirmoverwrite=False,
        )
        if not name:
            return
        try:
            output = Path(name)
            if output.suffix.lower() != ".pdf":
                output = output.with_name(f"{output.name}.pdf")
            output = output.parent.resolve() / output.name
            for source in self.pdfs:
                validate_output_path(output, overwrite=True, input_path=source)
            # Consent covers only the file the user was asked about. A file that
            # appears later is never replaced, and one that changes is kept.
            existing = file_identity(output)
        except ValueError as exc:
            if "source document" in str(exc):
                messagebox.showerror(
                    "Choose another name",
                    f"{output.name} is one of the PDFs being merged. Save the merged PDF under another name.",
                    parent=self.root,
                )
            else:
                messagebox.showerror("Cannot save here", str(exc), parent=self.root)
            return
        except OSError as exc:
            messagebox.showerror("Could not check output file", str(exc), parent=self.root)
            return
        if existing is not None and not messagebox.askyesno(
            "Replace existing PDF?",
            f"{output.name} already exists.",
            detail=f"It is in {display_folder(output.parent)}. Replace it?",
            icon=messagebox.WARNING,
            default=messagebox.NO,
            parent=self.root,
        ):
            return

        self.set_busy(True)
        self.active_task = "merge"
        self.cancel.clear()
        self.merge_status.set(f"Merging {plural(len(self.pdfs), 'PDF')}…")
        self.worker = threading.Thread(target=self.merge_work, args=(list(self.pdfs), output, existing))
        self.worker.start()
        self.root.after(100, self.poll)

    def merge_work(self, pdfs: list[Path], output: Path, replace: FileIdentity | None) -> None:
        # Runs on a background thread, so it only talks to the window through the queue.
        try:
            pages = merge_pdfs(
                pdfs, output, overwrite=replace is not None, replace_only=replace, cancel=self.cancel
            )
        except ConversionCancelled:
            self.events.put(("merge cancelled",))
        except FileExistsError:
            message = (
                f"{output.name} was created or changed while Kerf was merging, so it was "
                "left as it is. Merge again to choose what to do."
            )
            self.events.put(("merge failed", message))
        except Exception as exc:
            self.events.put(("merge failed", str(exc)))
        else:
            self.events.put(("merged", output, pages))

    def finish_merge(self, event: tuple) -> None:
        self.set_busy(False)
        if event[0] == "merged":
            output, pages = event[1], event[2]
            self.pdfs = []
            self.pdf_pages.clear()
            self.refresh_merge_list()
            self.merge_status.set(f"Created {output.name} ({plural(pages, 'page')}).")
            self.merge_list.output = output
            self.merge_list.reveal_button.grid()
        elif event[0] == "merge cancelled":
            self.merge_status.set("Merge cancelled.")
        else:
            self.merge_status.set("The PDFs were not merged.")
            messagebox.showerror("The PDFs were not merged", event[1], parent=self.root)

    # Window state

    def set_busy(self, busy: bool) -> None:
        self.busy = busy
        if busy:
            self.reveal_button.grid_remove()
            self.merge_list.reveal_button.grid_remove()
            self.photo_list.reveal_button.grid_remove()
            self.split_reveal.grid_remove()
            self.root.configure(cursor="watch")
        else:
            self.active_task = None
            self.progress.grid_remove()
            self.root.configure(cursor="")
        self.update_controls()

    def update_controls(self) -> None:
        idle = not self.busy
        has_selection = bool(self.tree.selection())
        enable(self.add_button, idle)
        enable(self.remove_button, idle and has_selection)
        enable(self.beside_option, idle)
        enable(self.folder_option, idle)
        enable(self.choose_folder_button, idle)
        can_convert = idle and bool(self.sources)
        enable(self.convert_button, can_convert)
        # On macOS a default button stays blue even when disabled.
        self.convert_button.configure(default="active" if can_convert else "normal")

        self.merge_list.update(self.pdfs, idle, 2)
        self.photo_list.update(self.photos, idle, 1)
        enable(self.split_choose, idle)
        enable(self.range_entry, idle)
        can_split = idle and self.split_source is not None
        enable(self.split_button, can_split)
        self.split_button.configure(default="active" if can_split else "normal")

    def poll_shutdown(self) -> None:
        # Tk stays responsive until the worker has stopped the renderer and
        # released the profile lock. Never destroy Tk while it is still working.
        if self.worker is not None and self.worker.is_alive():
            self.root.after(50, self.poll_shutdown)
        else:
            self.root.destroy()

    def quit(self) -> None:
        if self.closing:
            return
        if self.busy and not messagebox.askokcancel(
            "Quit Kerf?",
            "Kerf is still working on your files. Quit anyway?",
            icon=messagebox.WARNING,
            parent=self.root,
        ):
            return
        if self.busy:
            self.closing = True
            self.cancel.set()
            if self.active_task == "merge":
                self.merge_status.set("Stopping merge…")
            elif self.active_task == "photos":
                self.photo_status.set("Stopping…")
            elif self.active_task == "split":
                self.split_status.set("Stopping…")
            else:
                self.status.set("Stopping conversion…")
            # The existing poll callback takes over shutdown.
            return
        self.root.destroy()


def main() -> int:
    # CI exercises each workflow in the frozen app without opening a window.
    if sys.argv[1:2] == ["--check-convert"] and len(sys.argv) in (4, 5):
        from kerf.conversion import convert_document

        overwrite = sys.argv[4:5] == ["--overwrite"]
        if len(sys.argv) == 5 and not overwrite:
            return 1
        try:
            convert_document(sys.argv[2], sys.argv[3], overwrite=overwrite)
        except Exception as exc:
            print(exc, file=sys.stderr)
            return 1
        return 0
    if sys.argv[1:2] == ["--check-merge"] and len(sys.argv) >= 5:
        from kerf.merge import merge_pdfs

        try:
            merge_pdfs(sys.argv[3:], sys.argv[2])
        except Exception as exc:
            print(exc, file=sys.stderr)
            return 1
        return 0
    if sys.argv[1:2] == ["--check-photos"] and len(sys.argv) >= 4:
        try:
            photos_to_pdf(sys.argv[3:], sys.argv[2])
        except Exception as exc:
            print(exc, file=sys.stderr)
            return 1
        return 0
    if sys.argv[1:2] == ["--check-split"] and len(sys.argv) == 4:
        try:
            split_pdf(sys.argv[2], sys.argv[3])
        except Exception as exc:
            print(exc, file=sys.stderr)
            return 1
        return 0
    # macOS passes a -psn_ process serial number when an app is opened from Finder.
    files = [arg for arg in sys.argv[1:] if not arg.startswith("-psn_")]
    system.enable_high_dpi()
    root = tk.Tk()
    App(root, files)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
