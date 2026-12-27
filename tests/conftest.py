"""Shared pytest configuration for deterministic, network-free unit tests."""

import os

# Unit tests must never start the production background poller. Individual
# worker tests can opt in explicitly when they need to exercise that behavior.
os.environ.setdefault("CRICKET_BACKGROUND_WORKER", "0")
