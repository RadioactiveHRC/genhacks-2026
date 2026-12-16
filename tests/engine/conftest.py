import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))  # lets tests `import pdfs`


@pytest.fixture(autouse=True)
def _no_vision(monkeypatch):
    """Engine tests must be deterministic and offline."""
    monkeypatch.delenv("TWOFACE_VISION_PROVIDER", raising=False)
    monkeypatch.delenv("TWOFACE_LAYERS", raising=False)
