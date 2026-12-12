"""Fixture loader for REAL captured responses (scripts/capture_fixtures.py). Never generated data."""
from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

FIX = Path(__file__).resolve().parents[1] / "fixtures"


class Capture:
    def __init__(self, venue: str):
        latest = FIX / venue / "LATEST"
        if not latest.exists():
            pytest.skip(f"no {venue} fixtures - run scripts/capture_fixtures.py --venue {venue}")
        self.dir = FIX / venue / latest.read_text("utf-8").strip()
        self.manifest = json.loads((self.dir / "manifest.json").read_text("utf-8"))

    def files(self, pattern: str) -> list[Path]:
        return sorted(self.dir.glob(f"{pattern}.json.gz"))

    def load(self, pattern: str):
        files = self.files(pattern)
        if not files:
            pytest.skip(f"fixture {pattern} not captured in {self.dir.name}")
        with gzip.open(files[0], "rt", encoding="utf-8") as f:
            return json.load(f)

    def load_all(self, pattern: str):
        for p in self.files(pattern):
            with gzip.open(p, "rt", encoding="utf-8") as f:
                yield p.name, json.load(f)


@pytest.fixture(scope="session")
def nubra_fx() -> Capture:
    return Capture("nubra")


@pytest.fixture(scope="session")
def binance_fx() -> Capture:
    return Capture("binance")
