"""Local dev entry point: python run.py  (reads HOST/PORT from .env)."""
import logging
import sys

import uvicorn

from app import settings
from app.instruments import EnvMismatch
from app.wal import WalEnvMismatch


def main() -> int:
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
