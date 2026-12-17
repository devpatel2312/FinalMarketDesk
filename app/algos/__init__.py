"""Algos the testing page can run. Each module has ID, NAME, ABOUT, DEFAULTS, run(day, settings) and summary(trades)."""
from . import reversal

ALGOS = {a.ID: a for a in (reversal,)}
