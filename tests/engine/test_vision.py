import time
from pathlib import Path

import httpx
import pytest
from reportlab.pdfbase import pdfmetrics

import pdfs
from mcp_server import server
from twoface import engine, verify_pdf
from twoface import layer3_vision as v
from twoface.__main__ import main
from twoface.errors import SettingError
from twoface.reconcile import NO_HELP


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


# --- the provider setting


@pytest.mark.parametrize("layers", ["", "1,2"])  # a typo is reported even where layer 3 is off
def test_a_provider_we_do_not_know_is_an_error_not_a_silent_off(monkeypatch, capsys, layers):
    monkeypatch.setenv("TWOFACE_LAYERS", layers)
    monkeypatch.setenv("TWOFACE_VISION_PROVIDER", "gemnii")
    with pytest.raises(SettingError, match="TWOFACE_VISION_PROVIDER='gemnii'.*gemini, openai, anthropic"):
        engine.layers_in_use()  # what the server, the health check and the MCP server call at start
    with pytest.raises(SettingError):  # and before the file is looked at
        verify_pdf(b"this is not a PDF")
    assert main(["a.pdf"]) == 3
    assert "TWOFACE_VISION_PROVIDER" in capsys.readouterr().err
    monkeypatch.setattr(server.mcp, "run", lambda **kwargs: pytest.fail("the MCP server started"))
    with pytest.raises(SystemExit, match="TWOFACE_VISION_PROVIDER"):
        server.main()


def test_a_provider_with_no_key_is_off_and_the_command_line_says_so(monkeypatch, capsys, tmp_path):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("TWOFACE_VISION_PROVIDER", " Gemini ")
    clean = tmp_path / "clean.pdf"
    clean.write_bytes(pdfs.build(pdfs.clean))
    assert engine.layers_in_use() == ["layer1", "layer2"]  # the list /api/health gives
    assert main(["--json", str(clean)]) == 0
    out, err = capsys.readouterr()
    assert "GEMINI_API_KEY is not set, so Layer 3 (vision) is off" in err
    assert out.startswith("{") and "warning" not in out  # stdout stays nothing but JSON
    assert main(["--no-vision", str(clean)]) == 0 and capsys.readouterr().err == ""
    monkeypatch.setenv("TWOFACE_LAYERS", "1,2")
    assert engine.vision_warning() is None  # layer 3 was not asked for


# --- layer 3 may not soften a verdict


def _answers(text):
    return lambda url, **kwargs: FakeResp({"choices": [{"message": {"content": text}}]})


def _unreachable(url, **kwargs):
    raise httpx.ConnectError("no route to host")


def _too_slow(url, **kwargs):
    raise httpx.ReadTimeout("20 s went by")


@pytest.mark.parametrize("post", [
    _unreachable, _too_slow,
    lambda url, **kwargs: FakeResp({"error": "quota"}),  # an answer of the wrong shape
    _answers(""), _answers("I cannot read this image."),
    _answers("$7,777.00"),  # a third value sides with nobody
], ids=["unreachable", "timeout", "bad payload", "empty", "refusal", "third value"])
def test_a_vision_model_that_does_not_help_leaves_the_block(monkeypatch, tmp_path, post):
    """The remapped font is caught by OCR alone. With layer 3 on and its provider down, the
    same file used to come back REVIEW."""
    remap = pdfs.build_remap(tmp_path)
    without = verify_pdf(remap)
    setup(monkeypatch, tmp_path / "cache", "openai", {})
    monkeypatch.setattr(httpx, "post", post)
    with_it = verify_pdf(remap)
    assert with_it.layers_used == ["layer1", "layer2", "layer3"]
    assert (with_it.verdict, with_it.risk, with_it.safe_values) == (without.verdict, without.risk, without.safe_values)
    assert with_it.verdict.value == "BLOCK"
    f = next(f for f in with_it.fields if f.status.value == "MISMATCH")
    assert f.decided_by == "fallback" and f.evidence[-1] == NO_HELP


def test_a_provider_that_hangs_is_asked_once_per_document(monkeypatch, tmp_path):
    """Every disputed number used to wait out the timeout again: three of them take the 60 s an
    upload has in the sandbox, and then there is no verdict at all."""
    pdfs.build_remap(tmp_path)
    font = next(n for n in reversed(pdfmetrics.getRegisteredFontNames()) if n.startswith("RemapDejaVu"))

    def three_disputed(c, x, base):
        for label, y in (("Net Pay:", 300), ("Gross Pay:", 270)):
            c.setFont("Helvetica", 12)
            c.drawString(72, y, label)
            c.setFont(font, 12)
            c.drawString(x, y, "$9,400.00")
        c.drawString(x, base, "$9,400.00")

    pdf = pdfs.build(three_disputed)
    without = verify_pdf(pdf)
    setup(monkeypatch, tmp_path / "cache", "openai", {})
    monkeypatch.setattr(v, "TIMEOUT", 0.05)
    asked = []

    def hang(url, **kwargs):
        asked.append(url)
        time.sleep(0.06)
        raise httpx.ReadTimeout("no answer")

    monkeypatch.setattr(httpx, "post", hang)
    for checks in (1, 2):  # the next document asks again: the provider may be back
        with_it = verify_pdf(pdf)
        assert len(asked) == checks
        assert (with_it.verdict, with_it.safe_values) == (without.verdict, without.safe_values)
    disputed = [f for f in with_it.fields if f.status.value == "MISMATCH"]
    assert with_it.verdict.value == "BLOCK" and len(disputed) == 3
    assert all(f.evidence[-1] == NO_HELP for f in disputed)
