"""Read stop-list photographs locally; never apply OCR guesses to a route."""
from __future__ import annotations

import base64
import binascii
import csv
from difflib import SequenceMatcher
import io
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import unicodedata

import streamlit as st
from streamlit.components.v1 import declare_component
from photo_review_regions import _recognize_printed, _STREET, choose_regions, ScannerUnavailable
from photo_list_ocr import decode_photo, ink_lines
from pilot_ui import outlet_label, set_review
from offline_photo_streets import OSM_SOURCE, suggest_photo_street
from location_search import locality_key, location_locality, row_in_locality, split_location_query, suggest_locality_corrections
from stop_entry import AddressScanError, match_saved_outlets, preselected_outlet_id

_PHOTO_PREVIEW = 'pilot_photo_preview'
_photo_overlay = declare_component('routes_photo_overlay', path=str(Path(__file__).with_name('address_camera')))
_MAX_ENCODED = 4_000_000
_MODEL_LOCK = threading.Lock()
_MODEL_FILES = ('tokenizer.json', 'onnx/encoder_model_quantized.onnx',
                'onnx/decoder_model_merged_quantized.onnx')


def _decode(encoded):
    if not isinstance(encoded, str) or not 1 <= len(encoded) <= _MAX_ENCODED:
        raise AddressScanError('Photo is too large or could not be read.')
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise AddressScanError('Could not read the photo.') from exc
    if not raw.startswith((b'\xff\xd8\xff', b'\x89PNG\r\n\x1a\n')):
        raise AddressScanError('Choose a JPEG or PNG photo.')
    return raw


def _printed_crop(crop):
    png = io.BytesIO()
    crop.save(png, format='PNG')
    try:
        job = subprocess.run(['tesseract', 'stdin', 'stdout', '-l', 'eng', '--psm', '7', 'tsv'],
                             input=png.getvalue(), capture_output=True, timeout=3, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ''
    if job.returncode:
        return ''
    words, scores = [], []
    for row in csv.DictReader(io.StringIO(job.stdout.decode('utf-8', 'replace')), delimiter='\t'):
        w = (row.get('text') or '').strip()
        try:
            score = float(row.get('conf', '-1'))
        except (ValueError, TypeError):
            continue
        if w and score >= 0:
            words.append(w)
            scores.append(score)
    value = ' '.join(words)
    if not 3 <= len(value) <= 120 or len(words) > 10 or sum(c.isalpha() for c in value) < 3:
        return ''
    if sum(scores)/len(scores) < 78 or min(scores) < 50:
        return ''
    return value


def _memory_ok():
    if not sys.platform.startswith('linux'):
        return True
    try:
        for record in Path('/proc/meminfo').read_text(encoding='ascii').splitlines():
            if record.startswith('MemAvailable:'):
                return int(record.split()[1]) >= 225_000
    except (OSError, ValueError):
        return False
    return False


def _handwriting(raw, folder):
    if not all((folder / f).is_file() for f in _MODEL_FILES):
        return []
    if not _memory_ok() or not _MODEL_LOCK.acquire(blocking=False):
        raise AddressScanError('The handwriting reader is busy. Wait a few seconds and try again.')
    lock_file = None
    try:
        if sys.platform.startswith('linux'):
            import fcntl
            fd = os.open(folder.parent/'scan.lock', os.O_CREAT | os.O_RDWR, 0o600)
            lock_file = os.fdopen(fd, 'rb+')
            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise AddressScanError('The handwriting reader is busy. Wait a few seconds and try again.') from exc
            if not _memory_ok():
                raise AddressScanError('The handwriting reader is busy. Wait a few seconds and try again.')
        env = dict(os.environ, ROUTES_OCR_MODEL_DIR=str(folder))
        child = subprocess.run([sys.executable, str(Path(__file__).with_name('photo_list_ocr.py'))],
                               input=raw, env=env, capture_output=True, timeout=25, check=False)
        if child.returncode:
            return []
        rows = json.loads(child.stdout)
        return rows if isinstance(rows, list) and all(isinstance(s, str) for s in rows) else []
    except AddressScanError:
        raise
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return []
    finally:
        if lock_file is not None:
            lock_file.close()
        _MODEL_LOCK.release()


def _read_handwritten_lines(layout, photo):
    # Read separate lines offline using the installed handwriting model.
    node = shutil.which('node')
    if not node and sys.platform == 'win32':
        program = Path(os.environ.get('ProgramFiles', 'C:/Program Files')) / 'nodejs' / 'node.exe'
        node = str(program) if program.is_file() else None
    local_app = os.environ.get('LOCALAPPDATA')
    default = str(Path(local_app)/'RoutesPilot/OCR-study/model-cache') if local_app else ''
    model_root = os.getenv('ROUTES_HANDWRITING_MODEL_ROOT', default)
    model = Path(model_root)/'Xenova/trocr-small-handwritten'
    if (not node or not model_root or not 1 <= len(layout) <= 18
            or not all((model / name).is_file() for name in _MODEL_FILES)):
        return []
    if not _MODEL_LOCK.acquire(blocking=False):
        return []
    try:
        # Keep the original marker strokes while normalising uneven lighting.
        from PIL import ImageOps
        crops = []
        for clean, box in layout:
            natural = ImageOps.autocontrast(ImageOps.grayscale(photo.crop(box)))
            natural = ImageOps.expand(natural, border=15, fill=255)
            if natural.width < 32 or natural.height < 20:
                natural = clean
            png = io.BytesIO()
            natural.save(png, format='PNG')
            crops.append(base64.b64encode(png.getvalue()).decode('ascii'))
        job = subprocess.run(
            [node, str(Path(__file__).with_name('routes_handwriting_ocr.mjs')), model_root],
            input=json.dumps(crops).encode('ascii'), capture_output=True, timeout=20,
            check=False, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        if job.returncode:
            return []
        rows = json.loads(job.stdout)
        if isinstance(rows, list) and len(rows) == len(layout) and all(isinstance(s, str) for s in rows):
            logging.getLogger('routes.scanner').warning('Routes handwriting: %d line regions, %d reads.',
                                                       len(layout), sum(bool(s.strip()) for s in rows))
            return rows
        return []
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return []
    finally:
        _MODEL_LOCK.release()


def extract_stop_lines(encoded):
    raw = _decode(encoded)
    try:
        crops = ink_lines(decode_photo(raw))
    except (OSError, ValueError, Warning) as exc:
        raise AddressScanError('Could not open this photo. Try a single clear photo of the list.') from exc
    if not crops:
        raise AddressScanError('Could not find clear lines. Photograph the list straight-on in even light, or paste it under Import.')
    folder = Path(os.environ.get('ROUTES_OCR_MODEL_DIR', str(Path.home()/'routes96-ocr'/'model')))
    # Printed OCR can accept clean names and is conservative on handwriting.
    # Limit legacy OCR work before falling back to the handwritten reader.
    printed = [_printed_crop(crop) for crop in crops] if len(crops) <= 8 else [''] * len(crops)
    if all(printed):
        return printed
    try:
        handwriting = _handwriting(raw, folder)
    except AddressScanError:
        if not any(printed):
            raise
        handwriting = []
    if len(handwriting) == len(crops):
        lines = [text or legacy for text, legacy in zip(handwriting,printed)]
    else:
        lines = printed
    if not any(lines):
        raise AddressScanError('Could not reliably read this photo. Try even light or paste the names under Import.')
    return lines


def stage_camera_photo(encoded):
    """Prepare a preview in this session. Requires no app data/network access."""
    raw = _decode(encoded)
    try:
        photo = decode_photo(raw)
        try:
            printed = _recognize_printed(photo)
        except ScannerUnavailable as exc:
            raise AddressScanError(str(exc)) from exc
        layout = [] if any(_STREET.search(row.text) for row in printed) else ink_lines(photo, with_geometry=True)
        folder = Path(os.environ.get('ROUTES_OCR_MODEL_DIR', str(Path.home()/'routes96-ocr'/'model')))
        handwriting = []
        if layout and len(printed) < len(layout):
            handwriting = _read_handwritten_lines(layout, photo)
            if not handwriting:
                try:
                    handwriting = _handwriting(raw, folder)
                except AddressScanError:
                    if not printed:
                        raise
            if len(handwriting) != len(layout):
                # If only the print reader is available, show the missing lines
                # as editable boxes instead of silently dropping them from review.
                handwriting = [''] * len(layout)
        regions, suggested = choose_regions(printed, layout, handwriting)
        if not regions:
            raise AddressScanError('Could not confidently read the photo. Retake it closer, with the address in the middle.')
        thumb = io.BytesIO()
        photo.save(thumb, format='JPEG', quality=82)
    except (OSError, ValueError, Warning) as exc:
        if isinstance(exc, AddressScanError):
            raise
        raise AddressScanError('Could not open this photo. Try a single clear photo.') from exc
    set_review([region.text for region in regions], source='camera')
    st.session_state[_PHOTO_PREVIEW] = {
        'token': st.session_state.pilot_bulk[0],
        'image': base64.b64encode(thumb.getvalue()).decode('ascii'),
        'boxes': [region.display(photo.size) for region in regions],
        'suggested': suggested,
        'unverified': [i for i, region in enumerate(regions) if region.confidence == -1],
        'handwriting': [i for i, region in enumerate(regions) if region.confidence == -2],
    }


def _preview_selected(token, lines):
    preview = st.session_state.get(_PHOTO_PREVIEW)
    if not preview or preview.get('token') != token:
        return set(range(len(lines)))
    if len(preview['boxes']) != len(lines):
        return set(range(len(lines)))
    selected = _photo_overlay(mode='review', image=preview['image'], boxes=preview['boxes'],
                              labels=list(lines), initial=preview['suggested'],
                              key=f'ocr_overlay_{token}', default=None)
    indices = selected.get('selected') if isinstance(selected, dict) else None
    if not isinstance(indices, list):
        indices = preview['suggested']
    checked = {i for i in indices if type(i) is int and 0 <= i < len(lines)}
    preview['suggested'] = sorted(checked)
    return checked



def _key(text):
    return ''.join(ch for ch in unicodedata.normalize('NFKD', text.casefold().replace('\u0127','h')) if ch.isalnum())


_OUTLET_SUFFIX = re.compile(r'\s+(?:pharmacy|stationery|stores?|shops?)$', re.I)


def _outlet_name_key(text):
    return _key(_OUTLET_SUFFIX.sub('', text.strip()))


def _ocr_edit_distance(a, b):
    """Count spelling edits, including swapping two adjacent letters."""
    prior = list(range(len(b) + 1))
    before_prior = None
    for i, x in enumerate(a, 1):
        row = [i]
        for j, y in enumerate(b, 1):
            cost = min(prior[j] + 1, row[j - 1] + 1, prior[j - 1] + (x != y))
            if i > 1 and j > 1 and x == b[j - 2] and a[i - 2] == y:
                cost = min(cost, before_prior[j - 2] + 1)
            row.append(cost)
        before_prior, prior = prior, row
    return prior[-1]


def photo_matches(line, locations):
    matches = match_saved_outlets(line, locations, limit=40)
    search, town = split_location_query(line)
    # A name resemblance cannot override a street, door number, or uncertain town.
    if (_STREET.search(line) or (',' in line and not town)
            or any(c.isdigit() for c in line) or (not town and locality_key(search))):
        return matches
    corrections = suggest_locality_corrections(line)
    if corrections and (town or len(search.split()) != 1):
        return matches
    corrected_towns = {_key(key) for key, _ in corrections}
    query = _outlet_name_key(search)
    if not query.isalpha() or not 4 <= len(query) <= 64:
        return matches

    candidates = []
    for row in locations:
        name = str(row.get('name') or '')
        if row.get('is_home') or name.lower().startswith('dropped pin'):
            continue
        name_part, name_town = split_location_query(name)
        if town and not row_in_locality(row, town) and not (not location_locality(row) and name_town == town):
            continue
        alias = _outlet_name_key(name_part)
        if len(alias) < 4 or abs(len(query) - len(alias)) > 3:
            continue
        score = SequenceMatcher(None, query, alias, autojunk=False).ratio()
        distance = _ocr_edit_distance(query, alias)
        if corrected_towns and (alias not in corrected_towns or distance > 1):
            continue
        if distance <= 2:
            tier = 4 - distance
        elif (len(query) >= 7 and query[:3] == alias[:3] and score >= .66):
            # Preserve the existing longer-name suggestion for heavier misreads.
            tier = 1
        else:
            continue
        candidates.append((-tier, -score, int(row['id']), row))

    if not candidates or any(hit[0] == -4 for hit in candidates):
        if matches:
            return matches
        candidates = [hit for hit in candidates if hit[0] == -4]
    candidates.sort(key=lambda hit: hit[:3])
    return [hit[3] for hit in candidates[:8]]


def _without_unverified_numbers(text):
    text = re.sub(r'^\s*(?:flat|apt|apartment|unit|floor)\b[^,]*,\s*','',text,flags=re.I)
    return re.sub(r'^\s*[0-9][0-9 /-]*[., ]*\s*','',text)


def render_camera_review(locations, by_id, active_ids, append_active_ids, *, only_camera=True, verify=None):
    pack = st.session_state.get('pilot_bulk')
    if not pack or (len(pack) > 2 and pack[2] not in ('camera', 'shortcut')):
        st.session_state.pop(_PHOTO_PREVIEW, None)
        return
    token, rows = pack[:2]
    selected, pending, pending_indices = [], [], []
    shortcut = len(pack) > 2 and pack[2] == 'shortcut'
    shortcut_fields = pack[3] if shortcut and len(pack) > 3 and isinstance(pack[3], dict) else {}
    if shortcut:
        st.session_state.pop(_PHOTO_PREVIEW, None)
    st.subheader('Review TXP Scan' if shortcut else 'Review photo scan')
    st.caption('Check the recognized text against your photo. Choose the correct outlet before adding it.'
               if not shortcut else
               'The photo stays on your iPhone. Check the recipient and address fields, then choose the correct outlet.')
    picked = _preview_selected(token, rows)
    geometry = st.session_state.get(_PHOTO_PREVIEW) or {}
    unverified = set(geometry.get('unverified', ())) if geometry.get('token') == token else set()
    handwriting = set(geometry.get('handwriting', ())) if geometry.get('token') == token else set()
    if handwriting:
        st.caption('Check the handwriting against the photo. Choose the saved outlet, or verify a new address with Google.')
    pending_fields = {}
    for i, original in enumerate(rows):
        if i not in picked:
            continue
        left,right=st.columns(2,vertical_alignment='center')
        review_text = _without_unverified_numbers(original) if i in unverified else original
        if i in unverified:
            left.caption(f'Unverified OCR: {original}')
        fields = shortcut_fields.get(i)
        if isinstance(fields, dict):
            prefix = f'txp_address_{token}_{i}'
            recipient = left.text_input('Recipient / name', value=fields.get('recipient', ''),
                                        max_chars=60, key=f'{prefix}_recipient')
            street = left.text_input('Street address', value=fields.get('street', ''),
                                     max_chars=160, key=f'{prefix}_street')
            locality = left.text_input('Locality', value=fields.get('locality', ''),
                                       max_chars=60, key=f'{prefix}_locality')
            postcode = left.text_input('Postcode', value=fields.get('postcode', ''),
                                       max_chars=12, key=f'{prefix}_postcode')
            fields = {'recipient': recipient.strip(), 'street': street.strip(),
                      'locality': locality.strip(), 'postcode': postcode.strip()}
            line = ', '.join(value for value in (fields['street'], fields['locality'], fields['postcode']) if value)
            left.caption('Outlet matching uses the address fields; the recipient stays separate for you to check.')
        else:
            review_key = f'ocr_line_{token}_{i}'
            st.session_state.setdefault(review_key, review_text)
            line=left.text_input(f'Photo line {i+1}', max_chars=120,
                                  placeholder='Unclear line: type the outlet name', key=review_key)
        suspect = i in unverified
        if suspect and line == review_text:
            street_suggestion = suggest_photo_street(review_text)
            if street_suggestion and street_suggestion.casefold() != review_text.casefold():
                left.button(f'Did you mean {street_suggestion}?', key=f'ocr_street_{token}_{i}',
                            on_click=st.session_state.__setitem__, args=(review_key, street_suggestion))
                left.caption(f'Street reference: [OpenStreetMap contributors]({OSM_SOURCE}).')
        needs_number = suspect and bool(re.search(r'\b[0-9]+\b', original))
        match_disabled = suspect and (line == review_text or (needs_number and not re.search(r'\b[0-9]+\b', line)))
        if match_disabled:
            left.caption('Unverified handwriting. Check the street and town, then enter the correct house or flat number.')
        options=[] if suspect else [int(row['id']) for row in photo_matches(line,locations)]
        exact=None if shortcut or suspect or i in handwriting else preselected_outlet_id(line, locations)
        if options and exact not in options:
            right.caption('Possible matches from your saved outlets. Check the name and locality.')
        key=f'ocr_choice_{token}_{i}'
        linekey=f'ocr_text_{token}_{i}'
        if line != st.session_state.get(linekey):
            st.session_state.pop(key,None)
            st.session_state[linekey]=line
        found=right.selectbox(f'Match for photo line {i+1}', options,
             index=options.index(exact) if exact in options else None,
             format_func=lambda value: outlet_label(by_id[value]),
             placeholder='Choose a match' if options else 'No local match',
             disabled=not options, key=key)
        if found is None:
            pending.append(line)
            pending_indices.append(i)
            if fields is not None:
                pending_fields[len(pending)-1] = fields
            if verify and line.strip() and not match_disabled:
                with right:
                    verify(line, f'photo_{token}_{i}')
            elif not verify and (_STREET.search(line) or i in unverified) and right.button(
                'Use address in search', key=f'ocr_use_{token}_{i}', disabled=match_disabled
            ):
                st.session_state['pending_outlet_query'] = ' '.join(line.split())[:120]
                st.session_state['keep_outlet_search_open'] = True
                st.session_state.pop('places_matches', None)
                st.session_state.pop('clear_outlet_query', None)
                st.rerun()
        else:
            selected.append(found)
    if st.button('Add selected photo stops',key='ocr_add',type='primary',disabled=not selected):
        before=list(active_ids())
        new=list(dict.fromkeys(i for i in selected if i in by_id and i not in before))
        if new:
            new = append_active_ids(new)
        st.session_state.route_notice=f'Added {len(new)} stop(s). {len(pending)} photo line(s) remain to review.'
        preview = st.session_state.pop(_PHOTO_PREVIEW, None)
        if pending:
            set_review(pending, source='shortcut' if shortcut else 'camera',
                       metadata=pending_fields if shortcut and pending_fields else None)
            if preview and preview.get('token') == token:
                st.session_state[_PHOTO_PREVIEW] = {
                    'token': st.session_state.pilot_bulk[0],
                    'image': preview['image'],
                    'boxes': [preview['boxes'][i] for i in pending_indices],
                    'suggested': list(range(len(pending))),
                    'unverified': [j for j,i in enumerate(pending_indices)
                                   if i in unverified and pending[j] == _without_unverified_numbers(rows[i])],
                    'handwriting': [j for j,i in enumerate(pending_indices) if i in handwriting],
                }
        else:
            st.session_state.pop('pilot_bulk', None)
        st.rerun()
    if st.button('Discard photo scan',key='ocr_discard'):
        st.session_state.pop(_PHOTO_PREVIEW, None)
        st.session_state.pop('pilot_bulk',None)
        st.rerun()
