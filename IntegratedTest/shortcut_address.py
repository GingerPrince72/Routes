"""Conservative grouping of Apple Shortcut OCR into editable address fields."""
from __future__ import annotations

import re

from location_search import locality_key

_STREET = re.compile(
    r"\b(?:triq|sqaq|telgha|vjal|pjazza|street|road|avenue|lane|drive|close|square)\b",
    re.I,
)
_POSTCODE = re.compile(r"\b[A-Z]{3}\s*\d{4}\b", re.I)
_WORD = re.compile(r"[^\W\d_]+(?:[-’'][^\W\d_]+)*", re.UNICODE)
_ADDRESS_LABEL = re.compile(r"^(?:(?:shipping|delivery|billing)\s+)?address\s*:?$", re.I)
_LABEL_NOISE = re.compile(r"^(?:to|from|ship\s+to|deliver\s+to)\s*:?$", re.I)
_MALTA = re.compile(r"^\s*(?:malta|gozo)\s*[.!]?\s*$", re.I)
_BUILDING = re.compile(
    r"^(?:\d+[A-Z]?(?:\s+(?:FL|FLAT|APT|APARTMENT|UNIT)\s*[A-Z0-9-]+)?|"
    r"(?:FL|FLAT|APT|APARTMENT|UNIT)\s*[A-Z0-9-]+)$", re.I,
)


def _clean(value: str) -> str:
    return " ".join(value.strip(" \t,;:[](){}.-").split())


def _postcode_from(value: str) -> tuple[str, str]:
    found = _POSTCODE.search(value)
    if not found:
        return _clean(value), ""
    postcode = re.sub(r"^([A-Z]{3})\s*(\d{4})$", r"\1 \2", found.group().upper())
    return _clean(value[:found.start()] + " " + value[found.end():]), postcode


def _locality_suffix(value: str) -> tuple[str, str]:
    words = list(_WORD.finditer(value))
    for count in range(1, min(5, len(words)) + 1):
        start = words[-count].start()
        wrapped = value[:start].rstrip().endswith("[")
        suffix_start = value[:start].rfind("[") if wrapped else start
        suffix = _clean(value[suffix_start:])
        locality = suffix
        locality_id = locality_key(suffix)
        if not locality_id:
            continue
        prefix = _clean(value[:suffix_start])
        if wrapped:
            prior_words = list(_WORD.finditer(prefix))
            if prior_words and locality_key(prior_words[-1].group()) == locality_id:
                locality = prior_words[-1].group()
                prefix = _clean(prefix[:prior_words[-1].start()])
        # Don't mistake a street named after a town ("Triq San Ġwann") for
        # the delivery locality. A street marker needs a name after it.
        marker = _STREET.search(prefix)
        if marker and not prefix[marker.end():].strip(" ,;:-"):
            continue
        if prefix:
            return prefix, locality
    return _clean(value), ""


def _recipient(value: str) -> bool:
    value = _clean(value)
    if (not value or len(value) > 60 or any(ch.isdigit() for ch in value)
            or _STREET.search(value) or _POSTCODE.search(value)
            or locality_key(value) or _ADDRESS_LABEL.fullmatch(value)
            or _MALTA.fullmatch(value)):
        return False
    words = _WORD.findall(value)
    return 2 <= len(words) <= 5 and bool(
        re.fullmatch(r"[^\W\d_]+(?:[ '\u2019-][^\W\d_]+){1,4}", value, re.UNICODE)
    )


def parse_shortcut_text(text: str) -> tuple[list[str], dict[int, dict[str, str]]]:
    """Return editable stop queries and separately labelled OCR address fields.

    Only lines clearly tied to a street are grouped. Other OCR lines remain
    individual review candidates, so uncertain text is never silently lost.
    """
    if not isinstance(text, str) or not text.strip():
        return [], {}
    raw_lines = [_clean(line) for line in text.splitlines() if _clean(line)]
    if len(raw_lines) > 30 or any(len(line) > 240 for line in raw_lines):
        raise ValueError("The scan returned too many or overly long lines. Scan one label at a time.")

    consumed: set[int] = set()
    address_candidates: dict[int, tuple[str, dict[str, str]]] = {}
    for index, original in enumerate(raw_lines):
        if index in consumed or not _STREET.search(original):
            continue
        street, postcode = _postcode_from(original)
        street, locality = _locality_suffix(street)

        # A following locality or postcode line is joined only when it is an
        # unambiguous recognised field; arbitrary neighbouring text is kept.
        for next_index in range(index + 1, min(len(raw_lines), index + 3)):
            if next_index in consumed:
                continue
            following = raw_lines[next_index]
            if postcode_line := _POSTCODE.search(following):
                if not postcode:
                    postcode = re.sub(r"^([A-Z]{3})\s*(\d{4})$", r"\1 \2", postcode_line.group().upper())
                remainder, _ = _postcode_from(following)
                town = locality_key(remainder)
                if town and not locality:
                    locality = remainder
                consumed.add(next_index)
                continue
            following_without_code, extra_code = _postcode_from(following)
            town = locality_key(following_without_code)
            if town and not locality:
                locality = following_without_code
                consumed.add(next_index)
                if extra_code and not postcode:
                    postcode = extra_code
                continue
            break

        recipient = ""
        building = ""
        preceding = index - 1
        if preceding >= 0 and preceding not in consumed and _BUILDING.fullmatch(raw_lines[preceding]):
            building = raw_lines[preceding]
            consumed.add(preceding)
            preceding -= 1
        if preceding >= 0 and preceding not in consumed and _recipient(raw_lines[preceding]):
            recipient = raw_lines[preceding]
            consumed.add(preceding)
        if building:
            street = f"{building}, {street}"
        consumed.add(index)
        fields = {
            "recipient": recipient,
            "street": street,
            "locality": locality,
            "postcode": postcode,
        }
        query = ", ".join(value for value in (street, locality, postcode) if value)
        if query:
            address_candidates[index] = (query, fields)

    candidates: list[tuple[str, dict[str, str] | None]] = []
    for index, line in enumerate(raw_lines):
        if index in address_candidates:
            candidates.append(address_candidates[index])
        elif (index not in consumed and not _ADDRESS_LABEL.fullmatch(line)
              and not _LABEL_NOISE.fullmatch(line) and not _MALTA.fullmatch(line)):
            candidates.append((line, None))

    if len(candidates) > 30:
        raise ValueError("The scan returned too many lines. Scan one label at a time.")
    rows = [query for query, _ in candidates]
    fields = {index: details for index, (_, details) in enumerate(candidates) if details is not None}
    return rows, fields
