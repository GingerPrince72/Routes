"""Coordinate-aware, offline OCR for the photo review. Never writes routes."""
from __future__ import annotations

import csv
from collections import defaultdict
import io
import json
import logging
import os
from pathlib import Path
import shutil
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from PIL import ImageOps

_STREET = re.compile(r"\b(?:triq|trejq(?:a|et)|misra[hħ]|pjazza|sqaq|vjal|passa[ġg][ġg]|street|road|avenue|lane|square)\b", re.I)
_POSTCODE = re.compile(r"\b[A-Z]{3}\s*\d{4}\b", re.I)
_MAX_VISIBLE = 18
_BUILDING = re.compile(r'^\s*[A-Z]?\d+[A-Z]?[\s-]+(?:[\w-]+\s+){0,3}(?:towers?|building|block|house|court|apartments?)\.?$', re.I)
_FLAT = re.compile(r'^\s*(?:flat|apt|apartment|unit|floor)\b', re.I)
_STREET_SHAPE = re.compile(r'\b(?:teiq|tariq|tri[gq]|tr[i1l]q|t[er][il]q)\b', re.I)
_COUNTRY = re.compile(r'^\s*malta\s*[.!]?$', re.I)
_SHORT_NAME = re.compile(r"^[^\W\d_]+(?:[ '\-][^\W\d_]+){0,3}[.!]?$",re.UNICODE)


def _looks_like_locality(text):
    # The Routes locality dictionary is optional for standalone photo testing.
    try:
        from location_search import locality_key
    except ImportError:
        locality_key = None
    return bool(_POSTCODE.search(text) or (locality_key and locality_key(text)))


def _adjacent(first, second):
    height = max(first.bottom-first.top, second.bottom-second.top)
    horizontally_overlaps = min(first.right, second.right) >= max(first.left, second.left)-height*.18
    return horizontally_overlaps and 0 <= second.top-first.bottom <= max(18,height*.8)


def _country_marker(text):
    # A distant relative of "Malta" is useful only as layout evidence. It
    # never becomes part of the address text or changes the possible town.
    word = re.sub(r'[^a-z]', '', text.casefold())
    if not 4 <= len(word) <= 6:
        return False
    return word == 'malta' or ('malt' in word) or word in {'mallta','maltta'}


def _handwritten_address(lines):
    # Low certainty only. Restrict the proposal to a house/street shape and a
    # compact contiguous block. Never infer a different town or digits here.
    for i, street in enumerate(lines):
        if not re.match(r'^\s*\d[\d \-/]{0,8}[\s,]', street.text):
            continue
        if not (_STREET.search(street.text) or _STREET_SHAPE.search(street.text) or re.search(r'\bteig\b',street.text,re.I)):
            continue
        before = lines[i-1] if i and _FLAT.search(lines[i-1].text) and _adjacent(lines[i-1], street) else None
        following = []
        previous = street
        for row in lines[i+1:i+4]:
            if not _adjacent(previous, row):
                break
            if _country_marker(row.text):
                break
            if not row.text or (_STREET.search(row.text) and not _looks_like_locality(row.text)):
                break
            if not (_SHORT_NAME.fullmatch(row.text.strip()) or _looks_like_locality(row.text)):
                break
            following.append(row)
            previous = row
            if _looks_like_locality(row.text):
                break
        if not following:
            continue
        town = following[-1]
        next_i = i + len(following) + 1
        country_below = next_i < len(lines) and _country_marker(lines[next_i].text) and _adjacent(town, lines[next_i])
        if not (_looks_like_locality(town.text) or (before and country_below and len(following) >= 1)):
            continue
        covered = ([before] if before else [])+[street]+following
        words = ' '.join(x.text.strip(' .,:;') for x in [street]+following[:-1])
        words += ', ' + town.text.strip(' .,:;')
        if before:
            words = before.text.strip(' .,:;')+', '+words
        if not _plausible(words):
            continue
        merged = Region(words,min(x.left for x in covered),covered[0].top,
                        max(x.right for x in covered),covered[-1].bottom,-1)
        first = i-1 if before else i
        return lines[:first]+[merged]+lines[next_i:], [first]
    return None


@dataclass(frozen=True)
class Region:
    text: str
    left: int
    top: int
    right: int
    bottom: int
    confidence: float

    def display(self, size):
        width, height = size
        values = (self.left / width, self.top / height, self.right / width, self.bottom / height)
        return [round(max(0, min(1, n)), 5) for n in values]


def _plausible(text):
    return 3 <= len(text) <= 120 and len(text.split()) <= 12 and sum(c.isalpha() for c in text) >= 3


def printed_regions(tsv, size):
    """Group positively identified words by OCR line, not as one page transcript."""
    groups = defaultdict(list)
    fieldnames = ('level','page_num','block_num','par_num','line_num','word_num','left','top',
                  'width','height','conf','text')
    for row in csv.DictReader(io.StringIO(tsv), fieldnames=fieldnames, delimiter='\t'):
        if row.get('level') != '5' or not (word := (row.get('text') or '').strip()):
            continue
        try:
            confidence = float(row['conf'])
            if not 0 <= confidence <= 100:
                continue
            x, y, w, h = [int(row[k]) for k in ('left', 'top', 'width', 'height')]
            if min(x,y) < 0 or min(w,h) <= 0 or x+w > size[0] or y+h > size[1]:
                continue
            key = tuple(row[k] for k in ('page_num', 'block_num', 'par_num', 'line_num'))
        except (KeyError, ValueError, TypeError):
            continue
        groups[key].append((word, confidence, x,y,x+w,y+h))
    lines = []
    for group in groups.values():
        group.sort(key=lambda word: word[2])
        text = ' '.join(word[0] for word in group)
        scores = [word[1] for word in group]
        if not _plausible(text) or min(scores) < 38 or sum(scores)/len(scores) < 70:
            continue
        lines.append(Region(text, min(w[2] for w in group), min(w[3] for w in group),
                            max(w[4] for w in group), max(w[5] for w in group), sum(scores)/len(scores)))
    return sorted(lines, key=lambda row: (row.top, row.left))


def _address_merge(lines):
    """Join only a confident nearby postcode continuation, never an arbitrary next line."""
    merged = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if i+1 < len(lines) and _STREET.search(line.text):
            continuation = lines[i+1]
            gap = continuation.top - line.bottom
            near = abs(line.left - continuation.left) <= max(15, line.bottom-line.top)
            if near and 0 <= gap <= max(22, (line.bottom-line.top)*2) and _looks_like_locality(continuation.text) and not _STREET.search(continuation.text):
                combined = line.text.strip(' ,;') + ', ' + continuation.text.strip(' ,;')
                building = merged[-1] if merged else None
                if (building and _POSTCODE.search(continuation.text) and _BUILDING.fullmatch(building.text)
                        and _adjacent(building, line)
                        and _plausible(building.text + ', ' + combined)):
                    merged.pop()
                    combined = building.text + ', ' + combined
                else:
                    building = None
                if _plausible(combined):
                    first = building or line
                    merged.append(Region(combined, min(first.left, line.left, continuation.left), first.top,
                                         max(first.right, line.right, continuation.right), continuation.bottom,
                                         min(first.confidence, line.confidence, continuation.confidence)))
                    i += 2
                    continue
        merged.append(line)
        i += 1
    return merged


def _windows_printed_regions(image, size):
    script = Path(__file__).with_name('routes_windows_ocr.ps1')
    try:
        with tempfile.TemporaryDirectory(prefix='routes-ocr-') as work:
            photo = Path(work) / 'photo.png'
            photo.write_bytes(image)
            job = subprocess.run(
                ['powershell.exe', '-NoProfile', '-NonInteractive', '-File', str(script), str(photo)],
                capture_output=True, timeout=8, check=False,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        if job.returncode:
            return []
        rows = json.loads(job.stdout.decode('utf-8-sig'))
        if not isinstance(rows, list):
            return []
        regions = []
        for row in rows:
            text = row['text'].strip()
            x, y, right, bottom = (int(row[key]) for key in ('left','top','right','bottom'))
            if _plausible(text) and 0 <= x < right <= size[0] and 0 <= y < bottom <= size[1]:
                regions.append(Region(text, x, y, right, bottom, 0))
        return sorted(regions, key=lambda row: (row.top, row.left))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.TimeoutExpired):
        return []


class ScannerUnavailable(RuntimeError):
    pass


def _server_ocr_passes(image, size, mode='page'):
    node = shutil.which('node')
    if not node and sys.platform == 'win32':
        candidate = Path(os.environ.get('ProgramFiles', 'C:/Program Files')) / 'nodejs' / 'node.exe'
        node = str(candidate) if candidate.is_file() else None
    if not node:
        raise ScannerUnavailable('The scanner is unavailable. You can still add the address manually.')
    try:
        job = subprocess.run(
            [node, str(Path(__file__).with_name('routes_server_ocr.cjs')), mode],
            input=image, capture_output=True, timeout=9, check=False,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        if job.returncode:
            raise OSError('OCR subprocess returned an error')
    except (OSError, subprocess.TimeoutExpired) as exc:
        logging.getLogger('routes.scanner').warning('Routes scanner unavailable: %s', type(exc).__name__)
        raise ScannerUnavailable('The scanner is unavailable. You can still add the address manually.') from exc
    try:
        passes = json.loads(job.stdout)
        if not isinstance(passes, list):
            raise ValueError('OCR response was not a list')
        return [printed_regions(tsv, size) for tsv in passes if isinstance(tsv, str)]
    except (ValueError, TypeError) as exc:
        raise ScannerUnavailable('The scanner is unavailable. You can still add the address manually.') from exc


def _street_in_address_gap(photo, rows):
    # Re-read the space between neighbouring building and postcode lines.
    for building, town in zip(rows, rows[1:]):
        if not (_BUILDING.fullmatch(building.text) and _POSTCODE.search(town.text)):
            continue
        height = max(building.bottom-building.top, town.bottom-town.top)
        gap = town.top - building.bottom
        if not height * .65 <= gap <= height * 3 or abs(building.left-town.left) > height:
            continue
        left = max(0, min(building.left,town.left) - height//2)
        top = building.bottom + 1
        right = min(photo.width, max(building.right,town.right) + height*4)
        bottom = town.top
        cropped = ImageOps.autocontrast(ImageOps.grayscale(photo.crop((left,top,right,bottom))))
        border = 16
        crop = ImageOps.expand(cropped, border=border, fill=255)
        data = io.BytesIO()
        crop.save(data, format='PNG')
        try:
            candidates = _server_ocr_passes(data.getvalue(), crop.size, 'line')
        except ScannerUnavailable:
            return None
        found = [row for result in candidates for row in result
                 if _STREET.search(row.text) and sum(c.isalpha() for c in row.text) >= 6]
        if len(found) != 1:
            continue
        row = found[0]
        if row.left < border or row.top < border or row.right > crop.width-border or row.bottom > crop.height-border:
            continue
        return Region(row.text, row.left+left-border, row.top+top-border,
                      row.right+left-border, row.bottom+top-border, row.confidence)
    return None


def _server_printed_regions(image, photo):
    all_rows = _server_ocr_passes(image, photo.size)
    def score(rows):
        merged = _address_merge(rows)
        return (sum(bool(_STREET.search(r.text) and _POSTCODE.search(r.text)) for r in merged),
                sum(bool(_STREET.search(r.text)) for r in rows),
                len(rows), sum(r.confidence for r in rows))
    rows = max(all_rows, key=score, default=[])
    if not any(_STREET.search(row.text) for row in rows):
        street = _street_in_address_gap(photo, rows)
        if street is not None:
            rows = sorted([*rows, street], key=lambda row: (row.top,row.left))
    logging.getLogger('routes.scanner').warning('Routes scanner: shared Tesseract 7 runtime; %d lines, street=%s.',
                                               len(rows), any(_STREET.search(row.text) for row in rows))
    return _address_merge(rows)


def _recognize_printed(photo):
    image = io.BytesIO()
    photo.save(image, format='PNG')
    if os.getenv('ROUTES96_TRIAL_MODE') == '1':
        try:
            return _server_printed_regions(image.getvalue(), photo)
        except ScannerUnavailable:
            # The Dellboy trial has Windows OCR available locally. Keep the
            # fast server reader as the first choice, but don't make photo
            # review unusable when its optional Node package is missing.
            if sys.platform == 'win32':
                fallback = _windows_printed_regions(image.getvalue(), photo.size)
                if fallback:
                    logging.getLogger('routes.scanner').warning(
                        'Routes scanner: using Windows OCR fallback; %d lines.',
                        len(fallback),
                    )
                    return _address_merge(fallback)
            raise
    try:
        job = subprocess.run(['tesseract', 'stdin', 'stdout', '-l', 'eng', '--psm', '11', 'tsv'],
                             input=image.getvalue(), capture_output=True, timeout=4, check=False)
    except (OSError, subprocess.TimeoutExpired):
        job = None
    rows = (printed_regions(job.stdout.decode('utf-8', 'replace'), photo.size)
            if job is not None and job.returncode == 0 else [])
    if not any(_STREET.search(row.text) for row in rows) and sys.platform == 'win32':
        fallback = _windows_printed_regions(image.getvalue(), photo.size)
        if any(_STREET.search(row.text) for row in fallback) or not rows:
            rows = fallback
    return _address_merge(rows)


def choose_regions(printed, layout, handwriting):
    """A printed address takes precedence. Preserve other lines in the review image."""
    address_regions = [i for i, row in enumerate(printed) if _STREET.search(row.text)]
    if address_regions and len(printed) <= _MAX_VISIBLE:
        return printed, address_regions
    if layout and len(layout) == len(handwriting) and len(layout) <= _MAX_VISIBLE:
        lines = []
        used_printed = set()
        for (_, box), text in zip(layout, handwriting):
            left, top, right, bottom = box
            hits = [(index, row) for index, row in enumerate(printed) if index not in used_printed
                    and min(row.right, right) > max(row.left, left)
                    and top <= (row.top + row.bottom)/2 <= bottom]
            if len(hits) == 1:
                index, row = hits[0]
                used_printed.add(index)
                lines.append(row)
            else:
                lines.append(Region(text if _plausible(text) else '', *box, -2))
        lines.extend(row for index, row in enumerate(printed) if index not in used_printed)
        lines.sort(key=lambda row: (row.top, row.left))
        if grouped := _handwritten_address(lines):
            return grouped
        if any(row.text for row in lines) and len(lines) <= _MAX_VISIBLE:
            if any(_POSTCODE.search(row.text) for row in lines) and not any(_STREET.search(row.text) for row in lines):
                return lines, []
            return lines, [i for i, row in enumerate(lines) if row.text]
    if printed and len(printed) <= _MAX_VISIBLE:
        if any(_POSTCODE.search(row.text) for row in printed):
            # Let the driver inspect partial reads without suggesting letterhead as deliveries.
            return printed, []
        return printed, list(range(len(printed)))
    return [], []

