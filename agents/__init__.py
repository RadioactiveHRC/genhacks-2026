"""Demo AI agents that make money decisions from a PDF's text layer (Agent B)."""

from __future__ import annotations

from . import ap_agent, underwriter
from .base import AP_AGENT, UNDERWRITER, DecideFn

# Document types and agent ids both resolve to an agent.
_ROUTES: dict[str, DecideFn] = {
    "invoice": ap_agent.decide,
    AP_AGENT: ap_agent.decide,
    "paystub": underwriter.decide,
    "bank_statement": underwriter.decide,
    UNDERWRITER: underwriter.decide,
}


def agent_id_for(doc_type_or_agent_id: str) -> str:
    """Normalise 'invoice' / 'paystub' / ... to 'accounts_payable' or 'underwriter'."""
    if doc_type_or_agent_id in (AP_AGENT, "invoice"):
        return AP_AGENT
    if doc_type_or_agent_id in (UNDERWRITER, "paystub", "bank_statement"):
        return UNDERWRITER
    raise KeyError(f"unknown agent or document type: {doc_type_or_agent_id!r}")


def agent_for(doc_type_or_agent_id: str) -> DecideFn:
    """Return the `decide(text) -> Decision` function for a doc type or agent id."""
    try:
        return _ROUTES[doc_type_or_agent_id]
    except KeyError:
        raise KeyError(f"unknown agent or document type: {doc_type_or_agent_id!r}") from None
