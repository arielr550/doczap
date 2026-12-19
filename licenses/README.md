# Third-party notices

`scripts/build_app.py` copies these into each packaged app's `Licenses` folder,
together with Kerf's own license and those of pypdf, Pillow, cryptography, cffi,
pycparser, and PyInstaller, which it takes from the installed packages.

- `python/`: CPython and the libraries built into uv-managed Python (OpenSSL,
  SQLite, Tcl, zlib and others), taken by `scripts/update_python_notices.py`
  from the python-build-standalone release in `python/SOURCE.txt`. The macOS
  build copies this folder directly; the Windows build copies official Python
  Software Foundation `LICENSE.txt` (including the Windows Microsoft
  Distributable Code terms) from the installed Python and supplements it with
  the `expat`, `liblzma`, `mpdecimal`, and `zlib-ng` notices from here. Both
  builds refuse any other Python version, so refresh these when changing it.
- `Tk.txt`: Tk's `license.terms`, from https://github.com/tcltk/tk.

The Windows app also bundles LibreOffice with its own `LICENSE.html` and
`NOTICE`, and `Licenses/LibreOffice-source.txt` points to the source code of
that exact build.
