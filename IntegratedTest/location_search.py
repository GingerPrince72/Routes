"""Local, non-network search over saved delivery locations."""
import re
import unicodedata

_LOCALITIES = frozenset("""
attard|balzan|birgu|birkirkara|birzebbuga|bormla|dingli|fgura|floriana|fontana|
ghajnsielem|gharb|gharghur|ghasri|ghaxaq|gudja|gzira|hamrun|iklin|isla|kalkara|
kercem|kirkop|lija|luqa|marsa|marsaskala|marsaxlokk|mdina|mellieha|mgarr|mosta|
mqabba|msida|mtarfa|munxar|nadur|naxxar|paola|pembroke|pieta|qala|qormi|qrendi|
rabat|safi|san giljan|san gwann|san lawrenz|san pawl il bahar|sannat|santa lucija|
santa venera|siggiewi|sliema|swieqi|ta xbiex|tarxien|valletta|victoria|xaghra|
xewkija|xghajra|zabbar|zebbug|zejtun|zurrieq|bugibba|qawra|bahar ic caghaq|
kappara|ibrag|tal ibrag|madliena|bidnija|paceville|mriehel|wardija|marsalforn|
xlendi|manikata|fleur de lys|swatar|birguma|san andrija|santa marija estate
""".replace('\n', '').split('|'))
_ALIASES = {
    'cospicua': 'bormla', 'marsascala': 'marsaskala', 'senglea': 'isla',
    'vittoriosa': 'birgu', 'st julian s': 'san giljan', 'st julians': 'san giljan',
    'st john': 'san gwann', 'st john s': 'san gwann', 'st johns': 'san gwann',
    'st paul s bay': 'san pawl il bahar', 'st pauls bay': 'san pawl il bahar',
    'st paul bay': 'san pawl il bahar', 'st andrew s': 'san andrija',
    'st andrews': 'san andrija', 'hal hal far': 'hal far', 'hal far': 'hal far',
    'tal ibrag': 'ibrag', 'birkirkara fleur de lys': 'fleur de lys',
    'wied il ghajn': 'marsaskala', 'rahal gdid': 'paola',
    'imqabba': 'mqabba', 'imtarfa': 'mtarfa', 'imsida': 'msida', 'furjana': 'floriana',
}
_ARTICLE = re.compile(r'^(?:hal|haz|hat|hax|had|h|il|is|it|iz|ix|ir|in|tas|tan|tal|l|b) ')
_POSTCODE = re.compile(r'\b[A-Z]{3}\s*\d{3,4}\b', re.IGNORECASE)
_STREET_BOUNDARY = re.compile(r'\b(?:triq|sqaq|telgha|street|road|avenue|lane|drive|close|square)$')


def normalise_location_text(value):
    text = unicodedata.normalize("NFKD", str(value or "").casefold().replace("ħ", "h"))
    return ' '.join(re.findall(r'[^\W_]+', ''.join(c for c in text if not unicodedata.combining(c))))


def locality_key(value):
    key = normalise_location_text(value)
    for candidate in (key, _ARTICLE.sub('', key)):
        if candidate in _ALIASES:
            return _ALIASES[candidate]
        if candidate in _LOCALITIES:
            return candidate
    return ''


def _address_parts(row):
    return [part.strip(" .") for part in re.split(r'[,;\n]+', str(row.get('address') or '')) if part.strip()]


def location_locality(row):
    """Return display locality from structured data or a dedicated address field."""
    for field in ('locality', 'town', 'city'):
        town = str(row.get(field) or '').strip()
        if town:
            return town
    adjacent_postcode = False
    for part in reversed(_address_parts(row)):
        clean = _POSTCODE.sub('', part).strip(" .")
        if locality_key(clean):
            return clean
        if normalise_location_text(part) in ('malta', 'gozo'):
            continue
        if _POSTCODE.fullmatch(part):
            adjacent_postcode = True
            continue
        # A postcode anchors an unpunctuated address; a street ending in a
        # town's name without a separator does not establish a locality.
        if clean != part or adjacent_postcode:
            _, town = _town_suffix(normalise_location_text(clean))
            if town:
                return _LOCALITY_LABELS.get(town, town.title())
        adjacent_postcode = False
    return ''


def _town_suffix(query):
    words = query.split()
    # Longest first, e.g. San Pawl il-Baħar rather than a shorter alias.
    for i in range(1, len(words)):
        head = ' '.join(words[:i])
        tail = ' '.join(words[i:])
        town = locality_key(tail)
        if not town:
            continue
        if _STREET_BOUNDARY.search(_ARTICLE.sub('', head)) or _STREET_BOUNDARY.search(
            re.sub(r' (?:il|is|it|iz|ix|ir|in|l|ta|tal|tas|tan)$', '', head)
        ):
            continue
        return head.removesuffix(' in'), town
    return query, ''


def split_location_query(value):
    """Return (search text, explicit town key); a town by itself stays searchable."""
    value = str(value or '').strip()
    if not value:
        return '', ''
    # A comma disambiguates town qualifiers from names that resemble streets.
    if len(parts := re.split(r'[,;\n]+', value)) > 1:
        for i in range(len(parts) - 1, 0, -1):
            town = locality_key(_POSTCODE.sub('', parts[i]).strip())
            if town and all(
                not normalise_location_text(_POSTCODE.sub('', part)) or
                normalise_location_text(_POSTCODE.sub('', part)) == 'malta'
                for part in parts[i+1:]
            ):
                search = ' '.join(parts[:i] + [part for part in parts[i+1:] if _POSTCODE.search(part)])
                if postcode := _POSTCODE.search(parts[i]):
                    search += ' ' + postcode.group()
                return normalise_location_text(search), town
    norm = normalise_location_text(value)
    return (norm, '') if locality_key(norm) else _town_suffix(norm)


_LOCALITY_LABELS = {
    'ta xbiex': "Ta' Xbiex",
    'gzira': 'Gżira', 'zabbar': 'Ħaż-Żabbar', 'zebbug': 'Żebbuġ',
    'san gwann': 'San Ġwann', 'san giljan': 'San Ġiljan',
    'san pawl il bahar': 'San Pawl il-Baħar', 'qormi': 'Qormi',
    'hamrun': 'Ħamrun', 'mellieha': 'Mellieħa', 'birzebbuga': 'Birżebbuġa',
    'siggiewi': 'Siġġiewi', 'zurrieq': 'Żurrieq', 'zejtun': 'Żejtun',
    'bugibba': 'Buġibba', 'pieta': 'Pietà', 'mgarr': 'Mġarr', 'gharghur': 'Għargħur',
}
_LOCALITY_SPELLINGS = tuple(sorted(_LOCALITIES | _ALIASES.keys()))
_LAST_WORD = re.compile(r"[^\W_]+(?:[-’'][^\W_]+)*", re.UNICODE)


def _one_text_edit(source, target):
    if source == target or abs(len(source) - len(target)) > 1:
        return False
    if len(source) == len(target):
        mismatch = [i for i, (a, b) in enumerate(zip(source, target)) if a != b]
        return len(mismatch) == 1 or (
            len(mismatch) == 2 and mismatch[1] == mismatch[0] + 1 and
            source[mismatch[0]] == target[mismatch[1]] and
            source[mismatch[1]] == target[mismatch[0]]
        )
    shorter, longer = sorted((source, target), key=len)
    i = next((i for i, pair in enumerate(zip(shorter, longer)) if pair[0] != pair[1]), len(shorter))
    return shorter[i:] == longer[i + 1:]


def suggest_locality_corrections(query):
    """Offer up to two (label, replacement query) pairs; nothing is applied."""
    if not isinstance(query, str) or not 4 <= len(query.strip()) <= 240:
        return []
    search, known_town = split_location_query(query)
    if known_town or locality_key(search):
        return []
    words = list(_LAST_WORD.finditer(query))
    if not words or any(char.isdecimal() for char in words[-1].group()):
        return []
    for index in range(max(0, len(words) - 5), len(words)):
        a, b = words[index].start(), words[-1].end()
        candidate = _ARTICLE.sub('', normalise_location_text(query[a:b]))
        if len(candidate.replace(' ', '')) < 4:
            continue
        if _STREET_BOUNDARY.search(normalise_location_text(query[:a])) and not query[:a].rstrip().endswith((',', ';')):
            continue
        keys = {
            locality_key(spelling)
            for spelling in _LOCALITY_SPELLINGS if _one_text_edit(candidate, spelling)
        }
        keys.discard('')
        if len(keys) > 2:
            return []
        if keys:
            labels = sorted(_LOCALITY_LABELS.get(key, key.title()) for key in keys)
            return [(label, query[:a] + label + query[b:]) for label in labels]
    return []



def row_in_locality(row, key):
    # Unknown structured localities are allowed in display, never guessed at.
    return not key or locality_key(location_locality(row)) == key


def phone_digits(value):
    return ''.join(char for char in str(value or '') if char.isdecimal())


def routing_fingerprint_location(location):
    """Exclude contact/display metadata from duplicate-charge fingerprints."""
    return {key: value for key, value in location.items()
            if key not in ('is_imported_pin', 'phone')}


def matches_location(location, query):
    """True for a literal saved name, address, town or phone match."""
    raw = str(query or '').strip()
    if not raw:
        return False
    if all(char.isdecimal() or char in '+-(). ' for char in raw):
        digits = phone_digits(raw)
        if digits and digits in phone_digits(location.get('phone')):
            return True
    norm, town = split_location_query(raw)
    if not norm or not row_in_locality(location, town):
        return False
    fields = [normalise_location_text(location.get(field)) for field in ('name', 'address')]
    fields.append(normalise_location_text(location_locality(location)))
    if any(field == norm for field in fields):
        return True
    if alias := locality_key(norm):
        if row_in_locality(location, alias):
            return True
    # House numbers and postcode numbers must match whole numeric tokens.
    numbers = set(re.findall(r'\d+', norm))
    if not numbers.issubset(re.findall(r'\d+', ' '.join(fields))):
        return False
    return any(norm in field for field in fields) or (
        bool(town) and set(norm.split()).issubset(' '.join(fields).split())
    )

def suggest_saved_corrections(query, locations):
    """Return up to three explicit one-edit search alternatives, without adding stops."""
    if not isinstance(query, str) or not 4 <= len(query.strip()) <= 240:
        return []
    locations = list(locations)
    if any(matches_location(row, query) for row in locations):
        return []
    towns = suggest_locality_corrections(query)
    if towns:
        return towns
    search, town = split_location_query(query)
    if not search:
        return []
    needle = search.split()
    alternatives = {}
    for row in locations:
        if not row_in_locality(row, town):
            continue
        display_town = _LOCALITY_LABELS.get(town, town.title())
        name = str(row.get('name') or '')
        texts = [name, *_address_parts(row)]
        for field in texts:
            parts = list(_LAST_WORD.finditer(field))
            for i in range(len(parts) - len(needle) + 1):
                phrase = field[parts[i].start():parts[i + len(needle) - 1].end()]
                words = normalise_location_text(phrase).split()
                different = [(a, b) for a, b in zip(words, needle) if a != b]
                if (len(words) != len(needle) or len(different) != 1
                        or not all(word.isalpha() and len(word) >= 3 for word in different[0])
                        or not _one_text_edit(*different[0])):
                    continue
                replacement = f'{phrase}, {display_town}' if town else phrase
                alternatives.setdefault(normalise_location_text(replacement), replacement)
                if len(alternatives) > 3:
                    return []
    return [(label, label) for label in sorted(alternatives.values(), key=str.casefold)]
