"""Download the REAL public PDFs of the benchmark (sample invoices, receipts, statements, tax
forms, dense tables) from GitHub into data/benign/, or the held-out ones into data/benign_holdout/.

    python -m eval.fetch_benign [--holdout] [--out FOLDER]

SOURCES.md in that folder is the list: for each file, a link to one fixed commit and its SHA-256.
This downloads exactly those files and checks each one, so everybody measures the same PDFs. (It
used to take the newest version of each repository. One of them changed, and a CI run on 2026-12-23
measured another held-out file than the listed one, without a word.)

    python -m eval.fetch_benign --choose [--holdout] [--out FOLDER] [--target 50]

makes a new list, the way both lists were made on 2026-12-16: a shallow `git clone` of a handful of
public repos, then the PDFs that are <= 5 MB, <= 5 pages and contain at least one money-like token.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import subprocess
import tempfile
from typing import Optional
from pathlib import Path

import pymupdf

GITHUB = "https://github.com"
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
# looked at while tuning.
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
# One line of SOURCES.md. A link to a branch does not match: what it leads to can change.
ROW = re.compile(r"^\| (?P<name>[A-Za-z0-9._-]+\.pdf) \| https://github\.com/(?P<repo>[^/|]+/[^/|]+)/blob/(?P<commit>[0-9a-f]{40})/"
                 r"(?P<path>[^|]+) \| (?P=repo) \| (?P<license>[^|]+) \| (?P<sha256>[0-9a-f]{64}) \|$")


def git(cwd: Path, *args: str) -> str:
    """Run git without the user's own settings, and without ever asking for a password."""
    env = {"GIT_LFS_SKIP_SMUDGE": "1", "PATH": "/usr/bin:/bin:/usr/local/bin", "GIT_TERMINAL_PROMPT": "0", "HOME": str(cwd)}
    return subprocess.run(["git", *args], check=True, timeout=600, cwd=cwd, env=env, stdout=subprocess.PIPE, text=True).stdout


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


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


def read_list(text: str) -> list[dict[str, str]]:
    """The files a SOURCES.md names. A line that cannot be read is an error, not one file less."""
    lines = [line for line in text.splitlines() if line.startswith("| ")][1:]  # the first is the header
    rows = [ROW.match(line) for line in lines]
    bad = [line for line, row in zip(lines, rows) if not row]
    if bad or not rows:
        raise SystemExit(f"SOURCES.md: {'cannot read this line: ' + bad[0] if bad else 'no file is listed'}")
    return [row.groupdict() for row in rows if row]


def write_list(files: list[dict[str, str]], holdout: bool) -> str:
    lines = ["# Real benign PDFs (held-out test set)" if holdout else "# Real benign PDFs (tuning set)", "",
             "Public test fixtures from GitHub. `python -m eval.fetch_benign` downloads exactly these files, from the "
             "commits in the links, and checks each SHA-256. Chosen on size (<= 5 MB, <= 5 pages) and for containing a "
             "money/number token. The PDFs themselves are gitignored; they belong to their original authors under the "
             "licenses below.", "",
             "| File | Source URL | Repo | License | SHA-256 |", "|---|---|---|---|---|"]
    for f in sorted(files, key=lambda f: f["name"]):
        url = f"https://github.com/{f['repo']}/blob/{f['commit']}/{f['path']}"
        lines.append(f"| {f['name']} | {url} | {f['repo']} | {f['license']} | {f['sha256']} |")
    return "\n".join(lines) + "\n"


def download(files: list[dict[str, str]], out: Path) -> None:
    """Put exactly the listed files into `out`; the ones already there and right are kept."""
    out.mkdir(parents=True, exist_ok=True)
    missing: dict[tuple[str, str], list[dict[str, str]]] = {}
    for f in files:
        here = out / f["name"]
        if not (here.is_file() and sha256(here) == f["sha256"]):
            missing.setdefault((f["repo"], f["commit"]), []).append(f)
    with tempfile.TemporaryDirectory(prefix="tf_fetch_") as tmp:
        for i, ((repo, commit), wanted) in enumerate(missing.items()):
            print(f"{repo}: {len(wanted)} files at {commit[:7]} ...", flush=True)
            dest = Path(tmp) / str(i)
            dest.mkdir()
            try:
                git(dest, "init", "--quiet")
                git(dest, "remote", "add", "origin", f"{GITHUB}/{repo}")
                # blob:none leaves the contents out of the fetch; the checkout then gets only these files.
                git(dest, "fetch", "--quiet", "--depth", "1", "--filter=blob:none", "origin", commit)
                git(dest, "--literal-pathspecs", "checkout", "--quiet", "FETCH_HEAD", "--", *[f["path"] for f in wanted])
            except (OSError, subprocess.SubprocessError) as exc:  # never go on with fewer files
                raise SystemExit(f"{repo}: could not download commit {commit[:7]}: {exc}") from exc
            for f in wanted:
                if sha256(dest / f["path"]) != f["sha256"]:
                    raise SystemExit(f"{f['name']}: the file at {repo} {commit[:7]} is not the listed one (its SHA-256 differs)")
                shutil.copyfile(dest / f["path"], out / f["name"])
    extra = sorted({p.name for p in out.glob("*.pdf")} - {f["name"] for f in files})
    if extra:
        raise SystemExit(f"{out} also holds PDFs that are not on the list, and the benchmark reads every PDF there. "
                         f"Move them away: {', '.join(extra)}")
    print(f"{len(files)} real PDFs in {out}, each with the SHA-256 that SOURCES.md lists")


def choose(sources: list[tuple[str, Optional[list[str]]]], out: Path, target: int) -> list[dict[str, str]]:
    """Pick files from the newest version of each repo. Any repo or file that fails is skipped."""
    out.mkdir(parents=True, exist_ok=True)
    files: dict[str, dict[str, str]] = {}
    with tempfile.TemporaryDirectory(prefix="tf_fetch_") as tmp:
        for repo, folders in sources:
            if len(files) >= target:
                break
            print(f"{repo}: cloning ...", flush=True)
            dest = Path(tmp) / repo.replace("/", "__")
            try:
                git(Path(tmp), "clone", "--depth", "1", "--quiet", f"{GITHUB}/{repo}", str(dest))
            except (OSError, subprocess.SubprocessError) as exc:
                print(f"  clone failed for {repo}: {exc}")
                continue
            commit, lic, have = git(dest, "rev-parse", "HEAD").strip(), license_of(dest), 0
            roots = [dest / f for f in folders] if folders else [dest]
            pdfs = sorted(p for r in roots if r.exists() for p in r.rglob("*.pdf"))
            pdfs.sort(key=lambda p: (not FINANCE_HINT.search(p.name), p.name))
            for p in pdfs:
                if have >= PER_REPO_CAP or len(files) >= target:
                    break
                name = re.sub(r"[^A-Za-z0-9._-]", "_", f"{repo.split('/')[1]}__{p.name}")
                if name in files or not acceptable(p):
                    continue
                shutil.copyfile(p, out / name)
                files[name] = {"name": name, "repo": repo, "commit": commit, "path": p.relative_to(dest).as_posix(),
                               "license": lic, "sha256": sha256(p)}
                have += 1
            print(f"  {have} kept from {repo} (license: {lic})")
    return list(files.values())


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--holdout", action="store_true", help="the held-out set (different repos)")
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--choose", action="store_true", help="make a new list instead of downloading the listed files")
    ap.add_argument("--target", type=int, default=50, help="with --choose: stop at this many files")
    args = ap.parse_args()
    home = Path("data/benign_holdout" if args.holdout else "data/benign")
    out = args.out or home
    if args.choose:
        files = choose(HOLDOUT_SOURCES if args.holdout else SOURCES, out, args.target)
        (out / "SOURCES.md").write_text(write_list(files, args.holdout), encoding="utf-8")
        print(f"\n{len(files)} real PDFs chosen; the new list is {out / 'SOURCES.md'}")
    else:
        download(read_list((home / "SOURCES.md").read_text(encoding="utf-8")), out)


if __name__ == "__main__":
    main()
