"""Algos the testing page can run. Each module has ID, NAME, ABOUT, DEFAULTS, CHOICES, run(day, settings) and summary(trades)."""
from . import sr_lines

ALGOS = {a.ID: a for a in (sr_lines,)}
