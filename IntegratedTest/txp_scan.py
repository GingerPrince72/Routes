"""One-use, in-memory text hand-off from the TXP Scan iPhone shortcut."""
import json
import re
import secrets
from threading import Lock
from time import monotonic

from starlette.responses import JSONResponse
from starlette.routing import Route

TTL = 300
MAX_TICKETS = 64
MAX_BODY = 32000
PREFIX = "/txp-scan"
_lock = Lock()
_tickets = {}
_token = re.compile(r"[A-Za-z0-9_-]{43}\Z")


def _prune():
    now = monotonic()
    for key in list(_tickets):
        if _tickets[key][0] <= now:
            del _tickets[key]


def _reply(data, status=200):
    return JSONResponse(data, status, headers={"Cache-Control": "no-store",
                                               "Referrer-Policy": "no-referrer"})


def consume_scan(token):
    if not isinstance(token, str) or not _token.fullmatch(token):
        return None
    with _lock:
        _prune()
        item = _tickets.get(token)
        if item and item[1] is not None:
            del _tickets[token]
            return item[1]
    return None


async def issue(request):
    # A custom header requires a preflight cross-origin; we do not allow CORS.
    if request.headers.get("x-txp-scan") != "1":
        return _reply({"error": "Routes must start the scan"}, 403)
    with _lock:
        _prune()
        if len(_tickets) >= MAX_TICKETS:
            return _reply({"error": "Scanner busy"}, 429)
        token = secrets.token_urlsafe(32)
        _tickets[token] = (monotonic() + TTL, None)
    return _reply({"token": token, "submit": f"{PREFIX}/submit/{token}", "expires_in": TTL})


async def status(request):
    with _lock:
        _prune()
        item = _tickets.get(request.path_params["token"])
    return _reply({"ready": item[1] is not None}) if item else _reply({"error": "Scan expired"}, 404)


async def submit(request):
    token = request.path_params["token"]
    if not _token.fullmatch(token):
        return _reply({"error": "Scan expired"}, 404)
    with _lock:
        _prune()
        if token not in _tickets:
            return _reply({"error": "Scan expired"}, 404)
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        return _reply({"error": "Send JSON with a text field"}, 415)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BODY:
            return _reply({"error": "Scan too large"}, 413)
        body.extend(chunk)
    try:
        text = json.loads(body)["text"]
        if not isinstance(text, str) or not text.strip() or len(text) > 4000:
            raise ValueError
        text = text.strip().encode("utf-8").decode("utf-8")
    except (ValueError, KeyError, TypeError):
        return _reply({"error": "No readable text supplied"}, 400)
    with _lock:
        _prune()
        if token not in _tickets:
            return _reply({"error": "Scan expired"}, 404)
        expires, previous = _tickets[token]
        if previous is not None:
            return _reply({"error": "Already submitted"}, 409)
        _tickets[token] = (expires, text)
    return _reply({"received": True})


routes = [
    Route(PREFIX + "/new", issue, methods=["POST"]),
    Route(PREFIX + "/result/{token}", status, methods=["GET"]),
    Route(PREFIX + "/submit/{token}", submit, methods=["POST"]),
]
