"""What the demo agents read: text a PDF can make as awkward as its author likes."""

import itertools
import json
import random
import re
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agents import _parse, ap_agent, underwriter
from agents.extract import _writable, extract_text
from attacks.scenarios import SCENARIOS, scenario_pdf
from tests.api.test_api import _upload
from tests.engine import pdfs
from twoface import api

ROOT = Path(__file__).resolve().parents[2]
AMOUNT_LABELS = [ap_agent.AMOUNT_LABELS, underwriter.NET_PAY_LABELS, underwriter.BALANCE_LABELS]
TOKEN_LABELS = [ap_agent.ACCOUNT_LABELS, ap_agent.ROUTING_LABELS]

# --- the patterns as they were, to compare against -----------------------------------------
# With plain "*" the four runs of spaces could share n spaces out in about n^3 ways, so a
# match that failed took about n^4 steps. The new patterns must find exactly what these found.
_OLD_MONEY = r"\$?\s*(\d[\d,]*(?:\.\d{1,2})?)"
_OLD_GAP = r"[ \t]*:?[ \t]*\r?\n?[ \t]*"


def _old_find_amount(text, labels):
    for label in labels:
        m = re.search(rf"(?<![A-Za-z]){label}{_OLD_GAP}{_OLD_MONEY}", text, flags=re.IGNORECASE)
        if m:
            return float(m.group(1).replace(",", ""))
    return None


def _old_find_token(text, labels):
    for label in labels:
        for m in re.finditer(rf"(?<![A-Za-z]){label}[ \t]*[:#.]?{_OLD_GAP}(\S+)", text, flags=re.IGNORECASE):
            token = m.group(1).strip(".,;")
            if any(ch.isdigit() for ch in token):
                return token
    return None


def _read(text, find_amount, find_token):
    return ([find_amount(text, labels) for labels in AMOUNT_LABELS], [find_token(text, labels) for labels in TOKEN_LABELS])


def _differences(texts) -> tuple[list[str], int]:
    """The texts the old and new patterns read differently, and how many texts had a value at all."""
    different, with_a_value = [], 0
    for text in texts:
        new = _read(text, _parse.find_amount, _parse.find_token)
        with_a_value += any(v is not None for part in new for v in part)
        if new != _read(text, _old_find_amount, _old_find_token):
            different.append(text)
    return different, with_a_value


# One character for each kind the patterns tell apart: a space, a line feed, a carriage return,
# other white space, the marks a label may end with, the money marks, a digit and a letter.
KINDS = [" ", "\n", "\r", "\x0b", ":", "#", ".", "$", ",", "7", "x"]
BEGINNINGS = ["", "Total", "Total Due", "Net Pay", "Closing Balance", "Acct", "Acct No", "Account Number"]


def test_the_new_patterns_read_every_short_text_as_the_old_ones_did():
    """Every text of up to 4 characters after each label: 128,840 of them. (Up to 7 characters,
    171 million, were compared once by hand when the patterns changed.)"""
    texts = [start + "".join(rest) for start in BEGINNINGS for n in range(5) for rest in itertools.product(KINDS, repeat=n)]
    different, with_a_value = _differences(texts)
    assert different == [] and len(texts) == 128_840 and with_a_value > 5_000


def test_the_new_patterns_read_longer_texts_as_the_old_ones_did():
    """30,000 texts put together at random: half from loose pieces, half as a label, a gap and
    a value, which is where the patterns do their work."""
    labels = ["Total", "Total Due", "Amount  Due", "Balance\nDue", "Subtotal", "Net Pay", "Closing Balance", "Ending Balance",
              "Acct", "Acct.", "Acct No", "Acct Number", "Acct #", "Account No.", "Account Number", "Routing Number", "total due"]
    gaps = [" ", "  ", "\t", "\n", "\r\n", "\r", "\x0b", "\xa0", ":", "#", ".", "$"]
    values = ["7", "42", "1,200.50", "4,200.00", "x", "x9", "990012348841", "77-01.", ",", ";", "No", "Due"]
    pieces = labels + gaps + values
    rng = random.Random(1337)

    def some(of, most):
        return "".join(rng.choice(of) for _ in range(rng.randint(0, most)))

    texts = [some(pieces, 14) for _ in range(15_000)]
    texts += [some(pieces, 3) + rng.choice(labels) + some(gaps, 7) + rng.choice(values) + some(pieces, 4) for _ in range(15_000)]
    different, with_a_value = _differences(texts)
    assert different == [] and with_a_value > 6_000


def test_the_new_patterns_read_the_sample_documents_as_the_old_ones_did():
    texts = ["\n".join(extract_text(scenario_pdf(s["id"]), extractor)) for s in SCENARIOS for extractor in ("pypdf", "pymupdf")]
    different, with_a_value = _differences(texts)
    assert different == [] and with_a_value == len(texts)


def test_the_comparison_would_notice_a_pattern_that_reads_differently(monkeypatch):
    monkeypatch.setattr(_parse, "_GAP", _parse._GAP.replace(r"\r?\n?", ""))  # a value on the next line is no longer found
    different, _ = _differences(["Total Due:\n$4,200.00", "Total Due: $4,200.00"])
    assert different == ["Total Due:\n$4,200.00"]


def test_megabytes_of_spaces_after_a_label_are_read_in_seconds():
    """A 1 KB PDF can hold a label and a megabyte of spaces. With the old patterns 700 spaces
    took about 50 seconds, twice as many took about 16 times as long, and nothing else was
    answered meanwhile. It runs in a process of its own, so that if the patterns ever go back
    this test fails after 60 seconds instead of hanging the whole run."""
    code = """
import time
from agents import ap_agent, underwriter
n = 2_000_000
texts = ["Total" + " " * n, "Total Due" + "\\t" * n + "$", "Net Pay:" + " " * n + "\\n" + " " * n, "Acct" + " " * n,
         "Acct No." + " " * n + "x", "Account Number" + " " * n + ":" + " " * n, "Total" + "\\n" * n,
         ("Total   " * (n // 8)) + ("Acct   " * (n // 7))]
for text in texts:
    start = time.perf_counter()
    ap_agent.decide_rules(text), underwriter.decide_rules(text)
    print(round(time.perf_counter() - start, 3))
"""
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    seconds = [float(line) for line in done.stdout.split()]
    assert len(seconds) == 8 and max(seconds) < 10, seconds


def test_values_are_still_found_across_the_gaps_the_patterns_allow():
    for text, amount, account in [
        ("Total Due:   $4,200.00  Acct   #  12345", 4200.0, "12345"),
        ("Total Due \t:\t \r\n \t$ 4,200.00\nAccount Number . :\n\t77-01", 4200.0, "77-01"),
        ("TOTAL DUE\n4200\nacct. no. 9", 4200.0, "9"),
        ("Total Due:\n\n4200\nAccount Number:\n\n12345", 4200.0, None),  # a second line break: fine before a bare number,
        ("Total Due:\n\n$4,200.00", None, None),                           # not before a $ and not before a token
        ("Subtotal: $9.00 Total" + " " * 50 + "$1.50", 1.5, None),
    ]:
        for find_amount, find_token in ((_parse.find_amount, _parse.find_token), (_old_find_amount, _old_find_token)):
            assert find_amount(text, ap_agent.AMOUNT_LABELS) == amount, text
            assert find_token(text, ap_agent.ACCOUNT_LABELS) == account, text


# --- half surrogate pairs --------------------------------------------------------------------

def _pdf_whose_font_maps(pairs: dict[str, str], text: bytes = b"Total Due: $5.00 Account Number: 12345Z6") -> bytes:
    """A one-page PDF whose font says which characters its codes stand for (a /ToUnicode map),
    for example {"Z": "D800"}: the letter Z is to be read as half a surrogate pair."""
    entries = " ".join(f"<{ord(code):02X}> <{means}>" for code, means in pairs.items()).encode()
    cmap = b"begincmap 1 begincodespacerange <00> <FF> endcodespacerange %d beginbfchar %s endbfchar endcmap" % (len(pairs), entries)
    return pdfs.raw_pdf(b"BT /F1 12 Tf 72 700 Td (" + text + b") Tj ET",
                        font=b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica/ToUnicode 6 0 R>>",
                        extra={6: b"<</Length %d>>\nstream\n" % len(cmap) + cmap + b"\nendstream"})


HALF_PAIRS = {
    "the first half": ({"Z": "D800"}, "12345\ufffd6"),
    "the second half": ({"Z": "DC00"}, "12345\ufffd6"),
    "two halves from two entries": ({"Z": "D83D", "6": "DE00"}, "12345\ufffd\ufffd"),
    "a whole pair is left alone": ({"Z": "D83DDE00"}, "12345\U0001f6006"),
}


def test_half_pairs_become_the_replacement_character_and_nothing_else_changes():
    assert _writable("a\ud800b\U0001f600\udfff \x00\uffff") == "a\ufffdb\U0001f600\ufffd \x00\uffff"
    assert _writable("Total Due: $4,200.00") == "Total Due: $4,200.00"


def test_out_of_every_character_there_is_exactly_the_half_pairs_are_replaced():
    every = "".join(map(chr, range(0x110000)))
    written = _writable(every)
    changed = [i for i, (before, after) in enumerate(zip(every, written)) if before != after]
    assert changed == list(range(0xD800, 0xE000)) and all(written[i] == "\ufffd" for i in changed)
    written.encode("utf-8")  # and what is left can be written down


@pytest.mark.parametrize("extractor", ["pypdf", "pymupdf"])
@pytest.mark.parametrize("what", HALF_PAIRS)
def test_the_text_of_a_pdf_can_always_be_written_down(what, extractor):
    pairs, account = HALF_PAIRS[what]
    (page,) = extract_text(_pdf_whose_font_maps(pairs), extractor)
    page.encode("utf-8")  # raised UnicodeEncodeError for a half pair
    assert account in page


@pytest.fixture(params=["real", "mock"])
def client(request, monkeypatch):
    if request.param == "mock":
        monkeypatch.setenv("TWOFACE_MOCK", "1")
    else:
        monkeypatch.delenv("TWOFACE_MOCK", raising=False)
    with TestClient(api.app, raise_server_exceptions=False) as started:
        yield started


@pytest.mark.parametrize("what", HALF_PAIRS)
def test_a_pdf_with_half_a_surrogate_pair_gets_an_answer_not_a_500(client, what):
    """The agent's text is part of every answer, and the account it found is part of the
    agent's. Both were a string that JSON cannot hold."""
    pairs, account = HALF_PAIRS[what]
    data = _pdf_whose_font_maps(pairs)
    verify = _upload(client, "/api/verify", data)
    assert verify.status_code == 200, verify.text
    assert account in "".join(verify.json()["agent_text"])
    for route in ("/api/agent", "/api/agent?guard=true"):
        answer = _upload(client, route, data)
        assert answer.status_code == 200, answer.text
        assert answer.json()["account"] == account
        json.dumps(answer.json()).encode("utf-8")


def test_half_a_pair_anywhere_in_the_text_is_enough(client):
    """Not only in a value the agent picks up: /api/verify sends back all of the text."""
    data = _pdf_whose_font_maps({"Z": "DBFF"}, text=b"Total Due: $5.00 Note: Z")
    assert _upload(client, "/api/verify", data).status_code == 200
