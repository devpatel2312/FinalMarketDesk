"""CLI:  python -m app.orderflow --check   validates config/settings.yaml + config/events.yaml and exits.

The order-flow chart itself runs inside the app (python run.py), under /api/orderflow.
"""
from __future__ import annotations

import argparse
import logging
import sys

from .config import load_events, load_settings

log = logging.getLogger("orderflow")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.orderflow", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="validate the order-flow config and exit")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not a.check:
        ap.print_help()
        return 0
    s = load_settings()
    ev = load_events()
    log.info("config ok: max_expiries=%d, mapping=%s, model=%s; %d events", s.expiry_selection.max_expiries,
             s.orderflow.mapping_mode, s.pricing.model, len(ev.events))
    return 0


if __name__ == "__main__":
    sys.exit(main())
