"""Every package we ask for must have an exact version in constraints.txt.

pip treats a package with no constraint as "take the newest", so a dependency added to
requirements*.txt alone would float again on the next image build, without any error.
"""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _lines(filename: str) -> list[str]:
    """The non-blank lines of a requirements-style file, without comments."""
    text = (ROOT / filename).read_text(encoding="utf-8")
    return [line for raw in text.splitlines() if (line := raw.split("#")[0].strip())]


def _normalise(name: str) -> str:
    """pip's rule: case, "-", "_" and "." do not tell two package names apart."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _pinned() -> set[str]:
    matches = (re.fullmatch(r"([A-Za-z0-9._-]+)==[0-9][A-Za-z0-9.+!]*", line) for line in _lines("constraints.txt"))
    return {_normalise(m[1]) for m in matches if m}


def test_every_constraint_is_an_exact_pin() -> None:
    assert len(_pinned()) == len(_lines("constraints.txt")), "each line must be name==version, once per package"


@pytest.mark.parametrize("filename", ["requirements.txt", "requirements-dev.txt"])
def test_every_requirement_is_pinned(filename: str) -> None:
    names = {_normalise(re.match(r"[A-Za-z0-9._-]+", line)[0]) for line in _lines(filename) if not line.startswith("-")}
    assert names, f"found no package names in {filename}"
    assert not names - _pinned(), f"in {filename} but not pinned in constraints.txt: {sorted(names - _pinned())}"
