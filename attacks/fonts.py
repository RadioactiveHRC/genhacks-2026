"""Font helpers: the two base fonts, plus "remapped" fonts for the glyph-remap attack.

A remapped font is a copy of DejaVu where the character code for one digit points
at a DIFFERENT digit's glyph. Text extraction reads the character code ("9");
the page shows the glyph ("2"). That is the whole attack.
"""

from __future__ import annotations

import hashlib
import tempfile
import threading
import uuid
from pathlib import Path

from fontTools.ttLib import TTFont
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont as RLTTFont

FONT_DIR = Path(__file__).parent / "fonts"
REGULAR_PATH = str(FONT_DIR / "DejaVuSans.ttf")
BOLD_PATH = str(FONT_DIR / "DejaVuSans-Bold.ttf")

REGULAR = "TF-Regular"
BOLD = "TF-Bold"

# font name -> TTF file; vectors need the file to draw text as paths.
FONT_PATHS: dict[str, str] = {REGULAR: REGULAR_PATH, BOLD: BOLD_PATH}

_DIGIT_NAMES = {str(d): n for d, n in enumerate(
    ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"])}

# Remapped fonts are kept in this folder inside the temp folder, so each one is built once
# per machine. A file that is already there is used as it is, whatever code wrote it. So give
# the folder a new name whenever _write_remapped_font writes different bytes for the same
# mapping. (v1, "twoface_fonts", held fonts stamped with the time they were saved.)
FONT_CACHE = "twoface_fonts_v2"

# All threads in a process share reportlab's font registry, FONT_PATHS and the fontTools
# fonts that textpaths.py keeps open. None of them is safe to use from two threads at once,
# so hold this lock around every use. A web server builds documents from several threads.
# It does not survive os.fork(): a child forked while another thread holds the lock can never
# take it. Nothing here forks (uvicorn starts its workers as new processes).
FONT_LOCK = threading.RLock()


def register_base_fonts() -> None:
    """Register TF-Regular / TF-Bold with reportlab (safe to call many times)."""
    with FONT_LOCK:
        names = pdfmetrics.getRegisteredFontNames()
        if REGULAR not in names:
            pdfmetrics.registerFont(RLTTFont(REGULAR, REGULAR_PATH))
        if BOLD not in names:
            pdfmetrics.registerFont(RLTTFont(BOLD, BOLD_PATH))


def _validate(mapping: dict[str, str]) -> None:
    if not mapping:
        raise ValueError("mapping must not be empty")
    for k, v in mapping.items():
        if not (len(k) == 1 and k.isascii() and k.isdigit()):
            raise ValueError(f"mapping key {k!r} must be a single digit")
        if not (len(v) == 1 and v.isascii() and v.isdigit()):
            raise ValueError(f"mapping value {v!r} must be a single digit")
    # A dict is already a function (one value per key); also refuse chains like
    # {'9': '2', '2': '5'} because they are confusing and never needed.
    if set(mapping) & set(mapping.values()):
        raise ValueError("a visible digit may not also be remapped")


def make_remapped_font(mapping: dict[str, str], bold: bool = False) -> str:
    """Return a reportlab font name that draws `visible` glyphs for `text` chars.

    mapping: text_char -> visible_char, e.g. {"9": "2"} (text says 9, page shows 2).
    The font gets a unique internal name per mapping, because MuPDF caches fonts
    by name and would otherwise draw the ORIGINAL glyphs.
    """
    _validate(mapping)
    key = ("B" if bold else "R") + "".join(f"{k}{v}" for k, v in sorted(mapping.items()))
    short = hashlib.sha1(key.encode()).hexdigest()[:8]
    name = f"DejaVuSans{'B' if bold else 'R'}{short}"
    # "Is it registered? No: build it and register it" must be one step. Without the lock,
    # two threads both saw "no" and both built and registered the same font.
    with FONT_LOCK:
        if name in pdfmetrics.getRegisteredFontNames():
            return name
        cache_dir = Path(tempfile.gettempdir()) / FONT_CACHE
        cache_dir.mkdir(exist_ok=True)
        out = cache_dir / f"{name}.ttf"
        if not out.exists():
            _write_remapped_font(mapping, bold, name, out)
        pdfmetrics.registerFont(RLTTFont(name, str(out)))
        FONT_PATHS[name] = str(out)
    return name


def _write_remapped_font(mapping: dict[str, str], bold: bool, name: str, out: Path) -> None:
    """Write the remapped copy of DejaVu to `out`.

    FONT_LOCK only stops threads of this process. Another process (a second server worker,
    a test run, the benchmark) can write the same file at the same moment, so this function
    has to be safe with no lock at all.

    If the process is killed between the save and the rename, one temp file (about 700 KB)
    stays in the cache folder. Nothing reads it, and the next build is not affected.
    """
    # recalcTimestamp=False keeps DejaVu's own "modified" date. By default fontTools writes
    # the time of the save into the font, so the same mapping gave different bytes, and a
    # different PDF, in every new temp folder.
    font = TTFont(BOLD_PATH if bold else REGULAR_PATH, recalcTimestamp=False)
    for table in font["cmap"].tables:
        # Every Unicode subtable plus the (1,0) Mac one, so no renderer
        # falls back to an untouched table.
        if table.isUnicode() or (table.platformID, table.platEncID) == (1, 0):
            for text_ch, vis_ch in mapping.items():
                if ord(text_ch) in table.cmap:
                    table.cmap[ord(text_ch)] = _DIGIT_NAMES[vis_ch]
    # Unique internal name (name IDs 1 family, 4 full name, 6 PostScript).
    for rec in font["name"].names:
        if rec.nameID in (1, 4, 6):
            rec.string = name
    # Each writer gets its own temp file. When two writers shared one temp name, the first
    # rename took the file away from the second writer, which failed with FileNotFoundError.
    tmp = out.with_name(f"{name}.{uuid.uuid4().hex}.tmp")
    try:
        font.save(str(tmp))
        tmp.replace(out)  # atomic: a reader sees no file or a whole one, never half
    finally:
        tmp.unlink(missing_ok=True)  # only still there if the save or the rename failed


register_base_fonts()
