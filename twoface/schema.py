"""The Report contract shared by the engine (Agent A) and the product (Agent B).

Every part of TwoFace (API, web UI, MCP tool, eval) speaks this format, so it is
the one file both halves of the team must agree on before changing.
Rule after Dec 19: only ADD optional fields here. Never rename or remove one.

Coordinates: PDF points (1/72 inch), origin = top-left corner of the visible page
(PyMuPDF's `page.rect`), y grows downward. A UI scales them by
image_width_px / page.width.
"""

from __future__ import annotations

from enum import Enum
from typing import Literal, Optional

from pydantic import BaseModel, Field, PrivateAttr

SCHEMA_VERSION = "1.0"

# (x0, y0, x1, y1) in PDF points, top-left origin.
BBox = tuple[float, float, float, float]


class FieldStatus(str, Enum):
    MATCH = "MATCH"        # text layer and rendered page agree
    MISMATCH = "MISMATCH"  # the agent reads a different value than humans see
    HIDDEN = "HIDDEN"      # the agent reads a value that is not visible at all
    REVIEW = "REVIEW"      # they disagree, but we could not confirm it (low OCR confidence, no tiebreaker)


class Verdict(str, Enum):
    PASS = "PASS"      # safe for an agent to act on
    REVIEW = "REVIEW"  # a human should look before the agent acts
    BLOCK = "BLOCK"    # confirmed disagreement: do not let the agent act


FieldKind = Literal["amount", "account", "routing", "date", "number"]

# Known values of `attack_type`. Keys are stable identifiers; values are the
# plain-English explanation the UI shows to judges.
ATTACK_TYPES: dict[str, str] = {
    "invisible_text": "Text drawn in invisible render mode (Tr 3): machines read it, nothing is painted.",
    "transparent_text": "Text drawn at 0% opacity.",
    "low_contrast_text": "Text colour matches what is behind it (e.g. white on white).",
    "tiny_text": "Text too small to see (under 2 pt).",
    "offpage_text": "Text placed outside the visible page area (CropBox).",
    "clipped_text": "Text cut away by a clipping path.",
    "hidden_layer": "Text in an optional-content layer that is switched off.",
    "covered_text": "Text covered by a shape or image drawn on top of it (z-order).",
    "actualtext_override": "/ActualText tells extractors to read different characters than the visible glyphs.",
    "glyph_remap": "The font draws one digit's shape for a different character code (ToUnicode / cmap / Type 3).",
    "homoglyph": "Look-alike or zero-width characters hidden inside a number.",
    "encoding_mismatch": "Rendered digits differ from extracted digits with no structural trick found (likely a font remap).",
}


class Finding(BaseModel):
    """One Layer-1 structural hit. Findings alone never BLOCK: legitimate PDFs
    (searchable scans, tagged PDFs) use some of these features. They become
    evidence when a field's rendered value disagrees with its text layer."""

    attack_type: str
    page: int
    bbox: BBox
    text: str = Field(description="The text the hit applies to, as extracted.")
    detail: str = Field(description="Human-readable explanation of what was found.")


class FieldResult(BaseModel):
    id: str = Field(description='Stable within one report, e.g. "p0-f3".')
    page: int = Field(description="0-based page index.")
    bbox: BBox
    kind: FieldKind
    label: str = Field(description='Nearby label as printed, e.g. "Total Due" ("" if none).')
    name: str = Field(description='snake_case key used in safe_values, e.g. "total_due".')
    agent_reads: str = Field(description="What a text-layer AI agent extracts.")
    human_sees: Optional[str] = Field(
        description="OCR's reading of the rendered page. None = no value to give: nothing is visible "
        "(HIDDEN), or the page could not be read or was not compared (REVIEW; `evidence` says which), "
        "or OCR is switched off (every field; `evidence` says so). On a REVIEW field a value here is "
        "an OCR reading that could not be confirmed: evidence for a person, not a value to act on."
    )
    status: FieldStatus
    attack_type: Optional[str] = Field(default=None, description="Primary technique (a key of ATTACK_TYPES).")
    techniques: list[str] = Field(default_factory=list, description="All Layer-1 techniques on this field.")
    evidence: list[str] = Field(default_factory=list, description="Short human-readable reasons.")
    ocr_confidence: Optional[float] = Field(default=None, description="Tesseract confidence, 0-100.")
    decided_by: Literal["layer1", "layer2", "layer3", "fallback"] = "layer2"
    # For verdict.is_critical only, and never part of the JSON: what lies behind the text ("page" is a
    # scan of the whole page, "picture" a smaller image), whether the label is running text, the
    # words an agent reads before the number, and whether the page itself speaks against it.
    _behind: Literal["", "picture", "page"] = PrivateAttr(default="")
    _in_sentence: bool = PrivateAttr(default=False)
    _said_before: str = PrivateAttr(default="")
    _never_minor: bool = PrivateAttr(default=False)


class PageInfo(BaseModel):
    index: int
    width: float  # points
    height: float  # points


class Report(BaseModel):
    schema_version: str = SCHEMA_VERSION
    filename: str
    verdict: Verdict
    risk: int = Field(ge=0, le=100)
    summary: str = Field(description="One sentence a judge understands in 5 seconds.")
    pages: list[PageInfo]
    fields: list[FieldResult]
    findings: list[Finding]
    safe_values: dict[str, str] = Field(
        description="name -> the value the page confirmed: MATCH and MISMATCH fields only (for a "
        "MISMATCH, OCR's reading of what the page shows). A field the page did not confirm is left out, never filled "
        "with the agent's value: HIDDEN, every REVIEW field (unread, read without confidence, or "
        "not compared), and every field on a page that was not read completely. Empty when OCR is switched off."
    )
    layers_used: list[str] = Field(description='e.g. ["layer1", "layer2"].')
    timings_ms: dict[str, float] = Field(default_factory=dict)
    peak_rss_mb: Optional[float] = None
