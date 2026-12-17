# ZipOpener

ZipOpener is a Windows and cross-platform desktop application for browsing remote ZIP archives and downloading only the files you select using HTTP byte-range requests.

Instead of downloading a multi-gigabyte archive just to extract a few files, ZipOpener reads the archive's Central Directory first, lets you inspect the folder tree, and fetches only the required byte ranges.

## Features

- **Remote Archive Explorer**: Inspect remote `.zip` contents (including Zip64 archives) before downloading.
- **Selective Byte-Range Extraction**: Download individual files or folders without fetching the full archive.
- **Smart Request Batching**: Automatically groups nearby small files into coalesced HTTP Range requests while streaming large files concurrently across worker threads.
- **Resumable Sessions & Link Renewal**: Pause and resume active download sessions, or attach an updated signed URL from the History tab to continue an interrupted extraction while reusing verified files on disk.
- **Compression Support**: Supports Store, Deflate, BZip2, LZMA, and Zstandard (`zstd`) compressed entries.
- **Safety Checks**: Blocks path traversal attempts, encrypted entries, CRC32 mismatches, and entries exceeding configured size or compression-ratio limits.
- **Configurable Desktop UI**: Built with PySide6 (Qt 6), featuring Explorer, Downloads, History, Diagnostics, and Settings views with customizable themes, presets, and keyboard shortcuts (`F1` for help).

## Quick Start (Prebuilt Windows Release)

1. Go to the [Releases](https://github.com/rahulll1123/OnlineZipExtractor/releases) page and download `ZipOpener-Windows-x64-Portable.zip`.
2. Extract the archive to a writable folder on your PC.
3. Run `ZipOpener.exe` (no Python or Qt installation required).

## Running from Source

### Requirements

- Python 3.11 or newer
- Dependencies listed in `pyproject.toml`:
  - `PySide6 >= 6.8`
  - `requests >= 2.31`
  - `zstandard >= 0.23`
  - `remotezip >= 0.12`

### Setup and Launch

```powershell
git clone https://github.com/rahulll1123/OnlineZipExtractor.git
cd OnlineZipExtractor
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install PySide6 requests zstandard remotezip
python ZipOpener.py
```

### Running Tests

```powershell
pip install pytest
python -m pytest -v tests/
```

## Building a Portable Windows Executable

The repository includes `build.bat`, which runs the test suite and packages the application using `pyside6-deploy` and Nuitka:

```powershell
pip install nuitka
.\build.bat
```

Options:
- `.\build.bat --skip-tests` to skip running `pytest` before building.
- `.\build.bat --onefile` to produce a single `dist\ZipOpener.exe` instead of the default standalone portable folder and ZIP (`dist\ZipOpener-Windows-x64-Portable.zip`).

## Data & Settings Storage

- When the application folder is writable, ZipOpener stores settings, session history, and logs in a `data/` folder next to the executable or project root.
- If the folder is read-only, it automatically falls back to your user profile directory (for example, `%LOCALAPPDATA%\ZipOpener` on Windows).

## Built with Antigravity / AI

For clarity and transparency: this project was designed, implemented, and packaged with the assistance of **Antigravity** (AI-assisted development environment).

## Third-Party Licenses

Bundled library notices are listed in [licenses/THIRD_PARTY_NOTICES.txt](licenses/THIRD_PARTY_NOTICES.txt).
