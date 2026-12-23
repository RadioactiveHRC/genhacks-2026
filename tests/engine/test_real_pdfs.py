"""The benchmark's real PDFs are a fixed list: data/benign*/SOURCES.md.

Everybody must measure the same files, so the fetcher downloads exactly the listed ones or stops.
No network here: a git repository in a temporary folder stands in for GitHub.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from eval import fetch_benign as fb
from tests.engine.pdfs import raw_pdf

ROOT = Path(__file__).resolve().parents[2]
LISTS = {"real_benign": ("benign", 50), "real_benign_holdout": ("benign_holdout", 31)}
FIRST, SECOND = raw_pdf(), raw_pdf(b"BT /F1 12 Tf 50 700 Td (Total Due: $9.00) Tj ET")


def listed(folder: str) -> list[dict[str, str]]:
    return fb.read_list((ROOT / "data" / folder / "SOURCES.md").read_text(encoding="utf-8"))


@pytest.mark.parametrize("folder, count", LISTS.values())
def test_every_listed_file_is_on_a_fixed_commit(folder, count):
    files = listed(folder)  # a line without a commit and a SHA-256 cannot be read
    assert len(files) == len({f["name"] for f in files}) == count


@pytest.mark.parametrize("category", LISTS)
def test_the_published_results_were_measured_on_the_listed_files(category):
    lines = (ROOT / "eval" / "results" / "per_doc.jsonl").read_text(encoding="utf-8").splitlines()
    measured = [Path(d["path"]).name for d in map(json.loads, lines) if d["category"] == category]
    assert sorted(measured) == sorted(f["name"] for f in listed(LISTS[category][0]))


@pytest.fixture
def upstream(tmp_path, monkeypatch):
    """A repository that changed after the list was made: same path, other content."""
    repo = tmp_path / "github" / "owner" / "samples"
    repo.mkdir(parents=True)

    def git(*args: str) -> str:
        me = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
        return subprocess.run(["git", *me, *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()

    git("init", "--quiet")
    git("config", "uploadpack.allowFilter", "true")  # GitHub allows both
    git("config", "uploadpack.allowAnySHA1InWant", "true")
    (repo / "my invoice.pdf").write_bytes(FIRST)
    (repo / "no money.pdf").write_bytes(raw_pdf(b"BT /F1 12 Tf 50 700 Td (Hello) Tj ET"))
    git("add", ".")
    git("commit", "--quiet", "-m", "first")
    monkeypatch.setattr(fb, "GITHUB", (tmp_path / "github").as_uri())
    chosen = fb.choose([("owner/samples", None)], tmp_path / "chosen", target=50)
    files = fb.read_list(fb.write_list(chosen, holdout=False))
    (repo / "my invoice.pdf").write_bytes(SECOND)
    git("commit", "--quiet", "-am", "second")
    return files


def test_the_listed_version_is_downloaded_even_after_the_repository_changed(upstream, tmp_path):
    assert [f["name"] for f in upstream] == ["samples__my_invoice.pdf"]  # the one without an amount is not chosen
    out = tmp_path / "out"
    fb.download(upstream, out)
    assert (out / "samples__my_invoice.pdf").read_bytes() == FIRST
    (out / "samples__my_invoice.pdf").write_bytes(b"damaged")
    fb.download(upstream, out)
    assert (out / "samples__my_invoice.pdf").read_bytes() == FIRST


def test_files_that_are_right_already_need_no_network(upstream, tmp_path, monkeypatch):
    fb.download(upstream, tmp_path / "out")
    monkeypatch.setattr(fb, "git", lambda *_: pytest.fail("downloaded again"))
    fb.download(upstream, tmp_path / "out")


@pytest.mark.parametrize("change, message", [
    ({"sha256": "0" * 64}, "SHA-256 differs"),
    ({"commit": "0" * 40}, "could not download"),
    ({"path": "gone.pdf"}, "could not download"),
])
def test_a_file_that_is_not_the_listed_one_stops_the_download(upstream, tmp_path, change, message):
    with pytest.raises(SystemExit, match=message):
        fb.download([upstream[0] | change], tmp_path / "out")
    assert not list((tmp_path / "out").iterdir())


def test_a_pdf_that_is_not_on_the_list_is_named(upstream, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "extra.pdf").write_bytes(FIRST)
    with pytest.raises(SystemExit, match="not on the list.*extra.pdf"):
        fb.download(upstream, out)


@pytest.mark.parametrize("line", [
    "| a.pdf | https://github.com/o/r/blob/main/a.pdf | o/r | MIT | {sha} |",  # a branch can change
    "| ../a.pdf | https://github.com/o/r/blob/{commit}/a.pdf | o/r | MIT | {sha} |",  # outside the folder
    "| a.pdf | https://github.com/o/r/blob/{commit}/a.pdf | o/other | MIT | {sha} |",
    "| a.pdf | https://github.com/o/r/blob/{commit}/a.pdf | o/r | MIT | |",
])
def test_a_line_that_cannot_be_read_is_an_error(line):
    header = "| File | Source URL | Repo | License | SHA-256 |\n|---|---|---|---|---|\n"
    good = f"| a.pdf | https://github.com/o/r/blob/{'c' * 40}/a.pdf | o/r | MIT | {'5' * 64} |"
    assert len(fb.read_list(header + good)) == 1
    with pytest.raises(SystemExit, match="cannot read this line"):
        fb.read_list(header + good + "\n" + line.format(commit="c" * 40, sha="5" * 64))
