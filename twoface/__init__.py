"""TwoFace: catch financial PDFs where the numbers an AI agent reads differ from
the numbers a human sees.

    from twoface import verify_pdf
    report = verify_pdf("invoice.pdf")
    if report.verdict != "PASS":
        ...  # don't let the agent act
"""

from .errors import NotAPDF, PDFTooLarge, TooManyPages, TwoFaceError
from .schema import ATTACK_TYPES, FieldResult, FieldStatus, Finding, PageInfo, Report, Verdict
from .engine import verify_pdf

__all__ = [
    "verify_pdf",
    "Report",
    "FieldResult",
    "FieldStatus",
    "Finding",
    "PageInfo",
    "Verdict",
    "ATTACK_TYPES",
    "TwoFaceError",
    "PDFTooLarge",
    "TooManyPages",
    "NotAPDF",
]
__version__ = "0.1.0"
