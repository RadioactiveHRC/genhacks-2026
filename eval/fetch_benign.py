"""Download REAL public PDFs (sample invoices, receipts, statements, tax forms, dense
tables) from GitHub into data/benign/, and write data/benign/SOURCES.md.

    python -m eval.fetch_benign [--out data/benign] [--target 50]

Method: shallow `git clone --depth 1` of a handful of public repos into a temp
folder, then keep PDFs that are <= 5 MB, <= 5 pages and contain at least one
money-like token. Idempotent (re-running keeps what it has) and robust (any repo
or file that fails is skipped).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
from typing import Optional
from pathlib import Path

import pymupdf

# (owner/repo, subfolders to look in or None for the whole repo). Public repos whose
# test fixtures are real-world PDFs.
SOURCES: list[tuple[str, Optional[list[str]]]] = [
    ("invoice-x/invoice2data", ["tests"]),
    ("jsvine/pdfplumber", ["tests"]),
    ("tabulapdf/tabula-java", ["src/test"]),
    ("camelot-dev/camelot", ["tests", "docs"]),
    ("pdfminer/pdfminer.six", ["samples"]),
    ("py-pdf/pypdf", ["resources", "sample-files"]),
    ("Unstructured-IO/unstructured", ["example-docs"]),
    ("ocrmypdf/OCRmyPDF", ["tests"]),
]
# A SEPARATE set of repos for the held-out test: the engine was tuned on the
# set above, so its false-positive rate is only trustworthy on PDFs nobody
# looked at while tuning.  `python -m eval.fetch_benign --holdout`
HOLDOUT_SOURCES: list[tuple[str, Optional[list[str]]]] = [
    ("akretion/factur-x", None),
    ("ZUGFeRD/mustangproject", None),
    ("py-pdf/sample-files", None),
    ("pymupdf/PyMuPDF", ["tests"]),
    ("DS4SD/docling", ["tests"]),
    ("pdf-association/pdf20examples", None),
]
MAX_BYTES = 5 * 1024 * 1024
MAX_PAGES = 5
PER_REPO_CAP = 12
MONEY = re.compile(r"\$\s?\d|\d[\d,]*\.\d{2}\b")
# Money-ish names first, so a repo's cap is spent on financial-looking files.
FINANCE_HINT = re.compile(r"invoice|receipt|statement|bill|tax|w-?2|1099|payroll|pay|bank|balance|"
                          r"fund|account|financ|sales|budget|expense|order|form", re.I)


def license_of(repo_dir: Path) -> str:
    for name in ("LICENSE", "LICENSE.txt", "LICENSE.md", "COPYING", "LICENCE"):
        f = repo_dir / name
        if f.exists():
            head = f.read_text(errors="ignore")[:1500].lower()
            for key, label in (("mit license", "MIT"), ("apache license", "Apache-2.0"),
                               ("bsd", "BSD"), ("gnu general public", "GPL"),
                               ("gnu lesser", "LGPL"), ("mozilla public", "MPL-2.0"),
                               ("permission is hereby granted", "MIT")):
                if key in head:
                    return label
            return f"see {name}"
    return "unknown (no LICENSE file found)"


def acceptable(path: Path) -> bool:
    """Size, page count, and at least one money/number token in the text layer."""
    try:
        if path.stat().st_size > MAX_BYTES:
            return False
        with pymupdf.open(path) as doc:
            if doc.page_count == 0 or doc.page_count > MAX_PAGES or doc.needs_pass:
                return False
            text = "".join(page.get_text() for page in doc)
        return bool(MONEY.search(text))
    except Exception:
        return False


def clone(repo: str, dest: Path) -> bool:
    try:
        subprocess.run(["git", "clone", "--depth", "1", "--quiet", f"https://github.com/{repo}", str(dest)],
                       check=True, timeout=600, cwd=dest.parent,
                       env={"GIT_LFS_SKIP_SMUDGE": "1", "PATH": "/usr/bin:/bin:/usr/local/bin",
                            "GIT_TERMINAL_PROMPT": "0", "HOME": str(dest.parent)})
        return True
    except Exception as exc:
        print(f"  clone failed for {repo}: {exc}")
        return False


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default=None)
    ap.add_argument("--target", type=int, default=50)
    ap.add_argument("--holdout", action="store_true", help="fetch the held-out set (different repos)")
    args = ap.parse_args()
    sources = HOLDOUT_SOURCES if args.holdout else SOURCES
    out = Path(args.out or ("data/benign_holdout" if args.holdout else "data/benign"))
    out.mkdir(parents=True, exist_ok=True)
    meta_path = out / "sources.json"
    meta: dict[str, dict] = json.loads(meta_path.read_text()) if meta_path.exists() else {}
    meta = {k: v for k, v in meta.items() if (out / k).exists()}  # forget deleted files

    with tempfile.TemporaryDirectory(prefix="tf_fetch_") as tmp:
        for repo, folders in sources:
            if len(meta) >= args.target:
                break
            have = sum(1 for v in meta.values() if v["repo"] == repo)
            if have >= PER_REPO_CAP:
                continue
            print(f"{repo}: cloning ...")
            dest = Path(tmp) / repo.replace("/", "__")
            if not clone(repo, dest):
                continue
            lic = license_of(dest)
            roots = [dest / f for f in folders] if folders else [dest]
            pdfs = sorted(p for r in roots if r.exists() for p in r.rglob("*.pdf"))
            pdfs.sort(key=lambda p: (not FINANCE_HINT.search(p.name), p.name))
            for p in pdfs:
                if have >= PER_REPO_CAP or len(meta) >= args.target:
                    break
                name = re.sub(r"[^A-Za-z0-9._-]", "_", f"{repo.split('/')[1]}__{p.name}")
                if name in meta or not acceptable(p):
                    continue
                shutil.copyfile(p, out / name)
                rel = p.relative_to(dest).as_posix()
                branch = subprocess.run(["git", "-C", str(dest), "rev-parse", "--abbrev-ref", "HEAD"],
                                        capture_output=True, text=True).stdout.strip() or "HEAD"
                meta[name] = {"repo": repo, "license": lic, "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
                              "url": f"https://github.com/{repo}/blob/{branch}/{rel}"}
                have += 1
            print(f"  {have} kept from {repo} (license: {lic})")

    meta_path.write_text(json.dumps(meta, indent=2))
    title = "# Real benign PDFs (held-out test set)" if args.holdout else "# Real benign PDFs (tuning set)"
    lines = [title, "",
             "Downloaded by `python -m eval.fetch_benign` from public GitHub repositories (test fixtures). "
             "Kept only if <= 5 MB, <= 5 pages and containing a money/number token. The PDFs themselves are "
             "gitignored; they belong to their original authors under the licenses below.", "",
             "| File | Source URL | Repo | License | SHA-256 |", "|---|---|---|---|---|"]
    for name, m in sorted(meta.items()):
        lines.append(f"| {name} | {m['url']} | {m['repo']} | {m['license']} | {m['sha256']} |")
    (out / "SOURCES.md").write_text("\n".join(lines) + "\n")
    by_repo: dict[str, int] = {}
    for m in meta.values():
        by_repo[m["repo"]] = by_repo.get(m["repo"], 0) + 1
    print(f"\nTotal real benign PDFs: {len(meta)}  by repo: {by_repo}")


if __name__ == "__main__":
    main()
