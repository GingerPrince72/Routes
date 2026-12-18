"""Driver-facing Routes assistant with local dictation and on-screen matches."""
import base64
import binascii
import sqlite3
from dataclasses import replace
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5

import streamlit as st
from location_search import location_locality, suggest_saved_corrections

from route_assistant import interpret_command
from stop_entry import match_saved_outlets
from pilot_ui import outlet_label
import routes_voice
from route_voice_dialogue import MAX_DICTATION, dictation_chunk, dictation_matches, outlet_locality, screen_choice


def _render_live_voice(data):
    components = getattr(getattr(st, 'components', None), 'v2', None)
    if not callable(getattr(components, 'component', None)):
        return None, None
    base = Path(__file__).with_name('pilot_live_voice')
    voice = components.component(
        'pilot_live_voice',
        html=base.with_suffix('.html').read_text(encoding='utf-8'),
        css=base.with_suffix('.css').read_text(encoding='utf-8'),
        js=base.with_suffix('.js').read_text(encoding='utf-8'),
    )
    result = voice(key='pilot_live_voice', data=data, on_turn_change=lambda: None,
                   on_preview_change=lambda: None)
    return getattr(result, 'turn', None), getattr(result, 'preview', None)


def _turn_text(turn, names):
    """Validate bounded audio before passing it to the local recogniser."""
    audio = turn.get('audio')
    if audio is None:
        text = turn.get('text')
        if isinstance(text, str) and len(text.strip()) <= MAX_DICTATION and (text.strip() or turn.get('edit') is True):
            return text.strip()
        raise routes_voice.VoiceError('No words received.')
    if not isinstance(audio, str) or not 1 <= len(audio) <= (routes_voice.MAX_WAV_BYTES + 2) // 3 * 4:
        raise routes_voice.VoiceError('Invalid microphone recording.')
    try:
        wav = base64.b64decode(audio, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise routes_voice.VoiceError('Invalid microphone recording.') from exc
    # Whisper is preferred even when the outlet list is empty.
    return routes_voice.transcribe(wav, names, prefer_whisper=True)

def _render_voice_reply(token, message):
    if not routes_voice.available():
        return
    play = st.button('Read reply aloud', key=f'pilot_speak_{token}')
    if play:
        try:
            st.session_state.pilot_voice_reply = (token, routes_voice.speak(message))
        except routes_voice.VoiceError as exc:
            st.warning(str(exc))
    spoken = st.session_state.get('pilot_voice_reply')
    if spoken and spoken[0] == token:
        st.audio(spoken[1], format='audio/wav', autoplay=play)


def _resume_chat(state, event_id, locations, by_id, active_ids, *, correction=None):
    # A new microphone session is not a new dictation draft.
    for key in ('pilot_voice_reply', 'pilot_assistant_last_reply', 'pilot_chat_preview'):
        state.pop(key, None)
    if isinstance(correction, str) and len(correction) <= MAX_DICTATION:
        corrected = correction.strip()
        if corrected != state.get('pilot_dialogue_heard', ''):
            _dictation_reply(state, corrected, event_id, locations, by_id, active_ids,
                             dictated=False, replace_text=True)
            return
    state.pilot_dialogue_reply = {'reply_id': event_id, 'displayed': '', 'finished': False}


def _dictation_reply(state, text, event_id, locations, by_id, active_ids, *, dictated, replace_text=False):
    previous = state.get('pilot_dialogue_heard', '')
    words, finish = dictation_chunk(text) if dictated and not replace_text else (text, False)
    transcript = (words if replace_text or not dictated else '\n'.join(filter(None, (previous, words))))
    limited = len(transcript) > MAX_DICTATION
    transcript = previous if limited else transcript
    state.pilot_dialogue_heard = transcript
    message = ''
    if finish or not dictated or replace_text:
        state.pilot_dictation_groups = dictation_matches(transcript, tuple(active_ids()), locations, by_id)
        if not transcript:
            message = 'No outlet names recorded.'
        elif not state.get('pilot_dictation_groups'):
            message = 'No saved outlets matched.'
    elif limited:
        message = 'Transcript is full. Say Stop to search what was recorded.'
    state.pilot_dialogue_reply = {'reply_id': event_id, 'displayed': message, 'finished': finish}


def _render_spoken_dialogue(locations, by_id, active_ids, append_active_ids, names, verify=None):
    state = st.session_state
    groups = state.get('pilot_dictation_groups') or ()
    reply = state.get('pilot_dialogue_reply')
    if not isinstance(reply, dict):
        reply = None
    data = dict(reply or {}, heard=state.get('pilot_dialogue_heard', ''))
    data.update(state.get('pilot_chat_preview') or {})
    turn, preview = _render_live_voice(data)
    if isinstance(turn, dict):
        event_id = turn.get('id')
        if (isinstance(event_id, str) and 1 <= len(event_id) <= 64
                and state.get('pilot_last_voice_turn') != event_id):
            state.pilot_last_voice_turn = event_id
            if turn.get('start') is True:
                _resume_chat(state, event_id, locations, by_id, active_ids, correction=turn.get('draft'))
                from routes_whisper import warm
                warm()
                st.rerun()
            try:
                text = _turn_text(turn, names)
            except routes_voice.VoiceError:
                state.pilot_dialogue_reply = {
                    'reply_id': event_id, 'displayed': 'No clear transcript. Say the outlet name again.',
                    'finished': False,
                }
            else:
                _dictation_reply(state, text, event_id, locations, by_id, active_ids,
                                 dictated='audio' in turn or turn.get('edit') is True,
                                 replace_text=turn.get('edit') is True)
            st.rerun()
    if isinstance(preview, dict):
        preview_id = preview.get('id')
        last_preview = state.get('pilot_chat_preview') or {}
        if (isinstance(preview_id, str) and 1 <= len(preview_id) <= 64
                and preview_id != last_preview.get('preview_id')):
            # This path only returns editable preview text, and never invokes the dialogue.
            partial = ''
            if isinstance(preview.get('audio'), str):
                try:
                    partial = _turn_text(preview, names)
                except routes_voice.VoiceError:
                    pass
            state.pilot_chat_preview = {'preview_id': preview_id, 'preview_text': partial}
            st.rerun()
    if reply and reply['displayed']:
        st.text(reply['displayed'])
    if groups:
        st.markdown('**Likely matches**')
        st.caption('Select an outlet to add it.')
    for group_index, (phrase, offer, message) in enumerate(groups):
        if len(groups) > 1 or not offer:
            st.text(phrase)
        if not offer:
            if message:
                st.caption(message)
            for label, replacement_query in suggest_saved_corrections(phrase, locations):
                choice_key = f'voice_spelling_{uuid5(NAMESPACE_URL, str(group_index) + phrase + replacement_query).hex}'
                if st.button(f'Did you mean {label}?', key=choice_key):
                    state['pending_outlet_query'] = replacement_query
                    st.rerun()
            if verify and phrase.strip():
                verify(phrase, f'voice_{group_index}')
            continue
        if verify and phrase.strip():
            verify(phrase, f'voice_{group_index}')
        labels = []
        for candidate_id, name, address in offer.candidates:
            town = location_locality(by_id.get(candidate_id, {})) or outlet_locality(address)
            labels.append(f'{name} · {town}' if town else name)
        for (outlet_id, name, address), label in zip(offer.candidates, labels):
            if labels.count(label) > 1:
                if not address or sum(1 for _, n, a in offer.candidates if n == name and a == address) > 1:
                    st.caption(f'{label} (duplicate records; use Saved Outlets to check the branch)')
                    continue
                label = f'{label} · {address}'
            if st.button(label, key=f'pilot_match_{offer.token}_{outlet_id}', use_container_width=True):
                draft = tuple(active_ids())
                if screen_choice(offer, offer.token, outlet_id, draft, by_id) is None:
                    message = 'The route or outlet changed. Search again to pick the right stop.'
                    state.pilot_dictation_groups = ()
                else:
                    if not append_active_ids([outlet_id]):
                        st.info("That outlet is already in your route.")
                        return
                    updated = tuple(active_ids())
                    town = location_locality(by_id.get(outlet_id, {})) or outlet_locality(address)
                    message = f'Added {name} in {town}.' if town else f'Added {name}.'
                    remaining = []
                    for query, other, detail in groups:
                        if other is None:
                            remaining.append((query, other, detail))
                        elif other.token != offer.token and other.draft == draft:
                            candidates = tuple(row for row in other.candidates if row[0] != outlet_id)
                            if candidates:
                                remaining.append((query, replace(other, draft=updated, candidates=candidates), detail))
                    state.pilot_dictation_groups = tuple(remaining)
                state.pilot_dialogue_reply = {'reply_id': uuid4().hex, 'displayed': message, 'finished': False}
                st.rerun()


def render_assistant(locations, by_id, active_ids, append_active_ids, *, voice_only=False, mode=None, verify=None):
    from contextlib import nullcontext
    panel = nullcontext() if voice_only or mode else st.expander('Routes assistant', key='pilot_assistant_panel')
    with panel:
        names = tuple(dict.fromkeys(str(loc.get('name') or '').strip() for loc in locations
                                    if loc.get('name') and not str(loc['name']).casefold().startswith('dropped pin')))[:144]
        if mode != 'typing':
            st.caption('Say Stop when you finish. Routes will then show matches for you to choose.')
            _render_spoken_dialogue(locations, by_id, active_ids, append_active_ids, names, verify=verify)
        if voice_only or mode == 'voice':
            return
        if mode == 'typing':
            from pilot_ui import set_review, render_review
            from stop_entry import split_stop_lines
            from address_scan import AddressScanError
            with st.form('chauffeur_batch'):
                query = st.text_area('Stops to find', placeholder='One outlet or address per line', key='chauffeur_stops', max_chars=9600)
                submit = st.form_submit_button('Find stops')
            if submit:
                try:
                    lines = split_stop_lines(query)
                    if lines:
                        set_review(lines, source='chauffeur')
                    else:
                        st.info('Enter at least one stop.')
                except AddressScanError as exc:
                    st.warning(str(exc))
            pack = st.session_state.get('pilot_bulk')
            if pack and len(pack) > 2 and pack[2] == 'chauffeur':
                render_review(locations, by_id, active_ids, append_active_ids, verify=verify)
            return
        with st.form('pilot_assistant_form'):
            command = st.text_input('What should Routes do?', placeholder='Add the pharmacy in Gzira',
                                    key='pilot_assistant_cmd', max_chars=300)
            review = st.form_submit_button('Review request', key='pilot_interpret')
        if review and command.strip():
            st.session_state.pop('pilot_voice_reply', None)
            st.session_state.pop('pilot_assistant_last_reply', None)
            from database import active_route_snapshot
            snapshot = active_route_snapshot()
            current = snapshot[1]
            st.session_state.pilot_proposal_snapshot = snapshot
            draft = [by_id[i] for i in current if i in by_id]
            matcher = lambda query: match_saved_outlets(query, locations, limit=8)
            result = interpret_command(command, draft_stops=draft, match_stops=matcher)
            st.session_state.pilot_proposal = (uuid4().hex, current, result)
        pending = st.session_state.get('pilot_proposal')
        if not pending:
            last = st.session_state.get('pilot_assistant_last_reply')
            if last:
                st.write(last[1])
                if mode != 'typing':
                    _render_voice_reply(*last)
            return
        token, initial, reply = pending
        st.write(reply.message)
        if reply.kind not in ('add', 'remove') or not reply.candidates:
            return
        if tuple(active_ids()) != initial:
            st.warning('The draft changed. Review your request again.')
            return
        candidates = [candidate.id for candidate in reply.candidates if candidate.id in by_id]
        if not candidates:
            return
        choice = st.selectbox('Stop to confirm', [None] + candidates,
                              format_func=lambda i: outlet_label(by_id[i]) if i is not None else 'Choose a stop',
                              key=f'pilot_pick_{token}')
        if st.button('Confirm draft change', disabled=choice is None, key=f'pilot_confirm_{token}'):
            now = list(active_ids())
            if now != list(initial) or choice not in by_id or choice not in candidates:
                st.warning('The draft changed. Review your request again.')
                return
            if reply.kind == 'add':
                updated = now if choice in now else now + [choice]
                description = 'Already in the draft.' if choice in now else 'Added to the draft.'
            else:
                updated = [i for i in now if i != choice]
                description = 'Removed from the draft. Saved outlet kept.'
            if updated != now:
                if reply.kind == 'add':
                    if not append_active_ids([choice]):
                        description = 'Already in the draft.'
                else:
                    from database import replace_active_route
                    try:
                        replace_active_route(updated, expected=st.session_state['pilot_proposal_snapshot'])
                    except (ValueError, KeyError, sqlite3.Error) as exc:
                        st.warning(f'The route was not changed. Review your request again. {exc}')
                        return
                    st.session_state.pop('last_route', None)
            st.session_state.pop('pilot_proposal', None)
            st.session_state.pop('pilot_voice_reply', None)
            st.session_state.pilot_assistant_last_reply = (uuid4().hex, description)
            st.session_state.route_notice = description
            st.rerun()
        if st.button('Cancel request', key=f'pilot_cancel_{token}'):
            st.session_state.pop('pilot_proposal', None)
            st.session_state.pop('pilot_voice_reply', None)
            st.rerun()
