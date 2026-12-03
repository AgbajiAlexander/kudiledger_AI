"""ASGI entry point for the authenticated gateway origin."""

import os


if os.environ.get("KUDILEDGER_ORIGIN_MODE") != "gateway" or os.environ.get("KUDILEDGER_REQUIRE_HTTPS") != "1":
    raise ValueError("Hosted gateway origin requires explicit gateway mode and HTTPS enforcement")

# main validates the required origin secret before opening the database.
from app.api.main import app  # noqa: E402,F401
