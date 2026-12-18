"""Streamlit stop-entry controls. All proposals use local outlet IDs."""
import csv
import io
import re
from pathlib import Path
from uuid import uuid4

import streamlit as st
from stop_entry import match_saved_outlets, preselected_outlet_id, split_stop_lines

IMPORT_REVIEW_LAYOUT = 5


def outlet_label(row):
    return f"{row['name']} | {row.get('address') or 'Address not saved'}"


def set_review(lines, source='camera', metadata=None):
    pack = (uuid4().hex, tuple(lines), source)
    st.session_state.pilot_bulk = pack if metadata is None else (*pack, metadata)


def current_import_row(source):
    match = re.fullmatch(r'bulk_([a-f0-9]+|[A-Za-z0-9]+)_(\d+)(?:_v(\d+))?', source)
    pack = st.session_state.get('pilot_bulk')
    if not match or not pack or match[1] != pack[0] or int(match[2]) >= len(pack[1]):
        return
    token, row, version = match.groups()
    if int(version or 0) != st.session_state.get(f'pilot_matched_text_{token}_{row}_version', 0):
        return
    return token, row


def confirm_import_address(source, candidate, outlet_id=None):
    target = current_import_row(source)
    if not target:
        return
    token, row = target
    address = ' '.join(str(candidate.get('address') or '').split())
    place_id = str(candidate.get('place_id') or '').strip()
    if not address or len(address) > 240 or not place_id:
        return
    st.session_state[f'pilot_confirmed_{token}_{row}'] = (address, place_id, outlet_id)
    st.session_state[f'pilot_line_{token}_{row}'] = address


def _review_source(pack):
    return pack[2] if pack and len(pack) > 2 else 'camera'


def load_text_file(file):
    if file.size > 256_000:
        raise ValueError('Choose a CSV or TXT file under 256 KB.')
    try:
        raw = file.getvalue().decode('utf-8-sig')
    except UnicodeDecodeError as exc:
        raise ValueError('Save the file as UTF-8 and try again.') from exc
    if Path(file.name).suffix.casefold() == '.csv':
        parsed = list(csv.reader(io.StringIO(raw, newline=''), strict=True))
        header = [s.casefold().strip().replace('_', ' ') for s in parsed[0]] if parsed else []
        relevant = {'outlet', 'outlet name', 'name', 'address', 'locality', 'town', 'postcode', 'street'}
        if set(header) & relevant:
            columns = [i for i, v in enumerate(header) if v in relevant]
            parsed = [[row[i] for i in columns if i < len(row)] for row in parsed[1:]]
        raw = '\n'.join(' '.join(' '.join(s.split()) for s in row if s.strip()) for row in parsed)
    return split_stop_lines(raw)


def _review_uploaded_file():
    state = st.session_state
    state.pop('pilot_upload_error', None)
    if _review_source(state.get('pilot_bulk')) == 'upload':
        state.pop('pilot_bulk', None)
    file = state.get('pilot_file')
    if file is None:
        return
    try:
        lines = load_text_file(file)
        if not lines:
            raise ValueError('No readable stop lines were found.')
    except (ValueError, csv.Error) as exc:
        state.pilot_upload_error = str(exc)
    else:
        set_review(lines, source='upload')


def render_inputs(locations, by_id, active_ids, append_active_ids, *, in_toolbar=False, inline=False, verify=None):
    import_control = None if inline else (st.popover('Import', icon=':material/upload_file:', help='Import CSV or text stops')
                      if in_toolbar else st.expander('Import a CSV or TXT stop list'))
    from contextlib import nullcontext
    with (nullcontext() if inline else import_control):
        st.caption('Choose or drag in a CSV or TXT file. If your browser cannot open the picker, paste the stops below.')
        file = st.file_uploader('Stop list file', type=['csv', 'txt'], key='pilot_file',
                                on_change=_review_uploaded_file)
        error = st.session_state.get('pilot_upload_error')
        if error:
            st.warning(error)
        if file is None:
            with st.form('pilot_paste_form'):
                pasted = st.text_area('Or paste one stop per line', max_chars=10_000, key='pilot_pasted')
                submit_pasted = st.form_submit_button('Review pasted stops', key='pilot_review_pasted')
            if submit_pasted:
                try:
                    lines = split_stop_lines(pasted)
                    if lines:
                        set_review(lines, source='paste')
                    else:
                        st.warning('Paste at least one stop.')
                except ValueError as exc:
                    st.warning(str(exc))
        if _review_source(st.session_state.get('pilot_bulk')) in ('upload', 'paste'):
            render_review(locations, by_id, active_ids, append_active_ids, verify=verify)

def render_review(locations, by_id, active_ids, append_active_ids, *, only_camera=False, verify=None):
    pack = st.session_state.get('pilot_bulk')
    if not pack or (only_camera and _review_source(pack) != 'camera'):
        return
    token, rows = pack[:2]
    source = _review_source(pack)
    st.subheader('Review stop list')
    st.caption('Edit the imported text to update its match. Clear a line to skip it. Nothing is added until you confirm.'
               if source == 'upload' else 'Clear matches are preselected. Nothing is added until you confirm.')
    if source == 'upload':
        before, after = st.columns(2)
        before.markdown('**From the file**')
        after.markdown('**Matching saved outlet**')
    selected, pending, pending_confirmed = [], [], {}
    for i, original in enumerate(rows):
        text_key = f'pilot_line_{token}_{i}'
        initial_text = original if text_key not in st.session_state else None
        if source == 'upload':
            left, right = st.columns(2, vertical_alignment='top')
            line = left.text_input(f'Uploaded entry {i + 1}', value=initial_text, max_chars=240,
                                   label_visibility='collapsed', key=text_key, placeholder='Clear this line to skip it', autocomplete='off')
        else:
            right = st
            line = st.text_input(f'Line {i + 1}', value=initial_text, max_chars=240, key=text_key, autocomplete='off')
        line = line.strip()
        key = f'pilot_choice_{token}_{i}'
        linekey = f'pilot_matched_text_{token}_{i}'
        version_key = f'{linekey}_version'
        previous = st.session_state.get(linekey)
        if line != previous:
            st.session_state.pop(key, None)
            st.session_state[linekey] = line
            if previous is not None:
                st.session_state[version_key] = st.session_state.get(version_key, 0) + 1
        revision = st.session_state.get(version_key, 0)
        verify_source = f'bulk_{token}_{i}' + (f'_v{revision}' if revision else '')
        confirmed_key = f'pilot_confirmed_{token}_{i}'
        confirmed = st.session_state.get(confirmed_key)
        if confirmed and confirmed[0] != line:
            st.session_state.pop(confirmed_key, None)
            confirmed = None
        if confirmed:
            saved = [row for row in locations if (len(confirmed) > 2 and confirmed[2] is not None
                     and row['id'] == confirmed[2] or (len(confirmed) == 2 or confirmed[2] is None)
                     and row.get('place_id') == confirmed[1])
                     and ' '.join((row.get('address') or '').casefold().split()) == line.casefold()]
            right.caption('Google confirmed · saved' if len(saved) == 1 else 'Google confirmed · not in saved outlets')
            if len(saved) == 1:
                selected.append(int(saved[0]['id']))
            else:
                pending_confirmed[len(pending)] = confirmed
                pending.append(line)
            continue
        if not line:
            right.caption('Skipped')
            continue
        matches = match_saved_outlets(line, locations, limit=40)
        options = [int(row['id']) for row in matches]
        if source == 'upload' and not options:
            pending.append(line)
            if verify:
                with right.container(horizontal=True, horizontal_alignment='right', wrap=False):
                    verify(line, verify_source)
            else:
                right.caption('No local match')
            continue
        preselected = preselected_outlet_id(line, locations)
        match_panel, verify_panel = right, right
        if source == 'upload' and verify and st.session_state.get(key, preselected) is None:
            match_panel, verify_panel = right.columns([1.2, 1.1], vertical_alignment='center', wrap=False)
        match_id = match_panel.selectbox(f'Match for line {i + 1}', options,
                                   index=options.index(preselected) if preselected in options else None,
                                   format_func=lambda value: outlet_label(by_id[value]),
                                   placeholder='Choose a match' if options else 'No local match',
                                   disabled=not options,
                                   label_visibility='collapsed' if source == 'upload' else 'visible',
                                   key=key)
        if match_id is None:
            pending.append(line)
            if verify and line.strip():
                if source == 'upload':
                    with verify_panel.container(horizontal=True, horizontal_alignment='right', wrap=False):
                        verify(line, verify_source)
                else:
                    verify(line, verify_source)
        else:
            selected.append(match_id)
    if st.button('Add selected stops', key='pilot_add_selected', type='primary', disabled=not selected):
        before = active_ids()
        unique = list(dict.fromkeys(i for i in selected if i in by_id and i not in before))
        if unique:
            unique = append_active_ids(unique)
        st.session_state.route_notice = (
            f'Added {len(unique)} stop(s). Skipped {len(selected) - len(unique)} duplicate(s). '
            f'{len(pending)} line(s) remain to review.'
        )
        if pending:
            set_review(pending, source=source)
            new_token = st.session_state.pilot_bulk[0]
            for index, confirmation in pending_confirmed.items():
                st.session_state[f'pilot_confirmed_{new_token}_{index}'] = confirmation
        else:
            st.session_state.pop('pilot_bulk', None)
        st.rerun()
    if st.button('Discard this list', key='pilot_discard_list'):
        st.session_state.pop('pilot_bulk', None)
        st.rerun()
