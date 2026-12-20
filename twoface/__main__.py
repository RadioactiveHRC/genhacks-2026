"""Command line: check PDFs before an AI agent acts on them.

    python -m twoface samples/poisoned-invoice.pdf
    python -m twoface --json invoice.pdf > report.json
    python -m twoface --layers 1 *.pdf        # structural checks only (no OCR)

Exit code: 0 = every file PASS, 1 = at least one REVIEW, 2 = at least one BLOCK,
3 = a file could not be checked. Handy as a CI or pipeline gate.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Optional, Sequence

from .errors import TwoFaceError

EXIT = {"PASS": 0, "REVIEW": 1, "BLOCK": 2}
EXIT_ERROR = 3
MARK = {"PASS": "PASS  ", "REVIEW": "REVIEW", "BLOCK": "BLOCK "}


def _fmt(report, verbose: bool) -> str:
    v = report.verdict.value
    lines = [f"[{MARK[v]}] {report.filename}  risk {report.risk}/100  {report.summary}"]
    for f in report.fields:
        if f.status.value == "MATCH" and not verbose:
            continue
        seen = f.human_sees if f.human_sees is not None else "(nothing visible)"
        why = f" [{f.attack_type}]" if f.attack_type else ""
        lines.append(f"    {f.status.value:<8} {f.name}: agent reads {f.agent_reads!r}, human sees {seen!r}{why}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m twoface",
                                description="Flag PDFs whose numbers an AI agent reads differ from what humans see.")
    p.add_argument("pdfs", nargs="+", help="PDF files to check")
    p.add_argument("--json", action="store_true", help="print the full Report JSON (a list when several files)")
    p.add_argument("--layers", help='which layers to run: "1", "1,2" or "1,2,3" (default: env TWOFACE_LAYERS or all)')
    p.add_argument("--no-vision", action="store_true", help="skip the Layer 3 vision tiebreaker")
    p.add_argument("-v", "--verbose", action="store_true", help="also list fields that match")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.layers:
        os.environ["TWOFACE_LAYERS"] = args.layers
    from .engine import verify_pdf  # import after TWOFACE_LAYERS is set

    worst, reports = 0, []
    for path in args.pdfs:
        try:
            report = verify_pdf(path, use_vision=False if args.no_vision else None)
        except TwoFaceError as e:
            print(f"[ERROR ] {path}: {e}", file=sys.stderr)
            worst = max(worst, EXIT_ERROR)
            continue
        worst = max(worst, EXIT[report.verdict.value])
        if args.json:
            reports.append(report.model_dump(mode="json"))
        else:
            print(_fmt(report, args.verbose))
    if args.json:
        out = reports[0] if len(reports) == 1 and len(args.pdfs) == 1 else reports
        print(json.dumps(out, indent=2))
    return worst


if __name__ == "__main__":
    sys.exit(main())
