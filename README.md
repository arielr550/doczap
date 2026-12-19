# Kerf

Merge and split PDFs or turn photos into a single PDF, right on your computer.
No uploads, accounts, or telemetry. Merge and Split copy pages directly, so
there’s no wait for rendering and text stays selectable.

- **Merge PDFs** — Add two or more PDFs and arrange them in order.
- **Split PDF** — Leave ranges blank for one file per page, or enter
  `1-3, 4, 5-7` for three files. Only the pages you list are included.
- **Photos to PDF** — Arrange JPEG, PNG, WebP, BMP, GIF, or TIFF files.
  Each becomes one page. For multi-frame images, only the first frame is used.
- **DOCX to PDF** — Convert Word documents individually or in batches.

## Get Kerf

[Mac · Apple silicon](https://github.com/arielr550/kerf/releases/latest/download/Kerf-macos-arm64.zip)
— Unzip and move Kerf to Applications. Only Word conversion needs
[LibreOffice](https://www.libreoffice.org/download/download-libreoffice/).

[Windows · x64](https://github.com/arielr550/kerf/releases/latest/download/Kerf-windows-x64.zip)
— Extract the entire archive and open `Kerf.exe`. LibreOffice is included.

The Mac app isn’t notarized and the Windows app lacks a publisher signature.
If you trust the download, use **System Settings → Privacy & Security → Open Anyway**
on macOS or **More info → Run anyway** on Windows.

## Quick update on Mac

Quit Kerf (or DocZap if you’re upgrading), then run this in Terminal on an Apple silicon Mac.

```sh
curl -fsSL https://raw.githubusercontent.com/arielr550/kerf/main/install.sh | sh
```

The [installer](install.sh) updates the app in `/Applications` or, if that
folder isn’t writable, in `~/Applications`.

## Before sharing

Unlock password-protected PDFs first. Split and Photos always require new
filenames. Merge and DOCX conversion ask before replacing files. PDFs can
retain hidden layers, annotations, and metadata, including JPEG location data.

[Build and test](CONTRIBUTING.md) · [Report an issue](https://github.com/arielr550/kerf/issues) · [MIT license](LICENSE)
