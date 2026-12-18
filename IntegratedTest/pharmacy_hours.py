"""Small, conservative pharmacy.mt lookup for a single selected location."""
from html.parser import HTMLParser
import json
import math
import re
import unicodedata
from urllib.parse import urljoin, urlparse
import requests

BASE = 'https://www.pharmacy.mt/'
DAYS = ('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday')


def normalise(text):
    text = unicodedata.normalize('NFKD', text.casefold())
    return ' '.join(re.findall(r'[a-z0-9]+', ''.join(c for c in text if not unicodedata.combining(c))))


class SearchPage(HTMLParser):
    def __init__(self):
        super().__init__(); self.link = None; self.parts = []; self.results = []
    def handle_starttag(self, tag, attrs):
        if tag == 'a':
            self.link = dict(attrs).get('href'); self.parts = []
    def handle_data(self, data):
        if self.link is not None: self.parts.append(data)
    def handle_endtag(self, tag):
        if tag == 'a' and self.link is not None:
            self.results.append((self.link, ' '.join(self.parts))); self.link = None


class ListingPage(HTMLParser):
    def __init__(self):
        super().__init__(); self.script = False; self.jsonparts = []; self.metadata = []
        self.dayrow = False; self.parts = []; self.rows = []
    def finish_row(self):
        if self.dayrow:
            self.rows.append(' '.join(self.parts).strip()); self.dayrow = False; self.parts = []
    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'script' and attrs.get('type') == 'application/ld+json':
            self.script = True; self.jsonparts = []
        if tag == 'li':
            self.finish_row()
            classes = (attrs.get('class') or '').split()
            if 'px-7' in classes and 'py-2' in classes:
                self.dayrow = True
    def handle_data(self, data):
        if self.script: self.jsonparts.append(data)
        if self.dayrow and data.strip(): self.parts.append(data.strip())
    def handle_endtag(self, tag):
        if tag == 'script' and self.script:
            try: self.metadata.append(json.loads(''.join(self.jsonparts)))
            except ValueError: pass
            self.script = False
        if tag == 'li': self.finish_row()
    def close(self):
        super().close(); self.finish_row()


def parse_periods(value):
    if not value or 'closed' in value.casefold(): return None
    result = []
    for part in value.split(','):
        match = re.fullmatch(r'\s*(\d{1,2})(?::(\d{2}))?\s*(am|pm)\s*[–—-]\s*(\d{1,2})(?::(\d{2}))?\s*(am|pm)\s*', part, re.I)
        if not match: return None
        a, am, ap, b, bm, bp = match.groups()
        def clock(hour, minute, meridian):
            hour, minute = int(hour), int(minute or 0)
            if not (1 <= hour <= 12 and 0 <= minute < 60): raise ValueError()
            return (hour % 12 + (12 if meridian.lower() == 'pm' else 0))*60 + minute
        try: start, end = clock(a, am, ap), clock(b, bm, bp)
        except ValueError: return None
        if start >= end or (result and start < result[-1][1]): return None
        result.append((start, end))
    return [[f'{a//60:02d}:{a%60:02d}', f'{b//60:02d}:{b%60:02d}'] for a,b in result]


def get_page(url, params=None):
    if urlparse(url).hostname != 'www.pharmacy.mt' or urlparse(url).scheme != 'https':
        raise ValueError('Unexpected website address.')
    with requests.get(url, params=params, timeout=6, allow_redirects=False, stream=True,
                      headers={'User-Agent': 'RoutesPersonalHoursLookup/1.0'}) as response:
        response.raise_for_status()
        if response.status_code != 200: raise ValueError('Website redirected the request.')
        content = bytearray()
        for chunk in response.iter_content(16384):
            content.extend(chunk)
            if len(content) > 1_000_000: raise ValueError('Website response was too large.')
        return content.decode('utf-8', errors='replace')


def lookup(name, latitude, longitude):
    """Return matching regular hours for user review, or no result."""
    search = SearchPage(); search.feed(get_page(urljoin(BASE, 'search/'), {'q': name}))
    wanted = normalise(name)
    urls = []
    for href, label in search.results:
        url = urljoin(BASE, href)
        if wanted and wanted in normalise(label) and urlparse(url).hostname == 'www.pharmacy.mt':
            if url not in urls: urls.append(url)
    if len(urls) != 1: return None
    listing = ListingPage(); listing.feed(get_page(urls[0])); listing.close()
    businesses = [x for x in listing.metadata if isinstance(x, dict) and x.get('@type') == 'LocalBusiness']
    if len(businesses) != 1: return None
    business = businesses[0]
    if normalise(business.get('name', '')) != wanted: return None
    try:
        geo = business['geo']; lat, lon = float(geo['latitude']), float(geo['longitude'])
        latitude, longitude = float(latitude), float(longitude)
        distance = math.hypot((lat-latitude)*111_000, (lon-longitude)*111_000*math.cos(math.radians(latitude)))
        if not math.isfinite(distance) or distance > 150: return None
    except (KeyError, TypeError, ValueError): return None
    hours = {}
    for row in listing.rows:
        for day in DAYS[:-1]:
            if row.startswith(day + ' '):
                periods = parse_periods(row[len(day):].strip())
                if periods: hours[day] = periods
    if not hours: return None
    return {'hours': hours, 'url': urls[0], 'address': business.get('address', {})}
