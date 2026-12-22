"""The README's Results section must match eval/results/summary.json.

Judges read the README first. If someone reruns the benchmark and forgets to
update the README, this test fails and says which number is stale.
"""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SUMMARY = json.loads((ROOT / "eval" / "results" / "summary.json").read_text())
README = (ROOT / "README.md").read_text()


def results_section() -> str:
    match = re.search(r"^## Results\n(.*?)(?=^## )", README, re.S | re.M)
    assert match, "README.md has no '## Results' section"
    return match.group(1)


def pct(x: float) -> str:
    """Format a rate the way the README does: 100%, 87.5%, 1.8%, 0%."""
    s = f"{x * 100:.1f}"
    return (s[:-2] if s.endswith(".0") else s) + "%"


def expected_strings() -> dict[str, str]:
    h = SUMMARY["headline"]
    c = SUMMARY["corpus"]
    flips = SUMMARY["decision_flips"]
    lat = SUMMARY["latency"]
    fp = {g["category"]: g for g in SUMMARY["false_positives"]}
    benign_n = sum(g["n"] for g in fp.values())
    benign_flagged = sum(g["flagged"] for g in fp.values())
    attacks_blocked = sum(v["blocked"] for v in SUMMARY["per_vector"])
    holdout = fp["real_benign_holdout"]
    ablation = {a["layers"]: a for a in SUMMARY["ablation"]}
    return {
        "attacks blocked": f"{attacks_blocked}/{c['attack']}",
        "detection rate": pct(h["detection_rate"]),
        "holdout false alarms": f"{holdout['flagged']}/{holdout['n']}",
        "holdout false-alarm rate": pct(h["false_positive_rate_holdout"]),
        "all-benign false alarms": f"{benign_flagged}/{benign_n}",
        "all-benign false-alarm rate": pct(h["false_positive_rate"]),
        "harmful without TwoFace": f"{pct(flips['raw']['rate'])} ({flips['raw']['harmful']}/{flips['raw']['n']})",
        "harmful with TwoFace": f"{flips['guarded']['harmful']}/{flips['guarded']['n']}",
        "field recovery": pct(h["field_recovery"]),
        "median speed": f"{lat['median_sec_per_page']:.1f} s per page",
        "peak memory": f"{round(lat['peak_rss_mb'])} MB",
        "Layer 1 detection": pct(ablation["1"]["detection_rate"]),
        "Layer 1 false alarms": pct(ablation["1"]["false_positive_rate"]),
    }


def test_readme_results_match_summary():
    section = results_section()
    stale = {name: want for name, want in expected_strings().items() if want not in section}
    assert not stale, (
        "README.md Results section is out of date with eval/results/summary.json. "
        f"Missing: {stale}"
    )


def test_readme_cites_the_report():
    assert "eval/results/report.md" in results_section()
