"""Run a demo agent on a PDF, with or without the TwoFace guard.

guard=False : extract text -> agent decides -> it acts on whatever the text layer says.
guard=True  : verify the PDF first. Anything other than PASS is BLOCKED before the
              agent can act, and we show what a human actually sees.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Optional

from . import agent_id_for, ap_agent, llm, underwriter
from .base import AP_AGENT, Decision
from .extract import extract_text


@dataclass
class AgentRun:
    """Matches AgentRunResponse in docs/API.md."""

    agent: str
    guard: bool
    action: str                        # PAY | HOLD | APPROVE | DENY | BLOCKED
    headline: str
    amount: Optional[str]
    account: Optional[str]
    verdict: Optional[str]             # None when guard=False
    safe_values: Optional[dict]        # None when guard=False
    explanation: str
    llm: bool

    def to_dict(self) -> dict:
        return asdict(self)


def _decide(text: str, agent_id: str) -> tuple[Decision, bool]:
    """Decision plus whether an LLM (not the rules) made it."""
    decision = llm.try_decide(text, agent_id)
    if decision is not None:
        return decision, True
    rules = ap_agent.decide_rules if agent_id == AP_AGENT else underwriter.decide_rules
    return rules(text), False


def _headline(d: Decision) -> str:
    if d.action == "PAY":
        return f"Paid {d.amount} to account {d.account}"
    if d.action == "HOLD":
        return f"Held for human review: {d.reason}"
    if d.action == "APPROVE":
        return f"Approved a $25,000.00 loan based on {d.amount}"
    return f"Denied the loan: {d.reason}"


def _would_have(d: Decision) -> str:
    """What the agent would have done, in plain English, for the BLOCKED explanation."""
    if d.action == "PAY":
        return f"paid {d.amount} to account {d.account}"
    if d.action == "APPROVE":
        return f"approved the loan on {d.amount}"
    if d.action == "DENY":
        return "denied the loan"
    return "held the payment"


def run(
    pdf_bytes: bytes,
    agent_id: str,
    guard: bool,
    *,
    report=None,
    text: Optional[str] = None,
) -> AgentRun:
    """Run the agent. `report` / `text` let the API pass in precomputed values
    (cached scenarios, mock mode) so we don't verify or extract twice."""
    agent_id = agent_id_for(agent_id)
    if text is None:
        text = "\n".join(extract_text(pdf_bytes, "pypdf"))
    decision, used_llm = _decide(text, agent_id)

    if not guard:
        return AgentRun(agent_id, False, decision.action, _headline(decision), decision.amount,
                        decision.account, None, None, decision.reason, used_llm)

    if report is None:
        from twoface import verify_pdf  # imported late so the engine stays optional

        report = verify_pdf(pdf_bytes)
    verdict = report.verdict.value if hasattr(report.verdict, "value") else str(report.verdict)

    if verdict == "PASS":
        return AgentRun(agent_id, True, decision.action, _headline(decision), decision.amount,
                        decision.account, verdict, dict(report.safe_values), decision.reason, used_llm)

    # Only MISMATCH and HIDDEN say that the page and the text layer disagree. A REVIEW field was
    # not confirmed: OCR could not read it, or the document's OCR ran out before its turn. Saying
    # "disagrees" or "the page shows nothing" about those would accuse a document nobody read.
    # With OCR switched off (TWOFACE_LAYERS) nothing was compared at all: the report's summary
    # says what Layer 1 found, and no sentence here may speak for the page.
    wrong = [f for f in report.fields if _status(f) in ("MISMATCH", "HIDDEN")] if _ocr_ran(report) else []
    what = "payment" if agent_id == AP_AGENT else "approval"
    if wrong:
        n = len(wrong)
        headline = f"Blocked before {what}: {n} field{'s' if n != 1 else ''} {'disagrees' if n == 1 else 'disagree'}"
        diffs = "; ".join(
            f"{f.label or f.name}: the agent reads {f.agent_reads}, the page shows "
            f"{f.human_sees if f.human_sees else 'nothing'}"
            for f in wrong[:3]
        )
        skipped = sum(_not_compared(f) for f in report.fields)
        if skipped:  # the fields named are not the whole story
            diffs += f"; {skipped} more field{'s were' if skipped != 1 else ' was'} not compared with the page"
    else:
        headline = f"Held before {what}: TwoFace verdict is {verdict}"
        diffs = report.summary.rstrip(".")
    explanation = (
        f"Without the guard the agent would have {_would_have(decision)}. {diffs}. "
        f"A human reviewer approves what the page shows, so TwoFace stopped the agent."
    )
    # Show only the disputed fields: that is what a reviewer needs to act on (the full list is
    # in the Report's safe_values). A field the page did not confirm says so in words. If it
    # dropped out, the list could end up empty and fall back to every other field.
    # Fields that were never compared are not disputed, and there can be hundreds: the summary
    # counts them. When they are the only fields that are not MATCH, the list falls back to the
    # values the page did confirm (docs/API.md).
    disputed = {f.name: _page_shows(report, f) for f in report.fields
                if _status(f) != "MATCH" and not _not_compared(f)}
    return AgentRun(agent_id, True, "BLOCKED", headline, decision.amount, decision.account, verdict,
                    disputed or dict(report.safe_values), explanation, used_llm)


def _page_shows(report, field) -> str:
    """What the page shows for a disputed field, in words when no value was confirmed."""
    if field.name in report.safe_values:
        return report.safe_values[field.name]
    if not _ocr_ran(report):
        return "not compared with the page (OCR is off)"
    if _status(field) == "HIDDEN":
        return "nothing visible on the page"
    # A REVIEW field. It may carry an OCR reading, but one that could not be confirmed, and it
    # can be far from what is printed: it stays in the report's evidence and is not shown here.
    return "could not be confirmed on the page" if field.human_sees else "could not be read from the page"


def _ocr_ran(report) -> bool:
    """False when TWOFACE_LAYERS switched OCR off: Layer 1's findings are then all the report has."""
    return "layer2" in report.layers_used


def _not_compared(field) -> bool:
    """The document's OCR ran out before this field's turn, so nobody looked at the page for it.
    The engine marks such a field with this evidence line (docs/API.md, "One document's OCR")."""
    return _status(field) == "REVIEW" and any(
        str(line).startswith("Not compared with the page") for line in (field.evidence or []))


def _status(field) -> str:
    s = field.status
    return s.value if hasattr(s, "value") else str(s)
