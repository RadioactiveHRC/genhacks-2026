from pathlib import Path

import httpx
import pytest

from twoface import layer3_vision as v


class FakeResp:
    def __init__(self, payload):
        self._p = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._p


def setup(monkeypatch, tmp_path, provider, payload):
    monkeypatch.setenv("TWOFACE_VISION_PROVIDER", provider)
    monkeypatch.setenv({"gemini": "GEMINI_API_KEY", "openai": "OPENAI_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}[provider], "k")
    monkeypatch.setenv("TWOFACE_CACHE_DIR", str(tmp_path))
    calls = []

    def fake_post(url, **kw):
        calls.append((url, kw))
        return FakeResp(payload)

    monkeypatch.setattr(httpx, "post", fake_post)
    return calls


def test_unavailable_without_key(monkeypatch):
    monkeypatch.delenv("TWOFACE_VISION_PROVIDER", raising=False)
    assert not v.available() and v.read_value(b"x") is None


def test_openai_and_cache(monkeypatch, tmp_path):
    calls = setup(monkeypatch, tmp_path, "openai", {"choices": [{"message": {"content": " $4,200.00\n"}}]})
    assert v.available()
    assert v.read_value(b"img") == "$4,200.00"
    assert v.read_value(b"img") == "$4,200.00"
    assert len(calls) == 1  # second answer came from the cache
    assert calls[0][1]["json"]["temperature"] == 0


def test_gemini_and_anthropic(monkeypatch, tmp_path):
    setup(monkeypatch, tmp_path, "gemini", {"candidates": [{"content": {"parts": [{"text": "2,400.00"}]}}]})
    assert v.read_value(b"a") == "2,400.00"
    setup(monkeypatch, tmp_path, "anthropic", {"content": [{"text": "$9,400.00"}]})
    assert v.read_value(b"b") == "$9,400.00"


def test_errors_return_none(monkeypatch, tmp_path):
    setup(monkeypatch, tmp_path, "openai", {})
    assert v.read_value(b"zzz") is None  # malformed payload
    monkeypatch.setattr(httpx, "post", lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError("x")))
    assert v.read_value(b"yyy") is None


def test_unwritable_cache_is_skipped(monkeypatch, tmp_path):
    setup(monkeypatch, tmp_path, "openai", {"choices": [{"message": {"content": "5"}}]})
    blocker = tmp_path / "file"
    blocker.write_text("x")
    monkeypatch.setenv("TWOFACE_CACHE_DIR", str(blocker / "sub"))
    assert v.read_value(b"q") == "5"


def test_a_cached_answer_gets_its_name_only_when_it_is_complete(monkeypatch, tmp_path):
    """Another process may read the cache at any moment, so a file with the final name must
    always hold a whole answer: it is written under a temp name and then renamed."""
    setup(monkeypatch, tmp_path, "openai", {"choices": [{"message": {"content": "$4,200.00"}}]})
    renames = []
    real = v.os.replace

    def watched(src, dst):
        renames.append((Path(src).read_text(), Path(dst).exists(), Path(src).parent == Path(dst).parent))
        return real(src, dst)

    monkeypatch.setattr(v.os, "replace", watched)
    assert v.read_value(b"img") == "$4,200.00"
    # Complete before the rename, no final file until then, and in the same folder (a rename
    # from another folder may be a copy, which is not one step).
    assert renames == [("$4,200.00", False, True)]
    cached = list(tmp_path.iterdir())
    assert [f.suffix for f in cached] == [".txt"] and cached[0].read_text() == "$4,200.00"  # and no temp file is left


@pytest.mark.parametrize("failing", ["the write", "the rename"])
def test_a_failed_cache_write_leaves_nothing_behind(monkeypatch, tmp_path, failing):
    """A disk that fills up half-way must not leave "$4," in the cache as if it were the
    answer, nor a temp file for every failed try."""
    calls = setup(monkeypatch, tmp_path, "openai", {"choices": [{"message": {"content": "$4,200.00"}}]})

    def half_then_fail(self, text, *args, **kwargs):
        with open(self, "w") as f:
            f.write(text[:3])
        raise OSError("No space left on device")

    def refuse(src, dst):
        raise OSError("No space left on device")

    with monkeypatch.context() as broken:
        if failing == "the write":
            broken.setattr(Path, "write_text", half_then_fail)
        else:
            broken.setattr(v.os, "replace", refuse)
        assert v.read_value(b"img") == "$4,200.00"  # the answer still comes back
        assert list(tmp_path.iterdir()) == []
    assert v.read_value(b"img") == "$4,200.00" and len(calls) == 2  # nothing was cached, so the model was asked again
    assert [f.suffix for f in tmp_path.iterdir()] == [".txt"]
