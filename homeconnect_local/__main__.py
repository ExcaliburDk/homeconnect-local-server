"""CLI entry point and Uvicorn runner for Home Connect Local Server."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
import sys
from pathlib import Path
from typing import Optional

import uvicorn

from .api import HomeConnectLocalAPI
from .crypto import SECRET_REDACTOR
from .discovery import get_primary_ipv4
from .routes import create_app, register_routes

logger = logging.getLogger(__name__)

api_instance: Optional[HomeConnectLocalAPI] = None
server: Optional[uvicorn.Server] = None


async def run_server(args: argparse.Namespace) -> None:
    global api_instance, server

    def handle_signal(signum: int, _frame: object) -> None:
        logger.info("Received signal %s, shutting down...", signum)
        if api_instance:
            for q in list(api_instance.event_listeners):
                try:
                    q.put_nowait(None)
                except Exception:
                    pass
        if server:
            server.should_exit = True

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    db_path = Path(os.path.expanduser(args.state))
    db_path.parent.mkdir(parents=True, exist_ok=True)

    api_instance = HomeConnectLocalAPI(str(db_path), purge_history_days=args.purgehistory)
    app = create_app()
    register_routes(app, lambda: api_instance)

    await api_instance.start()

    server_ip = get_primary_ipv4() or "0.0.0.0"
    logger.info("*** Home Connect Local Server ready! ***")
    logger.info("Web UI:     http://%s:%s/", server_ip, args.port)
    logger.info("API Docs:   http://%s:%s/docs", server_ip, args.port)
    logger.info("Devices:    http://%s:%s/devices", server_ip, args.port)

    try:
        config = uvicorn.Config(app, host=args.bind, port=args.port, access_log=True)
        server = uvicorn.Server(config)
        await server.serve()
    finally:
        if api_instance:
            await api_instance.cleanup()


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="homeconnect-local",
        description="Home Connect Local - Local LAN Bridge, MQTT Discovery & Material 3 Web UI",
    )
    parser.add_argument("--state", default="~/.homeconnect-local.db", help="Path to SQLite state DB")
    parser.add_argument("-b", "--bind", default="0.0.0.0", help="Bind address (default 0.0.0.0)")
    parser.add_argument("-p", "--port", type=int, default=5002, help="HTTP port (default 5002)")
    parser.add_argument("--purgehistory", type=int, default=30, help="Auto-purge history older than N days")
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        stream=sys.stdout,
        force=True,
    )
    logging.getLogger().addFilter(SECRET_REDACTOR)

    try:
        asyncio.run(run_server(args))
    except KeyboardInterrupt:
        logger.info("Shutdown complete")


if __name__ == "__main__":
    main()
