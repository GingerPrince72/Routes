"""Offline, proposal-only natural-language assistant for a Routes draft."""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
import re
import unicodedata


@dataclass(frozen=True)
class StopCandidate:
    id: int
    name: str
    detail: str = ""


@dataclass(frozen=True)
class AssistantReply:
    kind: str
    message: str
    candidates: tuple[StopCandidate, ...] = ()


StopLike = StopCandidate | Mapping[str, object]
MAX_COMMAND = 240
MAX_CANDIDATES = 40

_HELP = (
    "Try “Add Spiżerija San Ġwann”, “Remove stop 2”, “Remove the last stop”, "
    "or “Show my draft”. You review every change before it is applied."
)
_ORDINALS = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "last": -1}
_SUMMARY = {
    "summary", "route summary", "draft summary", "show route", "show draft",
    "show my route", "show my draft", "show the route", "show the draft",
    "list stops", "list my stops", "list draft stops", "what stops are in my draft",
    "what's in my draft", "how many stops", "how many stops are in my route",
}
_COMPOUND = re.compile(
    r";|\r|\n|\b(?:and then|then|and)\s+(?:add|remove|delete|clear|save|optimise|optimize|calculate)\b",
    re.IGNORECASE,
)
_COUNT = re.compile(r"(?:stop\s+(?:number\s+)?|#)(\d{1,4})")
_ORDINAL = re.compile(r"(?:the\s+)?(first|second|third|fourth|fifth|last)\s+stop")


def _clean(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).split())


def _fold(value: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFKD", _clean(value).casefold())
        if not unicodedata.combining(c)
    )


def _stops(items: Iterable[StopLike]) -> tuple[StopCandidate, ...]:
    results = {}
    for item in items:
        if isinstance(item, StopCandidate):
            ident, name, detail = item.id, item.name, item.detail
        elif isinstance(item, Mapping):
            ident, name = item.get("id"), item.get("name")
            detail = item.get("detail") or item.get("address") or item.get("locality") or ""
        else:
            continue
        if type(ident) is not int or ident < 1:
            continue
        if not isinstance(name, str) or not _clean(name):
            continue
        if ident not in results:
            results[ident] = StopCandidate(
                ident, _clean(name), _clean(detail) if isinstance(detail, str) else ""
            )
    return tuple(results.values())


def _query(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and (value[0], value[-1]) in {('"', '"'), ("“", "”"), ("‘", "’")}:
        return value[1:-1].strip()
    return value


def _remove_matches(query: str, draft: tuple[StopCandidate, ...]) -> tuple[StopCandidate, ...]:
    folded = _fold(query)
    position = _COUNT.fullmatch(folded)
    ordinal = _ORDINAL.fullmatch(folded)
    if position or ordinal:
        number = int(position[1]) if position else _ORDINALS[ordinal[1]]
        if number == -1:
            return draft[-1:]
        return draft[number - 1:number] if 1 <= number <= len(draft) else ()
    exact = tuple(stop for stop in draft if folded == _fold(stop.name))
    if exact:
        return exact[:MAX_CANDIDATES]
    words = re.findall(r"\w+", folded)
    if not words:
        return ()
    return tuple(
        stop for stop in draft
        if all(word in _fold(f"{stop.name} {stop.detail}") for word in words)
    )[:MAX_CANDIDATES]


def interpret_command(
    text: str,
    *,
    draft_stops: Iterable[StopLike],
    match_stops: Callable[[str], Iterable[StopLike]],
) -> AssistantReply:
    """Parse one command. Return candidates; never write, call an API or run an action."""
    if not isinstance(text, str) or not text.strip():
        return AssistantReply("help", _HELP)
    if len(text) > MAX_COMMAND:
        return AssistantReply("error", "That command is too long. Enter one short instruction.")
    if _COMPOUND.search(text):
        return AssistantReply("error", "Enter one instruction at a time so each change can be reviewed.")
    command = _clean(text).strip(" .?!")
    command = re.sub(
        r"^(?:(?:could|can|would)\s+you\s+)?(?:please\s+)?", "", command, flags=re.I
    )
    command = re.sub(r",?\s+please$", "", command, flags=re.I).strip()
    folded = command.casefold()
    if folded in _SUMMARY:
        draft = _stops(draft_stops)
        if not draft:
            return AssistantReply("summary", "There are no stops in this draft.")
        labels = "; ".join(f"{i}. {stop.name}" for i, stop in enumerate(draft[:10], 1))
        more = f"; plus {len(draft) - 10} more" if len(draft) > 10 else ""
        unit = "stop" if len(draft) == 1 else "stops"
        return AssistantReply("summary", f"{len(draft)} {unit} in this draft: {labels}{more}.")
    if folded in {"", "help", "commands", "what can you do", "what can i ask"}:
        return AssistantReply("help", _HELP)

    add = re.fullmatch(r"(?:add|include|put)\s+(.+)", command, flags=re.I)
    remove = re.fullmatch(r"(?:remove|take out|drop)\s+(.+)", command, flags=re.I)
    if add:
        query = re.sub(r"\s+(?:to|in|on)\s+(?:my |the |this )?(?:draft(?: route)?|route)$", "", add[1], flags=re.I)
        query = re.sub(r"^(?:(?:a|the|this)\s+)?stop\s+(?:at|called|named)\s+", "", query, flags=re.I)
        query = _query(query)
        if len(re.sub(r"[\W_]", "", query)) < 3:
            return AssistantReply("error", "Enter at least three letters or digits from the stop's name or address.")
        matches = _stops(match_stops(query))
        used = {stop.id for stop in _stops(draft_stops)}
        available = tuple(stop for stop in matches if stop.id not in used)[:MAX_CANDIDATES]
        if not available:
            return AssistantReply(
                "add",
                "The matching stop is already in this draft." if matches else
                "No matching saved stop. Try the street or locality, or use the normal Add stops controls.",
            )
        return AssistantReply("add", "Select the saved stop to add, then confirm.", available)
    if remove:
        query = re.sub(r"\s+from\s+(?:my |the |this )?(?:draft(?: route)?|route)$", "", remove[1], flags=re.I)
        results = _remove_matches(_query(query), _stops(draft_stops))
        return AssistantReply(
            "remove",
            "Select the draft stop to remove, then confirm." if results else
            "No matching stop in this draft. Try its name or position, such as “Remove stop 2”.",
            results,
        )
    return AssistantReply("help", _HELP)


def _ollama_transport(text: str, model: str, timeout: float) -> str:
    """Send only the entered command to the user's existing loopback Ollama."""
    from http.client import HTTPConnection
    import json
    from time import monotonic

    limit = 16_384
    instructions = (
        "Classify one request for a delivery-route draft. Return a JSON object with exactly "
        "intent (add, remove, summary or help) and query (a string). For add or remove, "
        "copy the relevant stop name, address or position verbatim from the request; "
        "for summary or help use the empty string. Negative, contradictory, "
        "multiple, unsupported or unclear requests must be help. Do not invent IDs."
    )
    body = json.dumps({
        "model": model,
        "messages": [
            {"role": "system", "content": instructions},
            {"role": "user", "content": text},
        ],
        "format": "json",
        "stream": False,
        "think": False,
        "options": {"temperature": 0, "num_predict": 128},
    }, ensure_ascii=False).encode("utf-8")
    # Direct connection: environmental HTTP proxy settings and redirects are not used.
    conn = HTTPConnection("127.0.0.1", 11435, timeout=timeout)
    deadline = monotonic() + timeout
    try:
        conn.connect()
        sock = conn.sock

        def budget():
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError("Local model timed out")
            sock.settimeout(remaining)

        budget()
        conn.request("POST", "/api/chat", body=body, headers={"Content-Type": "application/json"})
        budget()
        with conn.getresponse() as response:
            if response.status != 200:
                raise ValueError("Unexpected local model response")
            result = bytearray()
            while True:
                budget()
                chunk = response.read1(min(4096, limit + 1 - len(result)))
                if not chunk:
                    break
                result.extend(chunk)
                if len(result) > limit:
                    raise ValueError("Local model response too large")
        content = json.loads(result)["message"]["content"]
        if not isinstance(content, str):
            raise ValueError("Invalid local model reply")
        return content
    finally:
        conn.close()


_ADD_CUE = re.compile(r"\b(?:add|include|put)\b", re.I)
_REMOVE_CUE = re.compile(r"\b(?:remove|take out|drop)\b", re.I)
_NO_MODEL_MUTATION = re.compile(
    r"\b(?:never|not|don't|do not|dont|without|avoid|except|unless|instead|maybe|"
    r"or|neither|cancel|undo|delete|clear|save|optimise|optimize|calculate|reorder)\b", re.I
)


def interpret_with_ollama(
    text: str,
    *,
    draft_stops: Iterable[StopLike],
    match_stops: Callable[[str], Iterable[StopLike]],
    model: str = "qwen3:voice-efficient",
    timeout: float = 3.0,
    transport: Callable[[str, str, float], str] | None = None,
) -> AssistantReply:
    """Optional loopback AI phrasing support; only deterministic code chooses candidates."""
    import json
    import math

    known = interpret_command(text, draft_stops=draft_stops, match_stops=match_stops)
    if known.kind != "help" or not isinstance(text, str) or not text.strip():
        return known
    clean = _clean(text)
    if clean.casefold() in {"help", "commands", "what can you do", "what can i ask"}:
        return known
    if not isinstance(model, str) or not re.fullmatch(r"[a-z0-9][a-z0-9._:-]{0,79}", model, re.I):
        return known
    if not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
        return known
    try:
        def unique_keys(pairs):
            obj = {}
            for k, v in pairs:
                if k in obj:
                    raise ValueError("Duplicate response key")
                obj[k] = v
            return obj

        raw = (transport or _ollama_transport)(clean, model, min(float(timeout), 5.0))
        if not isinstance(raw, str) or len(raw) > 1024:
            return known
        value = json.loads(raw, object_pairs_hook=unique_keys)
        if not isinstance(value, dict) or set(value) != {"intent", "query"}:
            return known
        intent, query = value["intent"], value["query"]
        if not isinstance(intent, str) or not isinstance(query, str) or len(query) > 160:
            return known
        if intent == "summary" and not query:
            return interpret_command("Show my draft", draft_stops=draft_stops, match_stops=match_stops)
        if intent not in {"add", "remove"} or not query or _COMPOUND.search(query):
            return known
        if _NO_MODEL_MUTATION.search(clean) or _ADD_CUE.search(clean) and _REMOVE_CUE.search(clean):
            return known
        cue = _ADD_CUE if intent == "add" else _REMOVE_CUE
        start = cue.search(clean)
        # Match an exact span after the user's explicit verb, not a model-invented ID.
        if not start or not re.search(
            r"(?<!\w)" + re.escape(_fold(query)) + r"(?!\w)", _fold(clean[start.end():])
        ):
            return known
    except Exception:
        # Optional transport/JSON failure must not disable the offline assistant.
        return known
    return interpret_command(f"{intent} {query}", draft_stops=draft_stops, match_stops=match_stops)
