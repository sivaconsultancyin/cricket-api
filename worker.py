"""Render Background Worker entrypoint for Cricbuzz live score/scorecard pushes.

Create a Render Background Worker with command: python worker.py
Set CRICKET_BACKGROUND_WORKER=1 and the same BigDaddy webhook secrets used
by the existing Cricket API service.
"""
import logging
import os
import time


def main():
    enabled = os.environ.get("CRICKET_BACKGROUND_WORKER", "").strip().lower()
    if enabled not in {"1", "true", "yes", "on"}:
        raise SystemExit(
            "CRICKET_BACKGROUND_WORKER must be set to 1 on the Render Background Worker"
        )

    # Importing wsgi configures Cricbuzz recovery, signed webhook delivery,
    # live-match discovery, and the independent three-second score poller.
    import wsgi  # noqa: F401

    logging.getLogger("cricket-live-worker").info(
        "Cricket live scorecard background process is running"
    )
    # Keep the Render worker process alive while its daemon polling loops run.
    while True:
        time.sleep(60)


if __name__ == "__main__":
    main()
