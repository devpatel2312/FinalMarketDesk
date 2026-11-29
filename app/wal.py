"""Write-ahead log: each batch is written as one zstd-compressed segment *before* the insert.
A segment is deleted only after the storage insert is confirmed; on boot every remaining
segment is replayed. Every segment carries the env tag; a foreign-env segment stops the boot.

Segment format: 8-byte magic, 2-byte header length, JSON header, zstd(orjson(rows)).
"""
from __future__ import annotations

import os
import struct
import threading
import time
from pathlib import Path

import orjson
import zstandard

MAGIC = b"MDWAL01\n"


class WalEnvMismatch(RuntimeError):
    pass


class Wal:
    def __init__(self, directory: Path, env: str):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.env = env
        self._seq = 0
        self._lock = threading.Lock()
        self._cctx = zstandard.ZstdCompressor(level=3)
        self._dctx = zstandard.ZstdDecompressor()

    def _name(self) -> Path:
        with self._lock:
            self._seq += 1
            return self.dir / f"{time.time_ns()}-{self._seq:06d}.wal"

    def append(self, rows: list, kind: str = "events") -> Path:
        """Durably write a segment and return its path."""
        header = orjson.dumps({"env": self.env, "kind": kind, "n": len(rows), "ts": time.time()})
        body = self._cctx.compress(orjson.dumps(rows, option=orjson.OPT_SERIALIZE_NUMPY))
        path = self._name()
        tmp = path.with_suffix(".part")
        with open(tmp, "wb") as f:
            f.write(MAGIC + struct.pack(">H", len(header)) + header + body)
            f.flush()
            os.fsync(f.fileno())
        tmp.replace(path)
        return path

    def read(self, path: Path) -> tuple[dict, list]:
        raw = Path(path).read_bytes()
        if not raw.startswith(MAGIC):
            raise ValueError(f"{path} is not a WAL segment")
        (hlen,) = struct.unpack(">H", raw[8:10])
        header = orjson.loads(raw[10:10 + hlen])
        if header.get("env") != self.env:
            raise WalEnvMismatch(f"WAL segment {Path(path).name} is env={header.get('env')!r}, app is "
                                 f"env={self.env!r}. Move {self.dir} aside before switching NUBRA_ENV.")
        return header, orjson.loads(self._dctx.decompress(raw[10 + hlen:]))

    def pending(self) -> list[Path]:
        return sorted(self.dir.glob("*.wal"))

    def clean_torn(self) -> int:
        """Boot only: *.part files are torn writes from a crash (never renamed, so never acked)."""
        n = 0
        for p in self.dir.glob("*.part"):
            p.unlink(missing_ok=True)
            n += 1
        return n

    def commit(self, path: Path) -> None:
        Path(path).unlink(missing_ok=True)

    def size_bytes(self) -> int:
        return sum(p.stat().st_size for p in self.dir.glob("*.wal"))

    def check_env(self) -> None:
        """Header-only scan of every pending segment; raises WalEnvMismatch on a foreign env."""
        self.clean_torn()
        for p in self.pending():
            with open(p, "rb") as f:
                head = f.read(10)
                (hlen,) = struct.unpack(">H", head[8:10])
                env = orjson.loads(f.read(hlen)).get("env")
            if env != self.env:
                raise WalEnvMismatch(f"WAL segment {p.name} is env={env!r}, app is env={self.env!r}. "
                                     f"Move {self.dir} aside before switching NUBRA_ENV.")
