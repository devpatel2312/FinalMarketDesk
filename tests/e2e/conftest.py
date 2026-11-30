"""Shared fixtures for the Playwright tests: one USE_MOCK server (memory storage) per test session."""
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="session")
def server(tmp_path_factory):
    if not (ROOT / "web" / "dist" / "index.html").exists():
        pytest.skip("web interface not built (cd web; npm run build)")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, "USE_MOCK": "1", "STORAGE": "memory", "HOST": "127.0.0.1", "PORT": str(port),
           "DATA_DIR": str(tmp_path_factory.mktemp("data"))}
    env.pop("API_KEY", None)
    env.pop("ADMIN_KEY", None)
    proc = subprocess.Popen([sys.executable, "run.py"], cwd=ROOT, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    for _ in range(90):
        try:
            urllib.request.urlopen(base + "/api/health", timeout=2)
            break
        except Exception:
            time.sleep(1)
    else:
        proc.kill()
        pytest.fail("mock server did not start")
    yield base
    proc.terminate()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        proc.kill()


@pytest.fixture(scope="session")
def shots(tmp_path_factory):
    d = Path(os.environ.get("E2E_SHOTS") or tmp_path_factory.mktemp("shots"))
    d.mkdir(parents=True, exist_ok=True)
    return d


