import httpx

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
