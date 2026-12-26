# Checks that the Devpost drafts match the benchmark results.
"""The numbers in docs/devpost/ must match eval/results/summary.json.

docs/HANDOFF.md asks that the speed and memory figures change in the README and
in the Devpost drafts together. test_readme_numbers.py holds the README; this
test holds the drafts that judges read on the project page and hear in the video.

Checked: every "N s per page" and every peak-memory "N MB" in the drafts, and that
the project page and the judge Q&A each state the harmful-action rates and the
layer ablation with the current values. Not checked: the prose around them.
"""
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DEVPOST = ROOT / "docs" / "devpost"
DRAFTS = ("PROJECT_PAGE.md", "JUDGE_QA.md", "VIDEO_SCRIPT.md")
# Drafts that must state the headline numbers (the video script may round or skip them).
MUST_STATE = ("PROJECT_PAGE.md", "JUDGE_QA.md")

SPEED = re.compile(r"(\d+(?:\.\d+)?) s per page")
PEAK = re.compile(r"peak(?: memory was| of)?\s*\**(\d+) MB")


def pct(x: float) -> str:
    """Format a rate the way the drafts do: 100%, 87.5%, 1.8%, 0%."""
    return f"{x * 100:.1f}".removesuffix(".0") + "%"


@pytest.fixture(scope="module")
def summary() -> dict:
    return json.loads((ROOT / "eval" / "results" / "summary.json").read_text(encoding="utf-8"))


def read(name: str) -> str:
    path = DEVPOST / name
    if not path.exists():
        pytest.skip(f"{path.relative_to(ROOT)} not present")
    return path.read_text(encoding="utf-8").replace("**", "")


@pytest.mark.parametrize("name", DRAFTS)
def test_speed_and_memory_match(summary, name):
    text = read(name)
    lat = summary["latency"]
    want_speed = f"{lat['median_sec_per_page']:.1f}"
    want_peak = str(round(lat["peak_rss_mb"]))
    stale = [f"'{m} s per page' (summary.json: {want_speed})" for m in SPEED.findall(text) if m != want_speed]
    stale += [f"peak '{m} MB' (summary.json: {want_peak})" for m in PEAK.findall(text) if m != want_peak]
    assert not stale, f"docs/devpost/{name} is out of date: " + "; ".join(stale)


@pytest.mark.parametrize("name", MUST_STATE)
def test_headline_numbers_stated(summary, name):
    text = read(name)
    raw = summary["decision_flips"]["raw"]
    ablation = {a["layers"]: a for a in summary["ablation"]}
    want = [
        pct(raw["rate"]),
        f"{raw['harmful']} of {raw['n']}",
        pct(ablation["1"]["false_positive_rate"]),
        pct(ablation["1,2"]["detection_rate"]),
        pct(ablation["1,2"]["false_positive_rate"]),
    ]
    missing = [w for w in want if w not in text]
    assert not missing, (f"docs/devpost/{name} does not state {missing} from eval/results/summary.json: "
                         "copy the new values in")


def test_upload_time_limit_matches_the_image():
    limit = re.search(r"TWOFACE_SANDBOX_SECONDS=(\d+)", (ROOT / "Dockerfile").read_text(encoding="utf-8")).group(1)
    stated = re.findall(r"killed past \d+ MB or (\d+) seconds", read("JUDGE_QA.md"))
    assert stated == [limit], f"JUDGE_QA.md says {stated} seconds; the Dockerfile sets {limit}"
