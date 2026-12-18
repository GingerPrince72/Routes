"""Clear temporary address-entry UI state after a successful save."""

_ENTRY_KEYS = {
    'pilot_bulk', 'pilot_photo_preview', 'pilot_file', 'pilot_pasted',
    'pilot_upload_error', 'pilot_assistant_cmd', 'pilot_assistant_last_reply',
    'pilot_proposal', 'pilot_dictation_groups', 'pilot_dialogue_heard',
    'pilot_dialogue_reply', 'pilot_dialogue_offer', 'pilot_chat_preview',
    'pilot_voice_reply', 'pilot_last_voice_turn', 'chauffeur_stops',
    'manual_address_to_verify', 'manager_new_query', 'saved_outlets_search',
    'route_postcode', 'route_house', 'route_postcode_lookup', 'routes_fallback_photo', 'outlet_scan_warning', 'last_outlet_scan',
    'pending_outlet_query', 'pending_shortcut_recipient', 'places_matches',
    'google_address_verified', 'new_place', 'pilot_assistant_panel',
}

_ENTRY_PREFIXES = (
    'google_address_verified_', 'google_choice_', 'home_delivery_name_',
    'home_delivery_phone_', 'home_result_identity_', 'save_as_home_',
    'manager_new_name_', 'new_outlet_', 'ocr_line_', 'ocr_choice_', 'ocr_text_',
    'txp_address_', 'pilot_line_', 'pilot_choice_', 'pilot_matched_text_',
    'residential_', 'pharmacy_lookup_', 'hours_enabled_', 'hours_days_', 'hours_open_',
    'hours_close_', 'hours_split_',
)


def clear_new_address_entry_state(state):
    """Wipe entry and review controls without touching saved or active stops."""
    for key in list(state.keys()):
        if key in _ENTRY_KEYS or key.startswith(_ENTRY_PREFIXES):
            state.pop(key, None)

    state['route_entry_tool'] = None
    state['show_new_outlet'] = False
    state['manager_add_outlet_open'] = False
    state['new_place'] = None
    state['places_matches'] = []
    state['keep_outlet_search_open'] = False
    state['keep_stop_editor_open'] = False
    state['clear_outlet_query'] = True
