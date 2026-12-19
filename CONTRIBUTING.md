# Working with Kerf

## Run from source

Install [uv](https://docs.astral.sh/uv/) and the latest
[LibreOffice](https://www.libreoffice.org/download/download-libreoffice/) for
DOCX conversion. From a clone, install the locked dependencies, then open
Kerf (use uv-managed Python on macOS to get Tk).

```sh
uv sync --locked
uv run --managed-python --offline python -m kerf
```

## Develop and test

```sh
uv run --offline python -m unittest discover -s tests
```

LibreOffice and a working Tk display are needed for integration and desktop tests,
respectively.

Use synthetic fixtures. Keep personal documents, `.env` files, and credentials out
of commits and public issue reports; `.gitignore` excludes DOCX, PDF, and `.env`
files to help.

## Build the desktop app

On macOS, build with the following command.

```sh
uv run --managed-python --python 3.14.10 --group build python scripts/build_app.py
```

On Windows, install the matching 64-bit official Python release from
[python.org](https://www.python.org/downloads/windows/) (so bundled Python
binaries carry trusted Authenticode signatures), download the official
LibreOffice x64 MSI, and pass its path.

```powershell
uv run --no-managed-python --python 3.14.10 --group build python scripts/build_app.py --libreoffice-msi LibreOffice.msi
```

Build with the Python version in `licenses/python/SOURCE.txt`; the build refuses
others because the bundled notices describe that Python (and on Windows it also
refuses unsigned Python builds). To change it, run
`scripts/update_python_notices.py` and update `.github/workflows/tests.yml`.
Windows CI uses the full python.org x64 ZIP for its signed Tcl/Tk DLLs.
Update its SHA-256 in `.github/actions/windows-python/action.yml` as well.

Both builds write archives to `dist/`, with third-party notices in each app's
`Licenses` folder. CI checks the notices, the macOS signature, the Windows
Python Authenticode signatures, and all four workflows through each packaged
app. The Windows tests use the bundled LibreOffice. Pull requests test Python 3.10
on Linux and 3.14.10 on Linux, macOS and Windows. CI keeps the app archives
for seven days. Pushes to main run only the Linux tests on 3.14.10.
Changes limited to top-level Markdown files skip these checks.

## Release

Update the version in `pyproject.toml` and regenerate the lockfile. After merging,
tag the release commit with the matching version, such as `v0.2.2`, and push that
tag. CI validates the tag before running the full test matrix and checking
macOS installation and update recovery. After publishing both archives to
GitHub Releases, CI downloads them and compares their SHA-256 checksums
with the tested archives.
