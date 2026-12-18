"""Rank saved outlet matches and validate explicit screen selections."""
import re
import unicodedata
from dataclasses import dataclass
from uuid import uuid4

from route_assistant import interpret_command
from stop_entry import match_saved_outlets


@dataclass(frozen=True)
class Offer:
    token: str
    draft: tuple
    candidates: tuple  # immutable (id, name, address) records


def answer_word(text):
    words = ' '.join(re.findall(r"[a-z]+", text.casefold()))
    if words in {'yes', 'yes please', 'yes add it', 'add it', 'confirm'}:
        return 'yes'
    if words in {'no', 'no thanks', 'no next', 'next', 'next one', 'try the next one'}:
        return 'no'
    if words in {'cancel', 'stop', 'cancel request'}:
        return 'cancel'
    return ''


# Standalone locality fields only; never guess from the end of a street name.
# Malta Local Government Division: https://localgovernment.gov.mt/public-bodies/
_LOCALITIES = frozenset("""
attard|balzan|birgu|birkirkara|birzebbuga|bormla|cospicua|dingli|fgura|floriana|
fontana|ghajnsielem|gharb|gharghur|ghasri|ghaxaq|gudja|gzira|hamrun|iklin|isla|
kalkara|kercem|kirkop|lija|luqa|marsa|marsaskala|marsascala|marsaxlokk|mdina|
mellieha|mgarr|mosta|mqabba|msida|mtarfa|munxar|nadur|naxxar|paola|pembroke|
pieta|qala|qormi|qrendi|rabat|safi|san giljan|san gwann|san lawrenz|san pawl il bahar|
san pawl il bahar bugibba|sannat|santa lucija|santa venera|senglea|siggiewi|sliema|
st julian s|st julians|st paul s bay|st pauls bay|swieqi|ta xbiex|tarxien|valletta|
victoria|vittoriosa|xaghra|xewkija|xghajra|zabbar|zebbug|zejtun|zurrieq|
bugibba|qawra|bahar ic caghaq|kappara|ibrag|tal ibrag|madliena|bidnija|
paceville|mriehel|wardija|marsalforn|xlendi|mgarr ix xini|manikata|birkirkara fleur de lys|
fleur de lys|swatar|birguma|st andrew s|st andrews|san andrija|santa marija estate
""".replace('\n', '').split('|'))


def _normal_locality(text):
    text = text.casefold().replace('ħ', 'h')
    text = ''.join(c for c in unicodedata.normalize('NFKD', text) if not unicodedata.combining(c))
    return ' '.join(re.findall(r'[a-z]+', text))


def outlet_locality(address):
    for part in reversed(re.split(r'[,;\n]+', address or '')):
        town = re.sub(r'\b[A-Z]{3}\s*\d{3,4}\b', '', part).strip(" .")
        if not town or any(c.isdigit() for c in town):
            continue
        key = _normal_locality(town)
        bare = re.sub(r'^(?:hal|il|is|it|iz|ix|ir|in|l|b|ta|tal|tas|tan) ', '', key)
        if key in _LOCALITIES or bare in _LOCALITIES:
            return town
    return ''


# In the screen-selection flow recognition proposes outlets but cannot commit one.
_FINISHED = {
    'i m finished', 'im finished', 'i am finished', 'i m done', 'im done',
    'i am done', 'finished', 'all done', 'that s all', 'thats all',
    'stop', 'stop please', 'stop listening', 'end chat', 'stop chat', 'no more stops',
}
_OUTLET_CORRECTION = re.compile(
    r"^(?:(?:no|sorry)[, ]+)?(?:i meant|make that|change that to|actually add)[, ]+(.+)$",
    re.IGNORECASE,
)
_EXPLICIT_ADD = re.compile(
    r"^(?:(?:could|can|would) you )?(?:please )?(?:add|ad|adc|include|put) ",
    re.IGNORECASE,
)


def screen_chat_step(text, offer, draft, locations, by_id):
    """Return a shortlist and UI message. Never return an ID to add."""
    cleaned = text.strip().rstrip('?!.,')
    words = ' '.join(re.findall(r"[a-z]+", cleaned.casefold()))
    answer = answer_word(cleaned)
    if words in _FINISHED:
        return offer, 'Chat is off.', True, False
    if answer == 'cancel':
        return None, 'Matches cleared.', False, False
    if answer or words in {'yes i am', 'not yet', 'no not yet'}:
        return offer, '' if offer else 'Say an outlet name to search.', False, False

    correction = _OUTLET_CORRECTION.match(cleaned)
    if correction:
        command = 'Add ' + correction[1]
    elif _EXPLICIT_ADD.match(cleaned):
        command = re.sub(r'^(?:(?:could|can|would) you )?(?:please )?(?:ad|adc)\s+', 'Add ', cleaned, count=1, flags=re.IGNORECASE)
    else:
        command = 'Add ' + cleaned

    match = lambda term: match_saved_outlets(term, locations, limit=40, include_fuzzy=True)
    parsed = interpret_command(command, draft_stops=[by_id[i] for i in draft if i in by_id], match_stops=match)
    candidates = tuple(
        (int(item.id), str(by_id[item.id].get('name') or ''), str(by_id[item.id].get('address') or ''))
        for item in parsed.candidates if item.id in by_id and item.id not in draft
    ) if parsed.kind == 'add' else ()
    if candidates:
        return Offer(uuid4().hex, tuple(draft), candidates), '', False, False
    if 'already' in parsed.message.casefold():
        return None, 'That outlet is already in this route.', False, False
    return None, 'No saved outlets matched. You can edit what Routes heard and press Enter.', False, False


def screen_choice(offer, token, selected_id, draft, by_id):
    """Only an explicit on-screen choice may return an ID to add."""
    if not offer or offer.token != token or tuple(draft) != offer.draft or selected_id in draft:
        return None
    row = by_id.get(selected_id)
    if not row:
        return None
    identity = (selected_id, str(row.get('name') or ''), str(row.get('address') or ''))
    return selected_id if identity in offer.candidates else None


MAX_DICTATION = 2400
_STOP_COMMAND = re.compile(r'^stop(?:(?:\s*,\s*|\s+)please)?[.!?,…]*$', re.IGNORECASE)
_STOP_AT_END = re.compile(r'(?<=[.!?;,])\s+stop(?:(?:\s*,\s*|\s+)please)?[.!?,…]*$', re.IGNORECASE)


def dictation_chunk(text):
    """Recognise a separate Stop command, not part of an outlet name."""
    text = text.strip().strip('"“”').strip()
    if _STOP_COMMAND.fullmatch(text):
        return '', True
    marker = _STOP_AT_END.search(text)
    if marker:
        return text[:marker.start()].rstrip(' .!?;,'), True
    return text, False




def _dictation_name_key(text):
    text = re.sub(r"(?<=\w)['\u2019]s\b", '', text, flags=re.IGNORECASE)
    text = _normal_locality(text)
    text = re.sub(r'\bstationary\b', 'stationery', text)
    text = re.sub(r'\bby pass\b', 'bypass', text)
    return ' '.join(word for word in text.split() if word != 'and')


def _known_list_items(phrase, names):
    """Recognised outlets anchor the list without blocking on an unclear name."""
    def clean(value):
        value = re.sub(r'^(?:(?:could|can|would) you )?(?:please )?(?:add|ad|adc|include|put) (?:the )?',
                       '', value.strip(), flags=re.IGNORECASE)
        return re.sub(r' (?:to|in|on) (?:my |the |this )?(?:draft(?: route)?|route)[.!?]*$',
                      '', value, flags=re.IGNORECASE)

    def known(value):
        cleaned = clean(value)
        key = _dictation_name_key(cleaned)
        if key in names:
            return True
        parts = re.split(r',\s*|\s+in\s+', cleaned, maxsplit=1, flags=re.IGNORECASE)
        return len(parts) == 2 and _dictation_name_key(parts[0]) in names and bool(outlet_locality(parts[1]))

    if known(phrase):
        return [phrase]
    seams = list(re.finditer(r',\s+|\.\s+|\s+(?:and|then)\s+', phrase, flags=re.IGNORECASE))
    if not 1 <= len(seams) <= 11:
        return [phrase]
    starts = [0, *(m.end() for m in seams)]
    ends = [*(m.start() for m in seams), len(phrase)]
    # Maximise recognised text, then prefer fewer unknown groups and longer
    # names, so "Hair and Beauty" inside a known outlet is not split.
    tails = {len(starts): ((0, 0, 0), [])}
    for i in reversed(range(len(starts))):
        for j in reversed(range(i, len(ends))):
            fragment = phrase[starts[i]:ends[j]].strip()
            if not fragment:
                continue
            recognised = known(fragment)
            if not recognised and outlet_locality(fragment):
                # An isolated locality is not another stop.
                continue
            if j + 1 not in tails:
                continue
            (chars, unknown, groups), rest = tails[j + 1]
            score = (chars + (len(fragment) if recognised else 0),
                     unknown - int(not recognised), groups - 1)
            if i not in tails or score > tails[i][0]:
                tails[i] = (score, [fragment, *rest])
    score, parts = tails.get(0, ((0, 0, 0), [phrase]))
    return parts if score[0] else [phrase]


def dictation_matches(transcript, draft, locations, by_id):
    """Only invoked after Stop or an explicit text search."""
    phrases = re.split(r'\n+|;\s*|[.!?]\s+(?=(?:please\s+)?(?:add|include|put)\b)'
                       r'|\s+(?:and then|then|and)\s+(?=(?:please\s+)?(?:add|include|put)\b)',
                       transcript, flags=re.IGNORECASE)
    names = {_dictation_name_key(str(row.get('name') or '')) for row in locations}
    names.discard('')
    phrases = [part for phrase in phrases for part in _known_list_items(phrase, names)]
    groups = []
    seen = set()
    for phrase in (p.strip(' .,') for p in phrases):
        if not phrase or phrase.casefold() in seen:
            continue
        seen.add(phrase.casefold())
        offer, message, *_ = screen_chat_step(phrase, None, draft, locations, by_id)
        if offer or (message and message != 'Chat is off.'):
            groups.append((phrase, offer, message))
    return tuple(groups)
