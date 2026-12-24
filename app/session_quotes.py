"""Best bid and ask of every option for each replay second, used by the custom-delta boxes."""
from __future__ import annotations

import zlib

import numpy as np


class Quotes:
    """Best bid and ask of every option for every second, in paise (-1 = none)."""

    def __init__(self, legs: int, seconds: int):
        self.data = np.full((2, legs, seconds), -1, np.int32)
        self.live: tuple[int, np.ndarray] | None = None             # (second, [bid / ask, leg]) of the running session

    @staticmethod
    def paise(rupees) -> np.ndarray:
        x = np.asarray(rupees, float) * 100
        return np.where(np.isfinite(x) & (x > 0), np.rint(np.nan_to_num(x)), -1).astype(np.int32)

    def at(self, s: int) -> np.ndarray:
        """[bid / ask, leg] in Rs, NaN = none."""
        if self.live and s >= self.live[0]:
            q = self.live[1]
        else:
            q = self.data[:, :, min(s, self.data.shape[2] - 1)]
        return np.where(q > 0, q / 100, np.nan)

    def pack(self) -> tuple:
        """Small enough to keep many days: most seconds change nothing."""
        return self.data.shape, zlib.compress(np.diff(self.data, axis=2, prepend=0).astype(np.int32).tobytes(), 1)

    @classmethod
    def unpack(cls, packed: tuple) -> "Quotes":
        q = cls.__new__(cls)
        q.data, q.live = np.cumsum(np.frombuffer(zlib.decompress(packed[1]), np.int32).reshape(packed[0]), axis=2, dtype=np.int32), None
        return q

