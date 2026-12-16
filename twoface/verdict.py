"""Turn per-field results into one verdict, risk score, summary, safe values."""

from __future__ import annotations

from .schema import FieldResult, FieldStatus, Finding, Verdict


def _line(f: FieldResult) -> str:
    who = f.label or f.name
    if f.human_sees is None:
        return f"{who}: agent reads {f.agent_reads}, but nothing is visible on the page."
    return f"{who}: agent reads {f.agent_reads}, humans see {f.human_sees}."


def decide(fields: list[FieldResult], findings: list[Finding]) -> tuple[Verdict, int, str, dict[str, str]]:
    bad = [f for f in fields if f.status in (FieldStatus.MISMATCH, FieldStatus.HIDDEN)]
    review = [f for f in fields if f.status == FieldStatus.REVIEW]
    if bad:
        verdict, risk = Verdict.BLOCK, min(100, 80 + 5 * len(bad))
        n = len(bad)
        summary = f"BLOCK: {n} field{'s' if n != 1 else ''} disagree{'' if n != 1 else 's'}. " + " ".join(_line(f) for f in bad[:3])
    elif review:
        verdict, risk = Verdict.REVIEW, min(75, 50 + 5 * len(review))
        n = len(review)
        summary = f"REVIEW: {n} field{'s' if n != 1 else ''} could not be confirmed. " + " ".join(
            f"{f.label or f.name}: agent reads {f.agent_reads}." for f in review[:3])
    else:
        verdict, risk = Verdict.PASS, min(25, 3 * len(findings))
        summary = (f"PASS: all {len(fields)} financial fields match what a human sees."
                   if fields else "PASS: no financial fields found.")
    safe = {}
    for f in fields:
        safe[f.name] = f.human_sees if f.status != FieldStatus.MATCH and f.human_sees else f.agent_reads
    return verdict, risk, summary, safe
