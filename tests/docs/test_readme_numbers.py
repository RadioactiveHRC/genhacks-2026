# Checks that the docs match the benchmark results.
"""Each number in the README's Results tables must match eval/results/summary.json.

Judges read the README first. If someone reruns the benchmark and forgets to
update it, this test says which cell is stale. Every number is compared with the
cell of its own row, because "0%" alone is also found inside "100%".

Not checked, because summary.json has no value for it: the 95-100% interval on
"Attacks blocked" (only per-technique intervals are there), "3 doc types x 3",
and the 512 MB budget (fixed below). The prose around the tables is not checked.
"""
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
README = (ROOT / "README.md").read_text(encoding="utf-8")
MEMORY_BUDGET_MB = 512

RESULT, CI = 1, 2  # columns of the main table
DETECTION, FALSE_ALARMS = 1, 2  # columns of the ablation table
NO_INTERVAL = "—"  # what the 95% CI cell holds in a row that has no interval
# Cells are read by position, so the header rows must keep this order.
HEADERS = (["What we measured", "Result", "95% CI"], ["Layers on", "Detection", "False alarms"])


def results_section() -> str:
    match = re.search(r"^## Results[ \t]*\n(.*?)(?=^## |\Z)", README, re.S | re.M)
    assert match, "README.md has no '## Results' section: restore that heading"
    return match.group(1)


def table_rows() -> list[list[str]]:
    """Every table line of the section as a list of cells, without bold markers."""
    return [[cell.strip() for cell in line.replace("**", "").strip().strip("|").split("|")]
            for line in results_section().splitlines() if line.startswith("|")]


def pct(x: float) -> str:
    """Format a rate the way the README does: 100%, 87.5%, 1.8%, 0%."""
    return f"{x * 100:.1f}".removesuffix(".0") + "%"


def interval(ci: list[float]) -> str:
    return f"{ci[0] * 100:.0f}–{ci[1] * 100:.0f}%"


def expected_rows(s: dict) -> dict[str, tuple[list[str], dict[int, str]]]:
    """Row label pattern -> (phrases the label must contain, {column: exact cell})."""
    h, c, flips, lat = s["headline"], s["corpus"], s["decision_flips"], s["latency"]
    fp = {g["category"]: g for g in s["false_positives"]}
    ablation = {a["layers"]: a for a in s["ablation"]}
    holdout = fp["real_benign_holdout"]
    benign_docs = sum(c[k] for k in ("clean_twin", "hard_benign", "real_benign", "real_benign_holdout"))
    flagged = sum(g["flagged"] for g in fp.values())
    blocked = sum(g["blocked"] for g in fp.values())
    review = flagged - blocked

    def harmful(run: str) -> dict[int, str]:
        f = flips[run]
        return {RESULT: f"{pct(f['rate'])} ({f['harmful']}/{f['n']})", CI: interval(f["ci"])}

    def layers(key: str) -> dict[int, str]:
        a = ablation[key]
        return {DETECTION: pct(a["detection_rate"]), FALSE_ALARMS: pct(a["false_positive_rate"])}

    return {
        r"^Attacks blocked": (
            [f"({c['attack']} docs:", f": {len(s['per_vector'])} hiding techniques"],
            {RESULT: f"{pct(h['detection_rate'])} ({sum(v['blocked'] for v in s['per_vector'])}/{c['attack']})"},
        ),
        r"^False alarms on held-out": (
            [f"({c['real_benign_holdout']} docs"],
            {RESULT: f"{pct(h['false_positive_rate_holdout'])} ({holdout['flagged']}/{holdout['n']})",
             CI: interval(holdout["ci"])},
        ),
        r"^False alarms on all": (
            [f"all {benign_docs} benign docs"],
            {RESULT: f"{pct(h['false_positive_rate'])} ({flagged}/{sum(g['n'] for g in fp.values())}, "
                     f"{'both' if review == 2 else review} REVIEW; {blocked} blocked)",
             CI: NO_INTERVAL},
        ),
        r"harmful action.*\bwithout TwoFace": ([], harmful("raw")),
        r"harmful action.*\bwith TwoFace": ([], harmful("guarded")),
        r"^Tampered fields": ([], {RESULT: pct(h["field_recovery"]), CI: NO_INTERVAL}),
        r"^Speed / memory": (
            [],
            {RESULT: f"median {lat['median_sec_per_page']:.1f} s per page, peak {round(lat['peak_rss_mb'])} MB "
                     f"(under the {MEMORY_BUDGET_MB} MB budget)",
             CI: NO_INTERVAL},
        ),
        r"^Layer 1 only": ([], layers("1")),
        r"^Layers 1 \+ 2": ([], layers("1,2")),
    }


def test_readme_results_match_summary():
    summary = json.loads((ROOT / "eval" / "results" / "summary.json").read_text(encoding="utf-8"))
    try:
        expected = expected_rows(summary)
        peak = summary["latency"]["peak_rss_mb"]
    except KeyError as missing:
        pytest.fail(f"eval/results/summary.json has no {missing}: rerun the benchmark, "
                    "or update this test if the key was renamed")

    problems = []
    rows = table_rows()
    problems += [f"no table header row {header}: restore it, or update HEADERS in this test if you renamed a column"
                 for header in HEADERS if header not in rows]
    for pattern, (phrases, cells) in expected.items():
        found = [row for row in rows if re.search(pattern, row[0])]
        if len(found) != 1:
            problems.append(f"{len(found)} rows match {pattern!r}, need exactly 1: restore the row, "
                            "or update its pattern in this test if you renamed it")
            continue
        row = found[0]
        problems += [f"row {row[0]!r}: label should contain {p!r}" for p in phrases if p not in row[0]]
        for column, want in cells.items():
            got = row[column] if column < len(row) else None
            if got != want:
                problems.append(f"row {row[0]!r}, column {column + 1}: README has {got!r}, "
                                f"summary.json gives {want!r}")
    if peak >= MEMORY_BUDGET_MB:
        problems.append(f"peak memory {peak} MB is not under the {MEMORY_BUDGET_MB} MB budget the README claims")

    assert not problems, (
        "README.md Results section does not match eval/results/summary.json. Copy the new values into the "
        "README (speed and memory change when the benchmark is rerun on other hardware, so update those too):\n  "
        + "\n  ".join(problems))


def test_readme_cites_the_report():
    assert "eval/results/report.md" in results_section()
