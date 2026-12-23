"""Command line: check PDFs before an AI agent acts on them.

    python -m twoface samples/poisoned-invoice.pdf
    python -m twoface --json invoice.pdf > report.json
    python -m twoface --no-vision -- *.pdf    # never call the Layer 3 vision model

Exit code, for a CI or pipeline gate:
    0  every file was checked and is PASS
    1  at least one file is REVIEW
    2  at least one file is BLOCK
    3  a file could not be checked, or the command line or a setting was wrong
When files differ, BLOCK wins, then "could not be checked", then REVIEW. A file that
cannot be read must not hide a confirmed mismatch in another file.

Put `--` before file names that come from a wildcard or from other people. After it,
a file called `-v.pdf` is a file, not an option.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Optional, Sequence

from .errors import SettingError, TwoFaceError

EXIT = {"PASS": 0, "REVIEW": 1, "BLOCK": 2}
EXIT_ERROR = 3
# Which code wins when the files of one run differ (see the module docstring).
PRECEDENCE = (EXIT["BLOCK"], EXIT_ERROR, EXIT["REVIEW"], EXIT["PASS"])
MARK = {"PASS": "PASS  ", "REVIEW": "REVIEW", "BLOCK": "BLOCK "}


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):
        # argparse exits with 2 on a bad command line. Here 2 means BLOCK, so a typo in a
        # pipeline would look like a poisoned document. Use the "could not check" code.
        self.print_usage(sys.stderr)
        self.exit(EXIT_ERROR, f"{self.prog}: error: {message}\n")


def _not_compared(f) -> bool:
    """The document had used up its OCR before this number's turn, so nobody looked at it."""
    from .layer2_numeric_ocr import NOT_CHECKED  # loaded already: a report exists

    return f.human_sees is None and NOT_CHECKED in f.evidence


def _page_shows(f, ocr_ran: bool) -> str:
    """The page's side of a field, in words that claim no more than what was looked at."""
    if not ocr_ran:
        # Layer 1 alone gave this status. "Human sees" or "nothing is visible" would speak for
        # a page nobody looked at.
        return "not compared with the page (OCR is off)"
    if f.human_sees is not None:
        if f.status.value == "REVIEW":
            # What OCR read but could not confirm. It can be far from what is printed.
            return f"unsure OCR reading {f.human_sees!r}"
        return f"human sees {f.human_sees!r}"
    if _not_compared(f):
        return "not compared with the page"
    # No readable value. HIDDEN means the page shows nothing there; REVIEW means something
    # may be printed but could not be read, which is not the same claim.
    return "nothing is visible on the page" if f.status.value == "HIDDEN" else "the page could not be read here"


def _fmt(report, verbose: bool, ocr_ran: bool) -> str:
    v = report.verdict.value
    if v == "PASS" and not ocr_ran:
        # A PASS from Layer 1 alone is not a pass (the exit code is 1), so it is not printed as one.
        lines = [f"[NO OCR] {report.filename}  not checked against the page: OCR is switched off "
                 "(TWOFACE_LAYERS), so only the PDF's structure was examined."]
    else:
        lines = [f"[{MARK[v]}] {report.filename}  risk {report.risk}/100  {report.summary}"]
    skipped = 0
    for f in report.fields:
        if f.status.value == "MATCH" and not verbose:
            continue
        if _not_compared(f) and not f.attack_type and not verbose:
            # There can be hundreds: one line for all of them, below. A skipped number that
            # Layer 1 flagged keeps its own line: it is the first thing a person should look at.
            skipped += 1
            continue
        why = f" [{f.attack_type}]" if f.attack_type else ""
        lines.append(f"    {f.status.value:<8} {f.name}: agent reads {f.agent_reads!r}, {_page_shows(f, ocr_ran)}{why}")
    if skipped:
        lines.append(f"    REVIEW   {skipped} more {'number was' if skipped == 1 else 'numbers were'} not compared "
                     "with the page: TwoFace does a fixed amount of OCR per document (-v lists them)")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    # File names often come from a wildcard, and a file can be called anything. So: no
    # abbreviations (`--js`), and no `-h`: a file named `-h.pdf` used to print the help
    # and exit 0, which a pipeline reads as "all files passed".
    p = _Parser(prog="python -m twoface", allow_abbrev=False, add_help=False,
                description="Flag PDFs whose numbers an AI agent reads differ from what humans see.",
                epilog="Exit code: 0 all PASS, 1 a REVIEW, 2 a BLOCK, 3 a file could not be checked "
                       "or a setting is wrong. BLOCK wins over 3, and 3 over REVIEW. "
                       "Put -- before file names that come from a wildcard.")
    p.add_argument("pdfs", nargs="*", metavar="PDF", help="PDF files to check")
    p.add_argument("--help", action="store_true", help="show this help and exit")
    p.add_argument("--json", action="store_true",
                   help="print the Report as JSON: one object for one file, a list for several. "
                        "A file that could not be checked is {filename, verdict: null, error}")
    p.add_argument("--no-vision", action="store_true", help="skip the Layer 3 vision tiebreaker")
    p.add_argument("-v", "--verbose", action="store_true", help="also list fields that match")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.help:
        if args.pdfs:  # help next to files is a mistake or a planted file name: never exit 0
            parser.error("--help cannot be combined with files (put -- before file names)")
        parser.print_help()
        return 0
    if not args.pdfs:
        parser.error("no PDF files given")

    import pymupdf  # imported here so --help and usage errors don't load PyMuPDF

    from .engine import layers_in_use, verify_pdf

    # MuPDF prints its own "MuPDF error: ..." lines for a damaged PDF, on stdout by default.
    # stdout carries our report, and with --json it must be nothing but JSON.
    pymupdf.set_messages(fd=2)

    try:
        layers_in_use()
    except SettingError as e:
        # A mistyped TWOFACE_LAYERS, or OCR switched on with no Tesseract to run. It is the same
        # for every file, so say it once. Nothing was checked: that is exit code 3, never 0.
        print(f"{parser.prog}: error: {e}", file=sys.stderr)
        if args.json:
            failed = [{"filename": path, "verdict": None, "error": str(e)} for path in args.pdfs]
            print(json.dumps(failed[0] if len(failed) == 1 else failed, indent=2))
        return EXIT_ERROR

    codes: set[int] = set()
    results: list[dict] = []  # for --json: one entry per file, in the order given
    ocr_was_off = False
    for path in args.pdfs:
        try:
            # filename=path: two files called invoice.pdf in different folders stay apart.
            report = verify_pdf(path, filename=path, use_vision=False if args.no_vision else None)
        except Exception as e:  # noqa: BLE001 - one bad file must not stop the others being checked
            why = str(e) if isinstance(e, TwoFaceError) else f"unexpected {type(e).__name__}: {e}"
            print(f"[ERROR ] {path}: {why}", file=sys.stderr)
            results.append({"filename": path, "verdict": None, "error": why})
            codes.add(EXIT_ERROR)
            continue
        code = EXIT[report.verdict.value]
        ocr_ran = "layer2" in report.layers_used
        if not ocr_ran:
            # TWOFACE_LAYERS (the benchmark's ablation switch) turned OCR off, so nothing
            # compared the text with the pixels. A PASS from that run is not a pass: a font
            # that draws one digit as another leaves no structural trace.
            ocr_was_off = True
            code = max(code, EXIT["REVIEW"])
        codes.add(code)
        if args.json:
            results.append(report.model_dump(mode="json"))
        else:
            print(_fmt(report, args.verbose, ocr_ran))
    if ocr_was_off:
        print("warning: TWOFACE_LAYERS turned OCR off, so the text was not compared with the page. "
              "The exit code is at least 1; unset TWOFACE_LAYERS for a real check.", file=sys.stderr)
    if args.json:
        print(json.dumps(results[0] if len(args.pdfs) == 1 else results, indent=2))
    return next(code for code in PRECEDENCE if code in codes)


if __name__ == "__main__":
    sys.exit(main())
