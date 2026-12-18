"""Offline street spelling hints, never a geocoder or house-number validator."""
import gzip
import json
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
import re
import unicodedata

OSM_SOURCE = 'https://www.openstreetmap.org/copyright'


def _key(value):
    text = ''.join(c for c in unicodedata.normalize('NFKD', value.casefold().replace(chr(295), 'h'))
                   if not unicodedata.combining(c))
    return ' '.join(re.findall(r'[a-z]+', text))


def _town_key(value):
    return re.sub(r'^(?:il|is|ix|it|ir|in|iz|tal|tas|hal|haz|l)\s+', '', _key(value))


@lru_cache(maxsize=1)
def _load():
    path = Path(__file__).with_name('malta-oss-street-reference.json.gz')
    try:
        if path.stat().st_size > 250_000:
            return {}
        with gzip.open(path, 'rb') as stream:
            raw = stream.read(750_001)
        if len(raw) > 750_000:
            return {}
        return json.loads(raw)['localities']
    except (OSError, EOFError, ValueError, KeyError):
        return {}


def _fit(query, options, *, normalize, threshold, margin):
    keys = {}
    for value in options:
        keys.setdefault(normalize(value), value)
    ranks = sorted(((SequenceMatcher(None, query, variant, autojunk=False).ratio(), value)
                    for variant, value in keys.items() if variant), reverse=True)
    if not ranks or ranks[0][0] < threshold:
        return None
    if len(ranks) > 1 and ranks[0][0] < 1 and ranks[0][0] - ranks[1][0] < margin:
        return None
    return ranks[0][1]


def suggest_photo_street(review_text, *, localities=None):
    """Offer one clear street/town reading; never return a number or add any stop."""
    if not isinstance(review_text, str) or not 8 <= len(review_text) <= 180:
        return None
    fields = [part.strip() for part in review_text.split(',') if part.strip()]
    if len(fields) < 2:
        return None
    town_input = _town_key(fields[-1])
    street_input = _key(' '.join(fields[:-1]))
    if len(town_input) < 4 or len(street_input) < 8 or len(street_input.split()) < 2:
        return None
    index = _load() if localities is None else localities
    town = _fit(town_input, index, normalize=_town_key, threshold=.65, margin=.14)
    if not town:
        return None
    def street_key(value):
        words = _key(value).split()
        if len(words) >= 2 and words[0] in ('triq', 'street', 'road', 'vjal', 'pjazza', 'sqaq'):
            words = words[1:]
        if len(words) >= 2 and words[0] in ('il', 'l', 'is', 'it', 'ix'):
            words = words[1:]
        return ' '.join(words)

    content = street_key(street_input)
    # OCR may corrupt the generic prefix. Compare the proper name as well,
    # and never allow the generic prefix to inflate the name's confidence.
    first, _, tail = street_input.partition(' ')
    if content == street_input and len(tail) >= 6 and len(first) == 4:
        if SequenceMatcher(None, first, 'triq', autojunk=False).ratio() >= .5:
            content = tail
    if len(content) < 4:
        return None
    local_names = index[town]
    is_exact_elsewhere = any(
        _key(value) == street_input for other, names in index.items() if other != town for value in names
    )
    if is_exact_elsewhere and not any(_key(value) == street_input for value in local_names):
        return None
    street = _fit(content, local_names, normalize=street_key, threshold=.74, margin=.12)
    if not street and sum(len(word) >= 4 for word in content.split()) >= 2:
        street = _fit(content, local_names, normalize=street_key, threshold=.72, margin=.20)
    if not street or any(c.isdigit() for c in street + town):
        return None
    return f'{street}, {town}'
