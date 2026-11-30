ZipOpener Portable Distribution
===============================

Usage:
1. Extract this entire folder to a writable directory on your PC.
2. Run ZipOpener.exe (no Python or Qt installation required).

Data & Settings Location:
- When the application folder is writable, ZipOpener stores settings,
  session history, and logs inside a `data/` subfolder beside ZipOpener.exe.
- If the application folder is read-only, ZipOpener automatically falls back
  to your user profile (%LOCALAPPDATA%\ZipOpener) so history is never lost.
- You can verify the active data directory in the Settings page.

Notes:
- Session Pause/Resume uses session-level controls and temporary .part files;
  unfinished members restart if interrupted.
- See licenses/THIRD_PARTY_NOTICES.txt for bundled library notices.
