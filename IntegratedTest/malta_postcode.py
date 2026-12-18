"""Canonical text format for Maltese postcodes, not an address validator."""
import re

_POSTCODE = re.compile(r"(?<!\w)([A-Za-z]{3})[ \t-]*([0-9]{4})(?!\w)")


def _format_match(match):
    return f"{match[1].upper()} {match[2]}"


def canonical_postcode(value):
    match = _POSTCODE.fullmatch(value.strip())
    return _format_match(match) if match else ""


def postcode_codes(address):
    if not isinstance(address, str) or address.strip().startswith(("http://", "https://")):
        return set()
    return {_format_match(match) for match in _POSTCODE.finditer(address)}


def format_address_postcodes(address):
    if not isinstance(address, str) or address.strip().startswith(("http://", "https://")):
        return address
    return _POSTCODE.sub(_format_match, address)
