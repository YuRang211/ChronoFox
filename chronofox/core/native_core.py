"""In-process bridge to the optional, versioned Rust computation library."""

from __future__ import annotations

import ctypes
import json
import logging
import re
import sys
import unicodedata
import weakref
from datetime import datetime
from functools import cache
from typing import Any

from chronofox.core.app_constants import NATIVE_CORE_DLL

_log = logging.getLogger(__name__)
_QUICK_INPUT_EXTENDED = re.compile(r"[^\x00-\x7f가-힣]")
_PYTHON_CASE_VARIANTS = frozenset("İıſK")


def _encode(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


class NativeError(RuntimeError):
    """The Rust library could not complete the operation."""


class NativeBackend:
    def __init__(self, library: ctypes.CDLL) -> None:
        self.library = library
        library.cf_core_version.argtypes = []
        library.cf_core_version.restype = ctypes.c_uint32
        if library.cf_core_version() != 1:
            raise NativeError("incompatible Rust core ABI")

        for name, arguments, result in (
            ("cf_calendar", [ctypes.c_char_p], ctypes.c_void_p),
            ("cf_search_build", [ctypes.c_char_p], ctypes.c_void_p),
            ("cf_search_find", [ctypes.c_void_p, ctypes.c_char_p], ctypes.c_void_p),
            ("cf_search_free", [ctypes.c_void_p], None),
            ("cf_result_free", [ctypes.c_void_p], None),
        ):
            function = getattr(library, name)
            function.argtypes, function.restype = arguments, result
        self._quick_input = getattr(library, "cf_quick_input", None)
        if self._quick_input is not None:
            self._quick_input.argtypes = [ctypes.c_char_p]
            self._quick_input.restype = ctypes.c_void_p

    def read_result(self, pointer: int | None) -> Any:
        if not pointer:
            raise NativeError("Rust core rejected the request")
        try:
            return json.loads(ctypes.string_at(pointer))
        finally:
            self.library.cf_result_free(pointer)

    def calendar(self, days: list[int], plans: list[tuple], include_lanes: bool) -> list:
        return self.read_result(self.library.cf_calendar(_encode((days, plans, include_lanes))))

    def quick_input(self, text: str, now: datetime) -> list | None:
        if self._quick_input is None:
            return None
        classes: dict[str, int] = {}
        for character in set(_QUICK_INPUT_EXTENDED.findall(text)):
            if character in _PYTHON_CASE_VARIANTS or "\ud800" <= character <= "\udfff":
                return None
            # Match the host Python regex's \d, \w and \s using its Unicode version.
            if character.isdecimal():
                classes[character] = unicodedata.decimal(character)
            elif character.isalnum():
                classes[character] = 10
            elif character.isspace():
                classes[character] = 11
        clock = (now.toordinal(), now.year, now.hour * 60 + now.minute)
        return self.read_result(self._quick_input(_encode((text, classes, clock))))


class NativeSearch:
    def __init__(self, native: NativeBackend, fields: list[tuple[str, ...]]) -> None:
        self.native = native
        self.pointer = native.library.cf_search_build(_encode(fields))
        if not self.pointer:
            raise NativeError("Rust core could not create the search index")
        self._free = weakref.finalize(self, native.library.cf_search_free, self.pointer)

    def find(self, query: str) -> list[int]:
        return self.native.read_result(self.native.library.cf_search_find(self.pointer, _encode(query)))


@cache
def backend() -> NativeBackend | None:
    if sys.platform != "win32" or not NATIVE_CORE_DLL.is_file():
        return None
    try:
        return NativeBackend(ctypes.CDLL(str(NATIVE_CORE_DLL)))
    except (AttributeError, NativeError, OSError):
        _log.exception("Could not load ChronoFox Rust core")
        return None
