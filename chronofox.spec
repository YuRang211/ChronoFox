# -*- mode: python ; coding: utf-8 -*-
"""ChronoFox PyInstaller build spec.

Reproducible onedir build config per planning/specs/release-v1.md P1-P3
(S3 packaging alpha). Committing this spec (rather than relying on ad-hoc
`pyinstaller` CLI flags) is the point: `python -m PyInstaller chronofox.spec`
must always reproduce the same build.

Build:
    python -m PyInstaller chronofox.spec

Output:
    dist/ChronoFox/ChronoFox.exe (+ _internal/ support files)
"""

import ctypes
import subprocess
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

APP_NAME = "ChronoFox"
ENTRY_SCRIPT = "desktop_note_calendar.py"
ICON_PATH = "chronofox/assets/fox_calendar_icon.png"
VERSION_FILE = "version_info.txt"

# `holidays.country_holidays()` resolves country modules dynamically via
# importlib (see holidays/registry.py), which PyInstaller's static import
# scan cannot see. Pull in every submodule so KR (and any other country a
# user's locale maps to) is available in the frozen build (P2: bundle
# holidays for full feature parity).
hiddenimports = collect_submodules("holidays")

# holidays also ships gettext .mo translation catalogs under
# holidays/locale/**/LC_MESSAGES/*.mo (package *data*, not importable code),
# needed for `country_holidays(..., language="ko")`. collect_submodules()
# above does not pull these in — confirmed by a sandboxed smoke test that
# failed with `FileNotFoundError: No translation file found for domain: 'KR'`
# until this was added.
holidays_datas = collect_data_files("holidays")


def is_host_tool_binary(entry):
    """Return whether PyInstaller found a DLL inside Codex's tool runtime."""
    source = str(entry[1]).replace("\\", "/").lower()
    return "/.cache/codex-runtimes/" in source

native_binaries = []
if sys.platform == "win32":
    root = Path(SPECPATH).resolve()
    manifest = root / "chronofox" / "native" / "core" / "Cargo.toml"
    target = root / "out" / "native-core"
    subprocess.run(
        ["cargo", "build", "--release", "--locked", "--manifest-path", str(manifest),
         "--target-dir", str(target)],
        cwd=root,
        check=True,
    )
    native_dll = target / "release" / "chronofox_core.dll"
    # A Rust/Python target mismatch must fail the build instead of silently shipping the fallback.
    ctypes.CDLL(str(native_dll))
    native_binaries.append((str(native_dll), "chronofox/native"))

a = Analysis(
    [ENTRY_SCRIPT],
    pathex=[],
    binaries=native_binaries,
    datas=[
        ("chronofox/assets", "chronofox/assets"),
        ("chronofox/locales", "chronofox/locales"),
        *holidays_datas,
    ],
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
# Codex adds Poppler/libheif tools to PATH for document work. Their ICU and
# CRT/OpenSSL DLLs are not ChronoFox dependencies; collecting them can shadow
# Windows/Qt libraries and make the frozen app fail before logging starts.
a.binaries = [entry for entry in a.binaries if not is_host_tool_binary(entry)]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=APP_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=ICON_PATH,
    version=VERSION_FILE,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name=APP_NAME,
)
