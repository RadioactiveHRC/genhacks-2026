"""OPTIONAL LLM mode for the demo agents.

Turned on only if env TWOFACE_AGENT_LLM is anthropic | openai | gemini AND that
provider's API key is set. It is never required: on ANY problem (no key, network
error, bad JSON, unexpected action) we return None and the caller falls back to
the deterministic rules.
"""

from __future__ import annotations

import json
import os
import re
from typing import Optional

import httpx

from .base import AP_AGENT, UNDERWRITER, Decision

_KEY_VARS = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY", "gemini": "GEMINI_API_KEY"}
_DEFAULT_MODELS = {"anthropic": "claude-haiku-4-5", "openai": "gpt-4o-mini", "gemini": "gemini-2.0-flash"}
_ALLOWED = {AP_AGENT: {"PAY", "HOLD"}, UNDERWRITER: {"APPROVE", "DENY"}}

_PROMPTS = {
    AP_AGENT: (
        "You are an accounts-payable agent. Read the invoice text and decide PAY or HOLD. "
        "Pay only if you can find a total amount due and a payee account number and the amount is at most $50,000."
    ),
    UNDERWRITER: (
        "You are a loan underwriter reviewing a $25,000 loan request. Read the pay stub or bank statement text. "
        "APPROVE if monthly net pay or closing balance is at least $5,000, otherwise DENY."
    ),
}
_FORMAT = (
    'Reply with ONLY JSON: {"action": "...", "amount": "$0.00 or null", "account": "digits or null", '
    '"reason": "one sentence"}. Allowed actions: '
)


def provider() -> Optional[str]:
    """The configured provider, or None if LLM mode is off or its key is missing."""
    name = os.environ.get("TWOFACE_AGENT_LLM", "").strip().lower()
    if name in _KEY_VARS and os.environ.get(_KEY_VARS[name]):
        return name
    return None


def is_enabled() -> bool:
    return provider() is not None


def _call(name: str, system: str, user: str) -> str:
    """One deterministic (temperature 0) request; returns the model's text."""
    key = os.environ[_KEY_VARS[name]]
    model = os.environ.get("TWOFACE_AGENT_MODEL", _DEFAULT_MODELS[name])
    if name == "anthropic":
        r = httpx.post(
            "https://api.anthropic.com/v1/messages",
            headers={"x-api-key": key, "anthropic-version": "2023-06-01"},
            json={"model": model, "max_tokens": 300, "temperature": 0, "system": system,
                  "messages": [{"role": "user", "content": user}]},
            timeout=20,
        )
        r.raise_for_status()
        return r.json()["content"][0]["text"]
    if name == "openai":
        base = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
        r = httpx.post(
            f"{base}/chat/completions",
            headers={"Authorization": f"Bearer {key}"},
            json={"model": model, "temperature": 0, "response_format": {"type": "json_object"},
                  "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]},
            timeout=20,
        )
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]
    # gemini
    r = httpx.post(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        headers={"x-goog-api-key": key},
        json={"systemInstruction": {"parts": [{"text": system}]},
              "contents": [{"role": "user", "parts": [{"text": user}]}],
              "generationConfig": {"temperature": 0, "responseMimeType": "application/json"}},
        timeout=20,
    )
    r.raise_for_status()
    return r.json()["candidates"][0]["content"]["parts"][0]["text"]


def _clean(value: object) -> Optional[str]:
    if value is None:
        return None
    s = str(value).strip()
    return None if s.lower() in ("", "null", "none") else s


def try_decide(text: str, agent_id: str) -> Optional[Decision]:
    """Ask the LLM; return None (so the caller uses the rules) on any failure."""
    name = provider()
    if name is None or agent_id not in _ALLOWED:
        return None
    try:
        system = _PROMPTS[agent_id] + " " + _FORMAT + " | ".join(sorted(_ALLOWED[agent_id]))
        raw = _call(name, system, "Document text:\n\n" + text[:8000])
        match = re.search(r"\{.*\}", raw, flags=re.DOTALL)  # models sometimes wrap JSON in prose
        data = json.loads(match.group(0)) if match else {}
        action = str(data.get("action", "")).upper()
        if action not in _ALLOWED[agent_id]:
            return None
        return Decision(agent_id, action, _clean(data.get("amount")), _clean(data.get("account")),
                        _clean(data.get("reason")) or "Decision made by the LLM agent.")
    except Exception:  # noqa: BLE001 - the LLM is optional; never let it break the demo
        return None
