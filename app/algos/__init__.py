"""Algos the testing page can run. Each module has ID, NAME, ABOUT, DEFAULTS, clean(settings), Run and summary(trades)."""
from . import expiry_lines

ALGOS = {a.ID: a for a in (expiry_lines,)}
