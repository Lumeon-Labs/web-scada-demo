"""One-command launcher:  python run.py  [--config path] [--port N]"""
from __future__ import annotations

import argparse
import logging

import uvicorn

from scada.app import create_app
from scada.config import load_config


def main() -> None:
    ap = argparse.ArgumentParser(description="Web SCADA demo")
    ap.add_argument("--config", help="path to a devices.yaml (default: config/devices.yaml)")
    ap.add_argument("--port", type=int, help="override the web port")
    ap.add_argument("--host", help="override the bind address")
    args = ap.parse_args()

    cfg = load_config(args.config)
    if args.port:
        cfg.port = args.port
    if args.host:
        cfg.host = args.host
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    logging.getLogger("pymodbus").setLevel(logging.WARNING)
    print(f"\n  Web SCADA demo  ->  http://{cfg.host}:{cfg.port}\n")
    uvicorn.run(create_app(cfg), host=cfg.host, port=cfg.port, log_level="warning")


if __name__ == "__main__":
    main()
