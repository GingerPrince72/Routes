"""Direct file input for camera capture, outside the sandboxed preview frame."""
from functools import lru_cache
from pathlib import Path
import streamlit as st

_ASSETS = Path(__file__).with_name("camera_capture")


@lru_cache(maxsize=1)
def _component():
    return st.components.v2.component(
        "routes_camera_capture_v2",
        html=(_ASSETS / "capture.html").read_text(encoding="utf-8"),
        css=(_ASSETS / "capture.css").read_text(encoding="utf-8"),
        js=(_ASSETS / "shortcut.js").read_text(encoding="utf-8") + "\n" + (_ASSETS / "capture.js").read_text(encoding="utf-8"),
    )


def capture_route_photo(*, key, ack=None):
    mounted = _component()(key=key, data={"ack": ack}, on_photo_change=lambda: None)
    return getattr(mounted, "photo", None)
