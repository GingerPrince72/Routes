"""Offline OCR and ranked lookup for photo-list stop entry.

These helpers never change a draft, persist a photo or contact a geocoder.
Persist chosen outlet IDs only after the driver has reviewed the results.
"""
from __future__ import annotations

import base64
import binascii
from difflib import SequenceMatcher
from itertools import chain
import re
import subprocess
from collections.abc import Iterable, Mapping
from typing import Any

from address_scan import AddressScanError
from location_search import (
    locality_key, location_locality, normalise_location_text, row_in_locality,
    split_location_query, suggest_locality_corrections,
)

_MAX_ENCODED = 4_000_000
_MAX_LINES = 40
_MAX_LINE_CHARS = 240
_MAX_QUERY_CHARS = _MAX_LINE_CHARS
_MAX_LIMIT = 40
def _normalise(text: Any) -> str:
    return normalise_location_text(text) if isinstance(text, str) else ""


def split_stop_lines(text: str) -> list[str]:
    """Return one editable candidate per nonblank line, with no silent truncation."""
    if not isinstance(text, str):
        raise AddressScanError("Could not read the stops as text.")
    lines = [" ".join(line.split()) for line in text.splitlines() if line.strip()]
    if len(lines) > _MAX_LINES:
        raise AddressScanError(f"Too many lines. Scan or paste up to {_MAX_LINES} lines at a time.")
    if any(len(line) > _MAX_LINE_CHARS for line in lines):
        raise AddressScanError("One line is too long. Crop the photo or split the line and try again.")
    return lines


def extract_stop_lines(encoded_photo: str) -> list[str]:
    """Run local Tesseract on the camera photo and keep its editable text lines."""
    if not isinstance(encoded_photo, str) or not encoded_photo:
        raise AddressScanError("Could not read the photo.")
    if len(encoded_photo) > _MAX_ENCODED:
        raise AddressScanError("Photo is too large. Try scanning it again.")
    try:
        photo = base64.b64decode(encoded_photo, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise AddressScanError("Could not read the photo.") from exc
    if not photo.startswith((b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n")):
        raise AddressScanError("Could not read the photo. Use a JPEG or PNG image.")
    try:
        result = subprocess.run(
            ["tesseract", "stdin", "stdout", "-l", "eng", "--psm", "6"],
            input=photo,
            capture_output=True,
            check=True,
            timeout=10,
        )
    except FileNotFoundError as exc:
        raise AddressScanError(
            "Photo scanning is unavailable on this device. You can paste or type the stops."
        ) from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise AddressScanError("Could not scan the photo. Try a closer, clearer photo.") from exc
    lines = split_stop_lines(result.stdout.decode("utf-8", errors="replace"))
    if not any(char.isalpha() for line in lines for char in line):
        raise AddressScanError("No address text found. Try a closer, clearer photo.")
    return lines


def _fields(row: Mapping[str, Any]) -> tuple[str, str, str]:
    name = _normalise(row.get("name"))
    address = _normalise(row.get("address"))
    town = _normalise(location_locality(row))
    return name, address, " ".join(field for field in (name, address, town) if field)


def _id(row: Mapping[str, Any]) -> int | None:
    raw = row.get("id")
    if type(raw) is int:
        return raw if raw > 0 else None
    if isinstance(raw, str) and raw.isascii() and raw.isdecimal() and len(raw) <= 19:
        value = int(raw)
        return value if value > 0 else None
    return None


def _normalised_query(query: Any) -> str:
    if not isinstance(query, str) or not 3 <= len(query.strip()) <= _MAX_QUERY_CHARS:
        return ""
    return _normalise(query)


def _lookup_score(query: str, fields: tuple[str, str, str], *, fuzzy: bool) -> tuple[int, float]:
    if any(field == query for field in fields):
        return 5, 1.0
    # Numerals must match an entire numeric token, not another house number.
    if not set(re.findall(r"\d+", query)).issubset(re.findall(r"\d+", fields[-1])):
        return 0, 0.0
    if any(field.startswith(query) for field in fields):
        return 4, 1.0
    needle = query.split()
    words = fields[-1].split()
    if any(query in field for field in fields):
        return 3, 1.0
    if all(
        word in words or (i == len(needle) - 1 and len(word) >= 2
                          and any(candidate.startswith(word) for candidate in words))
        for i, word in enumerate(needle)
    ):
        return 2, 1.0
    if not fuzzy or len(query.replace(" ", "")) < 5:
        return 0, 0.0
    # Compare against a portion of the address too, so a partially typed
    # address still works after a single misspelling.
    n = len(needle)
    windows = (" ".join(words[i:i + n]) for i in range(len(words)))
    candidates = chain(fields, windows)
    ratio = max(SequenceMatcher(None, query, value, autojunk=False).ratio()
                for value in candidates)
    return (1, ratio) if ratio >= (0.84 if n == 1 else 0.76) else (0, 0.0)


def match_saved_outlets(
    query: str, locations: Iterable[dict[str, Any]], *, limit: int = 12, include_fuzzy: bool = False
) -> list[dict[str, Any]]:
    """Rank saved outlet rows only; same names with different IDs remain distinct.

    include_fuzzy is kept for compatibility; ranked fuzzy fallback never mixes
    into a successful literal result set.
    """
    if not _normalised_query(query) or limit <= 0:
        return []
    norm, town = split_location_query(query)
    if not norm:
        return []
    town_only = locality_key(norm) if not town else ""
    catalogue = [(outlet_id, _fields(row), row)
                 for row in locations
                 if (outlet_id := _id(row)) is not None and row_in_locality(row, town)]
    matches = []
    # Prefer literal results and never use a fuzzy hit to cross town boundaries.
    for fuzzy in (False, True):
        # A likely misspelled locality must be proposed, not accepted as a
        # fuzzy address match. Literal business names still take precedence.
        if fuzzy and suggest_locality_corrections(query):
            break
        for outlet_id, fields, row in catalogue:
            if town_only and row_in_locality(row, town_only):
                tier, score = 5, 1.0
            else:
                tier, score = _lookup_score(norm, fields, fuzzy=fuzzy)
            if tier == 1 and town:
                # A trusted town qualifier is not permission to guess a branch name.
                tier = 0
            if tier:
                matches.append((-tier, -score, fields[0], outlet_id, fields[1], row))
        if matches:
            break
    matches.sort(key=lambda hit: hit[:-1])
    result = []
    seen = set()
    for _, _, _, outlet_id, _, row in matches:
        if outlet_id not in seen:
            result.append(row)
            seen.add(outlet_id)
            if len(result) >= min(limit, _MAX_LIMIT):
                break
    return result


def preselected_outlet_id(query: str, locations: Iterable[dict[str, Any]]) -> int | None:
    """Preselect a unique exact match across the complete catalogue, not a shortlist."""
    norm = _normalised_query(query)
    if not norm:
        return None
    # A house number or street abbreviation alone is not safe to preselect.
    if len(norm.replace(" ", "")) < 4 or not any(c.isalpha() for c in norm):
        return None
    search, town = split_location_query(query)
    if not town and locality_key(norm):
        return None
    catalogue = [row for row in locations if row_in_locality(row, town)]
    # An unqualified exact business name may still have more saved branches.
    # Do not silently nominate its flagship over a differently named branch.
    if len(match_saved_outlets(query, catalogue, limit=2)) != 1:
        return None
    exact = {_id(row) for row in catalogue if norm in _fields(row) or (
        town and search in _fields(row)
    )}
    exact.discard(None)
    return next(iter(exact)) if len(exact) == 1 else None
