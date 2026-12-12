"""Local dev entry point: python run.py  (reads HOST/PORT from .env)."""
import logging
import os
import sys

import uvicorn

from app import settings
from app.instruments import EnvMismatch
from app.wal import WalEnvMismatch


def _orderflow_flags() -> None:
    """--orderflow-india nubra|replay  --orderflow-crypto binance|replay  --orderflow-date YYYY-MM-DD
    (override config/settings.yaml `sources`; passed to the order-flow service through the environment)."""
    import argparse
    ap = argparse.ArgumentParser(description="Market Desk + order-flow chart")
    ap.add_argument("--orderflow-india", choices=["nubra", "replay"])
    ap.add_argument("--orderflow-crypto", choices=["binance", "replay"])
    ap.add_argument("--orderflow-date", help="replay day, YYYY-MM-DD")
    a = ap.parse_args()
    for env, v in (("ORDERFLOW_SOURCE_INDIA", a.orderflow_india), ("ORDERFLOW_SOURCE_CRYPTO", a.orderflow_crypto),
                   ("ORDERFLOW_REPLAY_DATE", a.orderflow_date)):
        if v:
            os.environ[env] = v


def main() -> int:
    _orderflow_flags()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        s = settings.load()
    except settings.ConfigError as e:
        print(f"Configuration error: {e}", file=sys.stderr)
        return 2
    from app.main import create_app
    loop = "uvloop" if sys.platform != "win32" else "asyncio"
    try:
        uvicorn.run(create_app(s), host=s.host, port=s.port, loop=loop, ws="websockets",
                    log_level="info", proxy_headers=True)
    except (EnvMismatch, WalEnvMismatch) as e:
        print(f"Refusing to start: {e}", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
