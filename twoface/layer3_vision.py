"""Layer 3 (optional tiebreaker): ask a vision LLM to read one tiny crop.

Only used when OCR and the text layer disagree and Layer 1 found no trick.
Plain httpx calls, temperature 0, 20 s timeout, answers cached on disk.

Env: TWOFACE_VISION_PROVIDER = gemini | openai | anthropic (any other name is a SettingError)
     GEMINI_API_KEY / OPENAI_API_KEY (+ OPENAI_BASE_URL) / ANTHROPIC_API_KEY
     TWOFACE_VISION_MODEL (default per provider below)
     TWOFACE_CACHE_DIR (default eval/cache/vision)
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
import uuid
from pathlib import Path
from typing import Optional

import httpx

from .errors import SettingError

DEFAULT_MODELS = {"gemini": "gemini-2.0-flash", "openai": "gpt-4o-mini", "anthropic": "claude-3-5-haiku-latest"}
_KEYS = {"gemini": "GEMINI_API_KEY", "openai": "OPENAI_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}
TIMEOUT = 20.0
PROMPT = {
    "amount": "This image is a crop of a financial document showing one amount.",
    "date": "This image is a crop of a financial document showing one date.",
}.get


def chosen_provider() -> Optional[str]:
    """The provider TWOFACE_VISION_PROVIDER names; None when it is unset or empty.

    A name we do not know is an error. It used to be dropped: a typo left Layer 3 off, and
    nothing said so.
    """
    raw = os.environ.get("TWOFACE_VISION_PROVIDER", "")
    name = raw.strip().lower()
    if name and name not in _KEYS:
        raise SettingError(f"TWOFACE_VISION_PROVIDER={raw!r} is not understood. "
                           f"Use {', '.join(_KEYS)}, or leave it empty.")
    return name or None


def missing_key() -> Optional[str]:
    """A sentence saying so when a provider is chosen and its key is not set, else None.

    Not an error: Layer 3 is optional and needs both, so it stays off.
    """
    p = chosen_provider()
    if p is None or os.environ.get(_KEYS[p]):
        return None
    return f"TWOFACE_VISION_PROVIDER={p} but {_KEYS[p]} is not set, so Layer 3 (vision) is off."


def _model(provider: str) -> str:
    return os.environ.get("TWOFACE_VISION_MODEL") or DEFAULT_MODELS[provider]


def available() -> bool:
    p = chosen_provider()
    return bool(p and os.environ.get(_KEYS[p]))


def _cache_dir() -> Path:
    return Path(os.environ.get("TWOFACE_CACHE_DIR", "eval/cache/vision"))


def _question(kind: str) -> str:
    intro = PROMPT(kind, "This image is a crop of a financial document showing one number.")
    return intro + " Reply with exactly the characters printed in the image and nothing else."


def _call(provider: str, png: bytes, kind: str) -> Optional[str]:
    b64 = base64.b64encode(png).decode()
    key = os.environ[_KEYS[provider]]
    model, q = _model(provider), _question(kind)
    if provider == "gemini":
        r = httpx.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            headers={"x-goog-api-key": key},
            json={"contents": [{"parts": [{"text": q}, {"inline_data": {"mime_type": "image/png", "data": b64}}]}],
                  "generationConfig": {"temperature": 0}},
            timeout=TIMEOUT,
        )
        r.raise_for_status()
        return r.json()["candidates"][0]["content"]["parts"][0]["text"]
    if provider == "openai":
        base = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
        r = httpx.post(
            f"{base}/chat/completions",
            headers={"Authorization": f"Bearer {key}"},
            json={"model": model, "temperature": 0, "max_tokens": 40,
                  "messages": [{"role": "user", "content": [
                      {"type": "text", "text": q},
                      {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}}]}]},
            timeout=TIMEOUT,
        )
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]
    r = httpx.post(
        "https://api.anthropic.com/v1/messages",
        headers={"x-api-key": key, "anthropic-version": "2023-06-01"},
        json={"model": model, "temperature": 0, "max_tokens": 40,
              "messages": [{"role": "user", "content": [
                  {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": b64}},
                  {"type": "text", "text": q}]}]},
        timeout=TIMEOUT,
    )
    r.raise_for_status()
    return r.json()["content"][0]["text"]


def _save_answer(cache_file: Path, text: str) -> None:
    """Write an answer to the cache so that a reader sees no file or the whole answer.

    Written straight to its final name, the file is there before its text is: empty at
    first, and cut short for good if the write fails half-way. Another thread or process
    that reads the same crop (a second upload, a test run, the benchmark) would take an
    empty file for "no answer" and a short one for the amount. So the text goes into a temp
    file beside the final one, and os.replace puts it in place in one step. Each writer has
    its own temp file: with a shared name, the first rename takes the file away from the
    second writer. (attacks/fonts.py caches fonts the same way.)
    """
    tmp = cache_file.with_name(f"{cache_file.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(text)
        os.replace(tmp, cache_file)
    finally:
        tmp.unlink(missing_ok=True)  # only still there if the write or the rename failed


def read_value(png_bytes: bytes, kind: str = "amount") -> Optional[str]:
    """The characters the model sees in the crop, or None on any problem."""
    try:
        provider = chosen_provider()
        if provider is None or not available():
            return None
        digest = hashlib.sha256(png_bytes + _model(provider).encode()).hexdigest()
        cache_file = _cache_dir() / f"{digest}.txt"
        try:
            if cache_file.exists():
                return cache_file.read_text() or None
        except OSError:
            pass
        raw = _call(provider, png_bytes, kind)
        if raw is None:
            return None
        text = re.sub(r"\s+", "", raw.strip().strip("`\"'"))
        if not text:
            return None
        try:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            _save_answer(cache_file, text)
        except OSError:
            pass  # not writable: skip caching
        return text
    except Exception:
        return None
