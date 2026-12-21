"""Command line: check PDFs before an AI agent acts on them.

    python -m twoface samples/poisoned-invoice.pdf
    python -m twoface --json invoice.pdf > report.json
    python -m twoface --no-vision *.pdf       # never call the Layer 3 vision model

Exit code: 0 = every file PASS, 1 = at least one REVIEW, 2 = at least one BLOCK,
3 = a file could not be checked, or the command line was wrong. Handy as a CI or
pipeline gate: only 0 means every file was checked and passed.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Optional, Sequence

from .errors import TwoFaceError

EXIT = {"PASS": 0, "REVIEW": 1, "BLOCK": 2}
EXIT_ERROR = 3
MARK = {"PASS": "PASS  ", "REVIEW": "REVIEW", "BLOCK": "BLOCK "}


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):
        # argparse exits with 2 on a bad command line. Here 2 means BLOCK, so a typo in a
        # pipeline would look like a poisoned document. Use the "could not check" code.
        self.print_usage(sys.stderr)
        self.exit(EXIT_ERROR, f"{self.prog}: error: {message}\n")


def _page_shows(f) -> str:
    if f.human_sees is not None:
        return f"human sees {f.human_sees!r}"
    # No readable value. HIDDEN means the page shows nothing there; REVIEW means something
    # may be printed but could not be read, which is not the same claim.
    return "nothing is visible on the page" if f.status.value == "HIDDEN" else "the page could not be read here"


def _fmt(report, verbose: bool, ocr_ran: bool) -> str:
    v = report.verdict.value
    if v == "PASS" and not ocr_ran:
        # The engine's own summary says the fields "match what a human sees". Nobody looked.
        lines = [f"[NO OCR] {report.filename}  not checked against the page: OCR is switched off "
                 "(TWOFACE_LAYERS), so only the PDF's structure was examined."]
    else:
        lines = [f"[{MARK[v]}] {report.filename}  risk {report.risk}/100  {report.summary}"]
    for f in report.fields:
        if f.status.value == "MATCH" and not verbose:
            continue
        why = f" [{f.attack_type}]" if f.attack_type else ""
        lines.append(f"    {f.status.value:<8} {f.name}: agent reads {f.agent_reads!r}, {_page_shows(f)}{why}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = _Parser(prog="python -m twoface",
                description="Flag PDFs whose numbers an AI agent reads differ from what humans see.")
    p.add_argument("pdfs", nargs="+", help="PDF files to check")
    p.add_argument("--json", action="store_true", help="print the full Report JSON (a list when several files)")
    p.add_argument("--no-vision", action="store_true", help="skip the Layer 3 vision tiebreaker")
    p.add_argument("-v", "--verbose", action="store_true", help="also list fields that match")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    from .engine import verify_pdf  # imported here so --help and usage errors don't load PyMuPDF

    worst, reports, ocr_was_off = 0, [], False
    for path in args.pdfs:
        try:
            report = verify_pdf(path, use_vision=False if args.no_vision else None)
        except TwoFaceError as e:
            print(f"[ERROR ] {path}: {e}", file=sys.stderr)
            worst = max(worst, EXIT_ERROR)
            continue
        code = EXIT[report.verdict.value]
        ocr_ran = "layer2" in report.layers_used
        if not ocr_ran:
            # TWOFACE_LAYERS (the benchmark's ablation switch) turned OCR off, so nothing
            # compared the text with the pixels. A PASS from that run is not a pass: a font
            # that draws one digit as another leaves no structural trace.
            ocr_was_off = True
            code = max(code, EXIT["REVIEW"])
        worst = max(worst, code)
        if args.json:
            reports.append(report.model_dump(mode="json"))
        else:
            print(_fmt(report, args.verbose, ocr_ran))
    if ocr_was_off:
        print("warning: TWOFACE_LAYERS turned OCR off, so the text was not compared with the page. "
              "The exit code is at least 1; unset TWOFACE_LAYERS for a real check.", file=sys.stderr)
    if args.json:
        out = reports[0] if len(reports) == 1 and len(args.pdfs) == 1 else reports
        print(json.dumps(out, indent=2))
    return worst


if __name__ == "__main__":
    sys.exit(main())
