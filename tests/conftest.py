import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture(autouse=True)
def _no_live_orderflow(monkeypatch):
    """App tests must not open live Nubra/Binance connections for the order-flow chart."""
    monkeypatch.setenv("ORDERFLOW_MARKETS", "")


@pytest.fixture
def mock_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("USE_MOCK", "1")
    monkeypatch.delenv("API_KEY", raising=False)
    from app import settings
    return settings.load(env_file=tmp_path / "none.env")


@pytest.fixture
def ist():
    from app.settings import IST
    return IST
