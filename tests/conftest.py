import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture(autouse=True)
def _no_live_orderflow(monkeypatch):
    """App tests must not open live Nubra connections for the order-flow chart."""
    monkeypatch.setenv("ORDERFLOW_MARKETS", "")


@pytest.fixture
def ist():
    from app.settings import IST
    return IST
