"""Helpers for agent developers: block actions on poisoned PDFs."""

from __future__ import annotations

import functools
import inspect
from typing import Any, Callable

from .engine import verify_pdf
from .schema import Report, Verdict

__all__ = ["guard", "safe_text", "TwoFaceBlocked", "verify_pdf"]


class TwoFaceBlocked(Exception):
    """Raised instead of running the guarded function; carries the Report."""

    def __init__(self, report: Report) -> None:
        super().__init__(report.summary)
        self.report = report


def guard(pdf_param: str = "pdf") -> Callable:
    """Decorator: verify the PDF passed as `pdf_param` (path or bytes) first.

        @guard("invoice")
        def pay(invoice): ...
    """
    def decorate(fn: Callable) -> Callable:
        sig = inspect.signature(fn)

        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            bound = sig.bind(*args, **kwargs)
            bound.apply_defaults()
            if pdf_param not in bound.arguments:
                raise TypeError(f"guard: {fn.__name__}() has no argument '{pdf_param}'")
            report = verify_pdf(bound.arguments[pdf_param])
            if report.verdict != Verdict.PASS:
                raise TwoFaceBlocked(report)
            return fn(*args, **kwargs)

        return wrapper
    return decorate


# Hidden, unreadable or not compared: one wording that is true of all three.
NO_VISIBLE_VALUE = "[no value confirmed on the page: ask a person]"


def safe_text(report: Report) -> str:
    """'Label: value' lines using what a human sees (safe for an agent to read).

    A field with no human-visible value keeps its line and says so. Dropping the line
    would hide from the agent that the document claims a value there at all.
    """
    return "\n".join(f"{f.label or f.name}: {report.safe_values.get(f.name, NO_VISIBLE_VALUE)}"
                     for f in report.fields)
