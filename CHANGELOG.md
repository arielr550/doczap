# Changelog

## 0.4.0

- Rename DocZap to Kerf and introduce the cut-paper icon. The Mac installer migrates existing DocZap installations.
- Open on Merge PDFs. Split a PDF into pages or ranges and combine photos in a custom order. DOCX conversion remains available.
- Package Pillow for offline image handling and check all four workflows in the Mac and Windows builds.

## 0.3.0

- Merge PDFs: support AES-128 and AES-256 PDFs that only restrict printing or editing (no opening password), and bundle notices for `cryptography`, `cffi`, and `pycparser`.
- Merge PDFs: show each PDF's page count and total pages, validate unreadable or password-protected PDFs immediately when added, cancel cleanly when quitting mid-merge, and accept PDFs dropped on the macOS Dock icon or opened via Finder's "Open With".
- Merge PDFs: fix layer preservation for PDFs with indirect layer metadata, `null` layer entries, or empty alternative configuration lists.
- Desktop and batch fixes: validate merge output paths before asking to replace, deduplicate batch replace prompts and detect case-insensitive filename collisions on macOS and Windows, fail once clearly when LibreOffice is missing, and disable `Move Up`/`Move Down` at list boundaries.
- Harden LibreOffice's managed profile using XML updates and disable automatic update checks.
- Remove the user-facing command-line interface to focus DocZap on the desktop app.

## 0.2.2

- Batch conversion keeps an existing PDF if it changes after you approve replacing it.
- Update the PDF parser to pypdf 7.1.1 and the Windows renderer to LibreOffice 26.2.7.3.
- Remove Pillow from the packaged apps and include third-party license notices.
- Verify real conversions and merges from the macOS and Windows release archives.
- Simplify download, installation, and privacy guidance in the README.

## 0.2.1

- Merge PDFs: replace an existing PDF only after you agree to replace that exact
  file. A PDF that appears or changes while merging is kept and reported.
- Merge PDFs: keep hidden layers hidden. PDFs whose layers cannot be combined
  faithfully are reported by name, and nothing is written.

## 0.2.0

- Merge two or more PDFs into one, in a chosen order, on the new **Merge PDFs** tab.

## 0.1.1

- Preserve PDFs created by another conversion instead of replacing them without consent.
- Save PDFs atomically, including authorized replacements on Windows and external drives.
- Reject output symlinks, directories, and aliases of the source document.
- Preserve or restore the previous macOS app when an installer update fails.
- Stop LibreOffice and its child processes on timeout, cancellation, or application quit.
- Wait for conversion cleanup before closing the desktop window.
- Support `--convert` in the desktop executables for conversion without a window.
- Verify real conversions through packaged apps and macOS updates from v0.1.0 in CI.

## 0.1.0

- First release for Apple silicon macOS and Windows x64.
