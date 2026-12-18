"""One-shot browser location capture for the route starting point."""

from collections.abc import Mapping
from functools import lru_cache
import math
from pathlib import Path
import time

_ASSETS = Path(__file__).with_name("current_location_component")
_ERRORS = {
    "insecure": "Current location needs a secure (HTTPS) Routes link.",
    "unsupported": "This browser cannot share its location.",
    "denied": "Location access is blocked. Allow location for this site and try again.",
    "unavailable": "Could not determine your current location. Try again or choose another start.",
    "timeout": "Location took too long. Try again or choose another start.",
    "invalid": "The browser did not return a valid current location. Please try again.",
}


def _error(code):
    return {"status": "error", "code": code, "message": _ERRORS[code]}


def normalise_location_result(payload, *, now=None):
    """Check untrusted browser values; timestamp is Unix milliseconds."""
    if payload is None:
        return None
    if not isinstance(payload, Mapping):
        return _error("invalid")
    if payload.get("status") == "error":
        code = payload.get("code")
        return _error(code if isinstance(code, str) and code in _ERRORS else "invalid")
    if payload.get("status") != "success":
        return _error("invalid")
    keys = ("latitude", "longitude", "accuracy", "timestamp")
    values = tuple(payload.get(key) for key in keys)
    try:
        if not all(type(value) in (int, float) and math.isfinite(value) for value in values):
            return _error("invalid")
    except OverflowError:
        return _error("invalid")
    lat, lon, accuracy, timestamp = values
    now_ms = (time.time() if now is None else now) * 1000
    if not (-90 <= lat <= 90 and -180 <= lon <= 180 and accuracy >= 0
            and 0 < timestamp and now_ms - 120_000 <= timestamp <= now_ms + 120_000):
        return _error("invalid")
    return {"status": "success", **dict(zip(keys, map(float, values)))}


@lru_cache(maxsize=1)
def _component():
    import streamlit as st

    return st.components.v2.component(
        "routes_current_location",
        html=(_ASSETS / "capture.html").read_text(encoding="utf-8"),
        css=(_ASSETS / "capture.css").read_text(encoding="utf-8"),
        js=(_ASSETS / "capture.js").read_text(encoding="utf-8"),
    )


def capture_current_location(*, key):
    """Render a button and receive a transient result from a deliberate click."""
    result = _component()(key=key, on_location_change=lambda: None)
    return normalise_location_result(getattr(result, "location", None))

