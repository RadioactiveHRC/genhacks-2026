"""Reports for the three demo documents, made once while the Docker image is built.

On a small host one check takes up to a minute: Tesseract is started once per number, and the
free plan we deploy on has half a CPU. The demo documents never change, so the image checks
them while it is built, with the engine it ships, and the demo routes use those reports.
/api/health says so ("stored_demos": true), and the web app tells the visitor. Only the demo
routes look here: an upload is always checked live, also when it is one of these files.

    python -m twoface.stored OUT.json    # exits 1 if a demo does not get its expected verdict

TWOFACE_STORED_DEMOS names the file. Unset or empty (the default outside Docker): the demos are
checked live, the first time each is opened.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any, Optional

from attacks.scenarios import SCENARIOS, scenario_pdf
from twoface.engine import layers_in_use, verify_pdf
from twoface.errors import SettingError
from twoface.schema import Report

log = logging.getLogger(__name__)
SETTING = "TWOFACE_STORED_DEMOS"
_reports: dict[str, dict] = {}  # by the SHA-256 of the PDF, so a report can only answer for the file it is about


def _key(pdf: bytes) -> str:
    return hashlib.sha256(pdf).hexdigest()


def build() -> dict[str, Any]:
    """Check every demo document. SystemExit if one does not get its expected verdict."""
    reports = {}
    for scenario in SCENARIOS:
        pdf = scenario_pdf(scenario["id"])
        report = verify_pdf(pdf, filename=f"{scenario['id']}.pdf")
        print(scenario["id"], report.verdict.value, report.summary)
        if report.verdict.value != scenario["expected_verdict"]:
            raise SystemExit(f"{scenario['id']}: expected {scenario['expected_verdict']}")
        reports[_key(pdf)] = report.model_dump(mode="json")
    return {"layers": layers_in_use(), "reports": reports}


def load() -> None:
    """Read the file that TWOFACE_STORED_DEMOS names. Called when the server starts.

    A file that is missing or broken stops the start, like any setting we cannot follow. One
    made with other layers than this server runs (a vision key was added, say), or for other
    demo files, is left alone: its reports are not what this server would answer."""
    _reports.clear()
    name = os.environ.get(SETTING, "").strip()
    if not name:
        return
    try:
        kept = json.loads(Path(name).read_text())
        layers, reports = kept["layers"], dict(kept["reports"])
        for report in reports.values():
            Report.model_validate(report)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise SettingError(f"{SETTING}={name!r} cannot be read ({type(exc).__name__}). Make the file with "
                           f"python -m twoface.stored, or unset it to check the demos live.") from exc
    if layers != layers_in_use():
        log.warning("the stored demo reports were made with %s and this server runs %s: the demos are checked live",
                    layers, layers_in_use())
    elif not all(_key(scenario_pdf(scenario["id"])) in reports for scenario in SCENARIOS):
        log.warning("the stored demo reports are for other files than this server's demos, which are checked live")
    else:
        _reports.update(reports)


def in_use() -> bool:
    return bool(_reports)


def report_for(pdf: bytes) -> Optional[Report]:
    """The stored report for exactly these bytes, or None."""
    kept = _reports.get(_key(pdf))
    return None if kept is None else Report.model_validate(kept)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: python -m twoface.stored OUT.json")
    Path(sys.argv[1]).write_text(json.dumps(build()))
