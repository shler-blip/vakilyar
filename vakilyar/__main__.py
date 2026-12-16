from __future__ import annotations

import argparse
import logging
import threading
import webbrowser

import uvicorn

from .app import create_app


def main():
    parser = argparse.ArgumentParser(description="Vakilyar local personal-account prototype")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-open", action="store_true", help="Do not open the local dashboard")
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("port must be between 1024 and 65535")
    # No request URLs, payloads or browser exception details in logs.
    logging.getLogger("uvicorn.access").disabled = True
    if not args.no_open:
        timer = threading.Timer(2, webbrowser.open, args=(f"http://127.0.0.1:{args.port}/",))
        timer.daemon = True
        timer.start()
    uvicorn.run(create_app(port=args.port), host="127.0.0.1", port=args.port,
                access_log=False, proxy_headers=False, log_level="warning")


if __name__ == "__main__":
    main()
