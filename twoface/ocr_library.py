"""Tesseract kept loaded in this process, for the upload sandbox.

pytesseract starts the `tesseract` program once per picture. Of the 39 ms of CPU that one of
our small crops costs, 38 are the program starting and loading its language model. On a
laptop nobody notices. On the free plan we deploy on one start took about 1.6 s, and an
invoice needs 23 of them. Here the same library that the program is made of is loaded once,
through ctypes, so there is no new package, and it gives the same readings
(tests/engine/test_ocr_library.py).

Off until `load` is called, and only the sandbox's child calls it (sandbox.child_main): a
crash inside the library ends the process it runs in, and there that costs one upload.
Everywhere else, and wherever the library cannot be loaded, the program is used.
"""

from __future__ import annotations

import ctypes
import logging
import time
from ctypes import c_char_p, c_int, c_void_p
from typing import Any, Optional

from PIL import Image

log = logging.getLogger(__name__)
# Debian's name (the image, CI), then Homebrew's on Apple silicon and on Intel.
NAMES = ("libtesseract.so.5", "/opt/homebrew/lib/libtesseract.5.dylib", "/usr/local/lib/libtesseract.5.dylib")
_FUNCTIONS = {  # from Tesseract's capi.h: name -> (result, arguments)
    "TessBaseAPICreate": (c_void_p, []),
    "TessBaseAPIInit3": (c_int, [c_void_p, c_char_p, c_char_p]),
    "TessBaseAPISetVariable": (c_int, [c_void_p, c_char_p, c_char_p]),
    "TessBaseAPISetPageSegMode": (None, [c_void_p, c_int]),
    "TessBaseAPISetImage": (None, [c_void_p, c_char_p, c_int, c_int, c_int, c_int]),
    "TessBaseAPIRecognize": (c_int, [c_void_p, c_void_p]),
    "TessBaseAPIGetTsvText": (c_void_p, [c_void_p, c_int]),
    "TessBaseAPIClear": (None, [c_void_p]),
    "TessDeleteText": (None, [c_void_p]),
    "TessMonitorCreate": (c_void_p, []),
    "TessMonitorSetDeadlineMSecs": (None, [c_void_p, c_int]),
    "TessMonitorDelete": (None, [c_void_p]),
    "TessVersion": (c_char_p, []),
}
_library: Any = None
_api: Optional[int] = None  # the loaded engine; None while the program is used


def load() -> bool:
    """Load the library and the English model. False if this machine has no such library."""
    global _library, _api
    if _api is not None:
        return True
    for name in NAMES:
        try:
            library = ctypes.CDLL(name)
            for function, (result, arguments) in _FUNCTIONS.items():
                getattr(library, function).restype = result
                getattr(library, function).argtypes = arguments
        except (OSError, AttributeError):  # not here, or without a function we need
            continue
        api = library.TessBaseAPICreate()
        if api and library.TessBaseAPIInit3(api, None, b"eng") == 0:
            _library, _api = library, api
            return True
    log.warning("the Tesseract library could not be loaded, so its program is started for every number")
    return False


def in_use() -> bool:
    return _api is not None


def version() -> str:
    return _library.TessVersion().decode()


def image_to_data(img: Image.Image, psm: int, whitelist: str, timeout: float) -> dict[str, list]:
    """What pytesseract.image_to_data gives for a gray picture, as far as we use it. As there, a
    run that passes `timeout` seconds is a RuntimeError that says "timeout"."""
    if img.mode != "L":
        raise ValueError(f"a gray picture is needed, not {img.mode}")
    lib, api = _library, _api
    monitor = lib.TessMonitorCreate()
    try:
        lib.TessBaseAPISetVariable(api, b"tessedit_char_whitelist", whitelist.encode())
        lib.TessBaseAPISetPageSegMode(api, psm)
        lib.TessBaseAPISetImage(api, img.tobytes(), img.width, img.height, 1, img.width)
        begun = time.monotonic()
        lib.TessMonitorSetDeadlineMSecs(monitor, int(timeout * 1000))
        failed = lib.TessBaseAPIRecognize(api, monitor)
        if time.monotonic() - begun >= timeout:
            raise RuntimeError("Tesseract timeout")
        text = None if failed else lib.TessBaseAPIGetTsvText(api, 0)
        if not text:
            raise RuntimeError("Tesseract failed on a picture")
        try:
            table = ctypes.string_at(text).decode("utf-8", "replace")
        finally:
            lib.TessDeleteText(text)
    finally:
        lib.TessBaseAPIClear(api)
        lib.TessMonitorDelete(monitor)
    # One line per page, block, paragraph, line and word: 6 = left, 8 = width, 10 = confidence, 11 = text.
    rows = [row for row in (line.split("\t") for line in table.splitlines()) if len(row) == 12]
    return {"left": [int(r[6]) for r in rows], "width": [int(r[8]) for r in rows],
            "conf": [int(float(r[10])) for r in rows],  # whole numbers, as pytesseract makes them
            "text": [r[11] for r in rows]}
