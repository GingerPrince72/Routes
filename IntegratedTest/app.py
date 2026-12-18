import base64, csv, io, json, os, re, sqlite3, math, time, unicodedata, logging
from contextlib import closing
from collections import Counter
from html import escape
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from datetime import date, datetime, timedelta
import hashlib
from pathlib import Path
import requests
from zoneinfo import ZoneInfo
import streamlit as st
from address_scan import AddressScanError
from photo_list_reader import stage_camera_photo, render_camera_review as render_96_review
# The Integrated Test scanner uses the same server-side reader for every phone.
# Development instances can retain imported modules after an app rerun.
# Load the matching review version without dropping any in-progress import.
import pilot_ui as _pilot_ui
if getattr(_pilot_ui, 'IMPORT_REVIEW_LAYOUT', 0) != 5:
    from importlib import reload as _reload_review
    _pilot_ui = _reload_review(_pilot_ui)
from pilot_ui import render_inputs as render_96_import, set_review, confirm_import_address, current_import_row
from pilot_assistant_ui import render_assistant as render_96_assistant
from route_departure import malta_now, resolve_departure
from malta_postcode import canonical_postcode, format_address_postcodes, postcode_codes

from route_camera_capture import capture_route_photo
from shortcut_address import parse_shortcut_text
from entry_state import clear_new_address_entry_state
from txp_scan import consume_scan
import driver_review_budget
from database import (DB_PATH, all_locations, get_setting, init_db, save_setting, upsert_location,
                      active_route_snapshot, append_active_route, replace_active_route, write_active_route,
                      use_route_draft, draft_exists, create_second_draft)
from google_maps import (MapsError, embedded_directions_url, navigation_segments, navigate_to_stop_url,
                         route_matrix, search_place, traffic_leg_minutes)
import route_analysis as _route_analysis
import route_optimizer as _route_optimizer
import request_guard as _request_guard
if not getattr(_route_optimizer, 'CHALLENGE_ORDERED_RULES', False):
    from importlib import reload as _reload_rules
    _reload_rules(_route_analysis)
    _reload_rules(_route_optimizer)
    _reload_rules(_request_guard)
    import traffic_candidates as _traffic_candidates
    _reload_rules(_traffic_candidates)
from route_optimizer import OptimisationError, optimise, minutes, windows_for_date, validate_traffic_route
from traffic_candidates import compare_traffic_candidates
from route_analysis import snapshot_report
from pharmacy_hours import lookup as lookup_pharmacy_hours
from pharmacy_review import DAYS as REVIEW_DAYS, apply_candidate, load_results, saved_maps_links
from temporary_finish import make_stops, constrain_finish
from saved_routes import (list_routes, save_route, activate_route, route_order,
                          active_optimised_order, apply_calculated_order, apply_manual_order)
from location_search import (location_locality, matches_location, normalise_location_text,
                             routing_fingerprint_location, suggest_saved_corrections)
from request_guard import (estimate_requests, estimate_matrix_elements,
                           MAX_MATRIX_ELEMENTS, calculation_signature)
from calculation_journal import (CalculationJournal, GuardBlocked,
                                 RequestBudgetExceeded, RECOVERY_MINUTES)

ROUTES96_TRIAL = os.getenv('ROUTES96_TRIAL_MODE') == '1'
APP_TITLE = 'TXP Routes | 9.6 Integrated Test' if ROUTES96_TRIAL else 'TXP Routes | 9.6'
st.set_page_config(page_title=APP_TITLE, page_icon='🚚', layout='wide', initial_sidebar_state='collapsed')
init_db()

_DRAFT_OPTIONS = ('start_from_txp', 'return_to_txp', 'temporary_start_id', 'temporary_end_id',
                  'route_alternative_start', 'optimizer_first_stop_id', 'optimizer_required_prefix', 'r96_schedule_departure',
                  'r96_departure_date_text', 'r96_departure_time_text', 'txp_driving_mode')
draft_two_exists = ROUTES96_TRIAL and draft_exists(2)
route_draft_slot = 2 if draft_two_exists and st.query_params.get('draft') == '2' else 1
use_route_draft(route_draft_slot)
if st.session_state.get('_loaded_route_draft') != route_draft_slot:
    if '_loaded_route_draft' in st.session_state:
        clear_new_address_entry_state(st.session_state)
        for key in list(st.session_state):
            if key in _DRAFT_OPTIONS or key.startswith(('r96_', 'pilot_', 'allow_route_repeat_',
                                                        'snapshot_report_', 'ack_abandoned_')) or key in {
                'route_gps_start', 'outlet_query', 'route_notice', 'save_notice', 'route_menu_expected',
                'pending_route_load', 'pending_saved_route_delete', 'route_load_expected',
                'saved_route_maps_id', 'trial_route_replace', 'saved_route_name_input', 'last_route',
                'compact_rendered_route', 'compact_selected_stop', 'compact_stop_action',
                'show_route_stop_details', 'optimised_order_saved', 'stop_action_notice',
                'route_entry_mode', 'new_place_version',
            }:
                st.session_state.pop(key, None)
    if ROUTES96_TRIAL:
        try:
            draft_options = json.loads(get_setting('route_draft_options') or '{}')
            if isinstance(draft_options, dict):
                for key in _DRAFT_OPTIONS:
                    if key in draft_options:
                        st.session_state[key] = draft_options[key]
        except (ValueError, sqlite3.Error):
            pass
    st.session_state['_loaded_route_draft'] = route_draft_slot

def _route_options():
    # Coordinates are deliberately not included; Maps can ask for current GPS again.
    return {key: st.session_state[key] for key in _DRAFT_OPTIONS if key in st.session_state}

def _persist_draft_options(options):
    raw = json.dumps(options)
    if get_setting('route_draft_options') != raw:
        save_setting('route_draft_options', raw)

def _open_draft(slot):
    if slot == 2:
        st.query_params['draft'] = '2'
    else:
        st.query_params.pop('draft', None)
    st.rerun()

if st.session_state.pop('_clear_address_entry_after_save', False):
    clear_new_address_entry_state(st.session_state)
verified_editor_values = st.session_state.pop('_verified_editor_values', None)
if isinstance(verified_editor_values, dict):
    for key, value in verified_editor_values.items():
        st.session_state[key] = value
with st.container(key='app_main_header', gap='small'):
    st.title(APP_TITLE)


def has_routing_location(stop):
    lat, lng = stop.get('latitude'), stop.get('longitude')
    if lat is None and lng is None:
        return bool((stop.get('place_id') or '').strip())
    try:
        lat, lng = float(lat), float(lng)
    except (TypeError, ValueError, OverflowError):
        return False
    return (math.isfinite(lat) and math.isfinite(lng)
            and -90 <= lat <= 90 and -180 <= lng <= 180)

# Retain planner preferences while the Outlets tab is open and those widgets
# are not mounted; the active stop lists are persisted separately in SQLite.
for widget_key in (*_DRAFT_OPTIONS, 'outlet_query'):
    if widget_key in st.session_state:
        st.session_state[widget_key] = st.session_state[widget_key]

# Mobile-only density changes; all controls remain accessible, no unsafe JS.
st.markdown("""
<style>
/* Two blue shades replace the original dark grey backgrounds. */
.stApp {
  --background-color: #0d2339;
  --secondary-background-color: #204660;
}
.stApp, .stApp [data-testid="stAppViewContainer"],
.stApp [data-testid="stHeader"], .stApp [data-testid="stSidebar"] {
  background-color: #0d2339 !important;
}
.stApp [data-testid="stExpander"],
.stApp [data-testid="stExpander"] > details > summary,
.stApp [data-testid="stBaseButton-secondary"],
.stApp [data-testid="stTextInputRootElement"],
.stApp [data-testid="stTextAreaRootElement"],
.stApp [data-testid="stDateInputField"],
.stApp [data-testid="stNumberInputContainer"],
.stApp [data-testid="stSelectbox"] [role="group"],
.stApp [data-baseweb="input"],
.stApp [data-baseweb="textarea"],
.stApp [data-baseweb="select"] > div {
  background-color: #204660 !important;
  border-color: #416d87 !important;
}
.stApp [data-testid="stExpander"] > details > summary,
.stApp [data-testid="stExpander"] > details > summary * {
  color: #f1f7fa !important;
}
.stApp [data-testid="stDateInputField"] input,
.stApp [data-baseweb="input"] input,
.stApp [data-baseweb="textarea"] textarea {
  color: #f1f7fa !important;
}
/* Streamlit defaults to top alignment on phones. Centre only Route options. */
[data-testid="stDialog"]:has(.st-key-r96_open, .st-key-r96_back_from_load, .st-key-r96_save_clear, .st-key-r96_clear_only, .st-key-r96_replace_and_new) {
  align-items: safe center !important;
  padding-block: 16px !important;
}

/* Routes supplies its own page menu, not the framework's print/record toolbar. */
.stApp [data-testid="stHeader"],
.stApp [data-testid="stSidebar"],
.stApp [data-testid="stSidebarCollapsedControl"] { display: none !important; }
/* Two readable half-width controls instead of stacked full-width rows. */
.stApp :is(.st-key-planner_endpoint_pair, .st-key-route_draft_strip, .st-key-planner_action_pair) [data-testid="stHorizontalBlock"] {
  flex-wrap: nowrap !important; gap: .5rem !important;
}
.stApp :is(.st-key-planner_endpoint_pair, .st-key-route_draft_strip, .st-key-planner_action_pair) [data-testid="stColumn"] {
  flex: 1 1 0 !important; width: auto !important; min-width: 0 !important;
}
/* Keep the two persistent app tabs visually separate from the route drafts. */
.stApp .st-key-app_main_header h1 { margin-block: 0 !important; padding-block: 0 !important; }
.stApp .st-key-main_app_tabs [role="tablist"] > button[role="tab"] {
  flex: 1 1 0; min-height: 46px; justify-content: center;
}
.stApp .st-key-main_app_tabs [role="tab"][aria-selected="true"] { font-weight: 700; }
.stApp .st-key-route_draft_strip [data-testid="stColumn"]:first-child {
  flex: 1 1 0 !important;
}
.stApp .st-key-route_draft_strip [data-testid="stColumn"]:not(:first-child) {
  flex: 0 0 auto !important;
}
.stApp .st-key-new_route_top button {
  min-height: 44px; background: #b4232a !important;
  border-color: #e36a71 !important; color: #fff !important;
}
.stApp .st-key-new_route_top button:hover { background: #991b23 !important; }
.stApp .st-key-new_route_top button:focus-visible { outline: 2px solid #fff; outline-offset: 3px; }
@media (max-width: 700px) {
  /* iPhones can zoom the page when a text field is smaller than 16px. */
  .stApp input:not([type="checkbox"]):not([type="radio"]),
  .stApp textarea,
  .stApp select {
    font-size: 16px !important;
  }
  .block-container {
    padding-top: 3.2rem !important;
    padding-left: max(1rem, calc(env(safe-area-inset-left, 0px) + .75rem)) !important;
    padding-right: max(1rem, calc(env(safe-area-inset-right, 0px) + .75rem)) !important;
    padding-bottom: 1.8rem !important;
    box-sizing: border-box;
    max-width: 100%;
    min-width: 0;
  }
  .stApp h1 {font-size: 1.45rem !important; margin-bottom: .10rem !important;}
  .stApp h2 {font-size: 1.18rem !important; margin-top: .45rem;}
  .stApp h3 {font-size: 1.02rem !important; margin-top: .45rem;}
  div[data-testid="stVerticalBlock"] {gap: .75rem;}
  div[data-testid="stElementContainer"] {margin-bottom: 0 !important;}
  .stApp div[data-testid="stAlert"] {padding: .45rem .55rem;}
  .stApp .stButton button, .stApp .stLinkButton a {min-height: 43px;}
}
.txp-quick-route {display: flex;flex-direction: column;gap: 3px;margin: .3rem 0 .5rem;}
.txp-quick-stop {display:flex;align-items:center;gap:.65rem;padding:.43rem .6rem;
    background:var(--secondary-background-color,#f2f3f5);
    border-radius: .45rem;line-height:1.28;}
.txp-quick-time {width: 4.8rem;flex-shrink:0;font-variant-numeric:tabular-nums;font-weight:700;}
.txp-quick-name {min-width:0;overflow-wrap:anywhere;}
/* Only home entries in Outlet Manager get the blue tint. */
.stApp [class*="st-key-personal_outlet_row_"] .stButton button,
.stApp [class*="st-key-personal_outlet_editor_"],
.stApp .st-key-personal_outlet_picker .react-aria-ComboBox > div:has([role="combobox"]),
[data-routes-personal-option] {
  background-color: rgba(22, 104, 188, 0.48) !important;
  box-shadow: inset 5px 0 #53a9ff !important;
}
.stApp [class*="st-key-personal_outlet_row_"] .stButton button:hover,
[data-routes-personal-option]:hover,
[data-routes-personal-option][aria-selected="true"] {
  background-color: rgba(22, 104, 188, 0.60) !important;
}
.st-key-outlet_query, .st-key-saved_outlets_search {
  scroll-margin-top: 4rem;
}
/* Do not anchor the page to changing result rows while entering a search. */
.stApp [data-testid="stMain"]:has(.st-key-outlet_picker:focus-within, .st-key-saved_outlets_search:focus-within) {
  overflow-anchor: none;
}

/* Position the compact outlet menu against its own input, not the toolbar. */
.stApp .st-key-outlet_picker {
  position: relative; z-index: 4; overflow: visible;
}
.stApp .st-key-outlet_picker [data-testid="stLayoutWrapper"]:has(> .st-key-outlet_suggestions) {
  position: static;
}
.stApp .st-key-outlet_suggestions {
  position: absolute; top: calc(100% - 1px); inset-inline: 0;
  z-index: 5; box-sizing: border-box;
  background: #204660; border: 1px solid #416d87; border-radius: 0 0 .45rem .45rem;
  box-shadow: 0 .4rem .8rem #04111b70;
  max-height: min(250px, 42vh); overflow-y: auto; overscroll-behavior: contain;
  gap: 0 !important;
}
.stApp .st-key-outlet_picker[data-menu-dismissed] .st-key-outlet_suggestions { display: none; }
.stApp .st-key-outlet_suggestions .stButton button {
  justify-content: flex-start; text-align: left; min-height: 44px;
  color: #f1f7fa !important; border: 0 !important; border-radius: 0;
  padding: .38rem .65rem; background: transparent !important;
  border-bottom: 1px solid #416d87 !important;
}
.stApp .st-key-outlet_suggestions .stButton button > div { justify-content: flex-start; }
.stApp .st-key-outlet_suggestions .stButton button:hover,
.stApp .st-key-outlet_suggestions .stButton button:focus-visible {
  background: #315b77 !important; outline-offset: -2px;
}
.stApp .st-key-route_entry_toolbar [data-testid="stHorizontalBlock"] {
  flex-wrap: nowrap !important; align-items: flex-end; gap: .45rem !important;
}
.stApp .st-key-route_entry_toolbar [data-testid="stHorizontalBlock"] > [data-testid="stColumn"] {
  flex: 0 0 44px !important; width: 44px !important; min-width: 44px !important;
}
.stApp .st-key-route_entry_toolbar [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:last-child {
  flex-basis: 80px !important; width: 80px !important; min-width: 80px !important;
}
.stApp .st-key-route_tool_import button, .stApp .st-key-route_tool_chauffeur button,
.stApp .st-key-route_tool_mic button {
  width: 44px !important; height: 44px !important; min-height: 44px !important;
  display: flex !important; position: relative; box-sizing: border-box;
  border-radius: 50% !important; padding: 0 !important; margin: 0 !important;
}
.stApp .st-key-route_entry_toolbar .st-key-outlet_address_camera iframe {
  display: block; width: 44px !important; height: 44px !important;
  border: 0; margin: 0;
}
.stApp .st-key-route_tool_postcode button { border-radius: 22px !important; min-height: 44px; padding: 0 .45rem; }
/* Retain each native button's accessible label without taking up icon space. */
.stApp .st-key-route_tool_import button > div, .stApp .st-key-route_tool_mic button > div,
.stApp .st-key-route_tool_chauffeur button > div {
  position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px;
  overflow: hidden; clip-path: inset(50%); white-space: nowrap;
}
.stApp .st-key-route_tool_import button::after, .stApp .st-key-route_tool_mic button::after,
.stApp .st-key-route_tool_chauffeur button::after {
  content: ''; position: absolute; inset: 0; margin: auto;
  width: 22px; height: 22px; background: #f1f7fa; pointer-events: none;
  mask-repeat: no-repeat; mask-position: center; mask-size: contain;
  -webkit-mask-repeat: no-repeat; -webkit-mask-position: center; -webkit-mask-size: contain;
}
.stApp .st-key-route_tool_import button::after { mask-image: url("data:image/svg+xml,%3Csvg%20xmlns%3D%22http%3A%2F%2Fwww.w3.org%2F2000%2Fsvg%22%20viewBox%3D%220%200%2024%2024%22%3E%3Cpath%20d%3D%22M8%2016.5l8.4-8.4a2%202%200%20012.8%202.8l-9.9%209.9a4%204%200%2001-5.7-5.7L14%204.7a5%205%200%20017.1%207.1l-9.9%209.9%22%20fill%3D%22none%22%20stroke%3D%22black%22%20stroke-width%3D%221.8%22%20stroke-linecap%3D%22round%22%2F%3E%3C%2Fsvg%3E"); -webkit-mask-image: url("data:image/svg+xml,%3Csvg%20xmlns%3D%22http%3A%2F%2Fwww.w3.org%2F2000%2Fsvg%22%20viewBox%3D%220%200%2024%2024%22%3E%3Cpath%20d%3D%22M8%2016.5l8.4-8.4a2%202%200%20012.8%202.8l-9.9%209.9a4%204%200%2001-5.7-5.7L14%204.7a5%205%200%20017.1%207.1l-9.9%209.9%22%20fill%3D%22none%22%20stroke%3D%22black%22%20stroke-width%3D%221.8%22%20stroke-linecap%3D%22round%22%2F%3E%3C%2Fsvg%3E"); }
.stApp .st-key-route_tool_chauffeur button::after { mask-image: url("data:image/svg+xml,%3Csvg%20xmlns%3D%22http%3A%2F%2Fwww.w3.org%2F2000%2Fsvg%22%20viewBox%3D%220%200%2024%2024%22%3E%3Cpath%20d%3D%22M4%2020v-1c0-3%203.9-4.5%208-4.5s8%201.5%208%204.5v1H4Zm4-10h8a4%204%200%2011-8%200ZM6%207l1.5-3h9L18%207v1.5H6Zm5%2010%201%202%201-2-1-1z%22%20fill%3D%22black%22%2F%3E%3C%2Fsvg%3E"); -webkit-mask-image: url("data:image/svg+xml,%3Csvg%20xmlns%3D%22http%3A%2F%2Fwww.w3.org%2F2000%2Fsvg%22%20viewBox%3D%220%200%2024%2024%22%3E%3Cpath%20d%3D%22M4%2020v-1c0-3%203.9-4.5%208-4.5s8%201.5%208%204.5v1H4Zm4-10h8a4%204%200%2011-8%200ZM6%207l1.5-3h9L18%207v1.5H6Zm5%2010%201%202%201-2-1-1z%22%20fill%3D%22black%22%2F%3E%3C%2Fsvg%3E"); }
.stApp .st-key-route_tool_mic button::after { mask-image: url("data:image/svg+xml,%3Csvg%20xmlns%3D%22http%3A%2F%2Fwww.w3.org%2F2000%2Fsvg%22%20viewBox%3D%220%200%2024%2024%22%3E%3Crect%20x%3D%229%22%20y%3D%223%22%20width%3D%226%22%20height%3D%2211%22%20rx%3D%223%22%2F%3E%3Cpath%20d%3D%22M5%2010v1a7%207%200%200014%200v-1M12%2018v4m-3%200h6%22%20fill%3D%22none%22%20stroke%3D%22black%22%20stroke-width%3D%222%22%20stroke-linecap%3D%22round%22%2F%3E%3C%2Fsvg%3E"); -webkit-mask-image: url("data:image/svg+xml,%3Csvg%20xmlns%3D%22http%3A%2F%2Fwww.w3.org%2F2000%2Fsvg%22%20viewBox%3D%220%200%2024%2024%22%3E%3Crect%20x%3D%229%22%20y%3D%223%22%20width%3D%226%22%20height%3D%2211%22%20rx%3D%223%22%2F%3E%3Cpath%20d%3D%22M5%2010v1a7%207%200%200014%200v-1M12%2018v4m-3%200h6%22%20fill%3D%22none%22%20stroke%3D%22black%22%20stroke-width%3D%222%22%20stroke-linecap%3D%22round%22%2F%3E%3C%2Fsvg%3E"); }

</style>
""", unsafe_allow_html=True)

# Static, local-only behaviour for outlet dropdowns.
# No outlet data is interpolated into this script.
st.html("""
<script>
(() => {
  if (!window.__routesDeliveryNameWordCaps) {
    window.__routesDeliveryNameWordCaps = true;
    const enableDeliveryNameWordCaps = () => {
      document.querySelectorAll('[data-testid="stTextInput"]').forEach((field) => {
        const label = (field.querySelector('label')?.textContent || '').trim();
        if (label !== 'Delivery name (optional)') return;
        const input = field.querySelector('input');
        if (input && input.getAttribute('autocapitalize') !== 'words') {
          input.setAttribute('autocapitalize', 'words');
        }
      });
    };
    enableDeliveryNameWordCaps();
    new MutationObserver(enableDeliveryNameWordCaps).observe(document.body, {
      subtree: true, childList: true,
    });
  }
  if (!window.__routesPersonalOutletShading) {
  window.__routesPersonalOutletShading = true;
  const shadeSavedOutletOptions = () => {
    const input = document.querySelector('.st-key-saved_outlet_selected [role="combobox"][aria-expanded="true"]');
    const listId = input?.getAttribute('aria-controls') || input?.getAttribute('aria-owns');
    const list = listId ? document.getElementById(listId) : null;
    const options = input ? (list || document.querySelector('[data-testid="stSelectboxVirtualDropdown"]')) : null;
    document.querySelectorAll('[data-routes-personal-option]').forEach(option => {
      if (!options?.contains(option)) option.removeAttribute('data-routes-personal-option');
    });
    options?.querySelectorAll('[role="option"], li').forEach(option => {
      option.toggleAttribute('data-routes-personal-option', (option.textContent || '').trim().endsWith(' · Personal'));
    });
  };
  shadeSavedOutletOptions();
  new MutationObserver(shadeSavedOutletOptions).observe(document.body, {
    subtree: true, childList: true, characterData: true, attributes: true,
    attributeFilter: ['aria-expanded', 'aria-controls', 'aria-owns'],
  });
  }
  if (window.__routesSearchFocusTapV2) return;
  window.__routesSearchFocusTapV2 = true;
  const picker = () => document.querySelector('.st-key-outlet_picker');
  // Keep the search input focused through a result click. A blur can commit
  // its live value and replace the old result node before the click arrives.
  document.addEventListener('mousedown', (event) => {
    const current = picker();
    const button = event.target.closest('.st-key-outlet_suggestions button:not(:disabled)');
    if (event.button === 0 && current?.contains(button)) event.preventDefault();
  }, true);
  document.addEventListener('pointerdown', (event) => {
    const current = picker();
    if (current && !current.contains(event.target)) current.dataset.menuDismissed = '';
  }, true);
  document.addEventListener('focusin', (event) => {
    const current = picker();
    if (!current) return;
    if (event.target.closest('.st-key-outlet_query')) delete current.dataset.menuDismissed;
    else if (!current.contains(event.target)) current.dataset.menuDismissed = '';
  }, true);
  document.addEventListener('input', (event) => {
    const current = picker();
    if (current && event.target.closest('.st-key-outlet_query')) delete current.dataset.menuDismissed;
  }, true);
  document.addEventListener('keydown', (event) => {
    const current = picker();
    if (!current?.contains(event.target)) return;
    const input = current.querySelector('.st-key-outlet_query input');
    const choices = [...current.querySelectorAll('.st-key-outlet_suggestions button:not(:disabled)')];
    if (!choices.length || !input) return;
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      input.focus({preventScroll: true});
      current.dataset.menuDismissed = '';
    } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      delete current.dataset.menuDismissed;
      const i = choices.indexOf(event.target);
      const next = event.key === 'ArrowDown' ? i + 1 : (i < 0 ? choices.length - 1 : i - 1);
      (choices[next] || input).focus();
    }
  }, true);

})();
</script>
""", unsafe_allow_javascript=True)


def route_search_changed():
    st.session_state.keep_outlet_search_open = True
    st.session_state.route_search_result_limit = 15


def saved_search_changed():
    st.session_state.saved_search_result_limit = 15
    st.session_state.pop('outlet_card_edit_id', None)


def active_ids():
    return list(active_route_snapshot()[1])


def set_active_ids(ids, *, expected, name=None):
    replace_active_route(ids, expected=expected, name=name)
    st.session_state.pop('last_route', None)


def append_active_ids(ids):
    try:
        added = append_active_route(ids)
    except (ValueError, sqlite3.Error) as exc:
        st.error(f'Could not add the stops: {exc}')
        st.stop()
    if added:
        st.session_state.pop('last_route', None)
    return added


def keep_edit_section_open():
    """Keep the stop editor visible when its widgets trigger a rerun."""
    st.session_state.keep_outlet_search_open = False
    st.session_state.keep_stop_editor_open = True


def add_to_route(loc_id, slot):
    # Streamlit calls this before the script body on widget events.
    use_route_draft(slot)
    if append_active_ids([loc_id]):
        st.session_state.route_notice = 'Outlet added to the current route.'
    else:
        st.session_state.route_notice = 'This outlet is already in the current route.'
    st.session_state['outlet_query'] = ''
    st.session_state.places_matches = []
    st.session_state.keep_outlet_search_open = True
    st.session_state.keep_stop_editor_open = False
    st.rerun()

def maps_search_link(location):
    name = ' '.join((location.get('name') or '').split())
    address = ' '.join((location.get('address') or '').split())
    query = ', '.join(part for part in dict.fromkeys((name, address)) if part)
    if not query:
        return None
    if not re.search(r'\bmalta\b', query, re.I):
        query += ', Malta'
    return 'https://www.google.com/maps/search/?' + urlencode({'api': 1, 'query': query})


def valid_google_result(place):
    try:
        lat, lon = float(place['latitude']), float(place['longitude'])
        return (all(isinstance(place.get(field), str) and place[field].strip()
                    for field in ('place_id', 'address', 'name'))
                and math.isfinite(lat) and math.isfinite(lon)
                and -90 <= lat <= 90 and -180 <= lon <= 180)
    except (KeyError, TypeError, ValueError):
        return False


def google_result_matches_address_parts(query, place):
    # If the user gave a postcode or leading door number, a broader Google
    # result isn't proof that this particular address exists.
    def postcodes(text):
        return {a+b for a,b in re.findall(r'(?<![A-Z])([A-Z]{3})[ -]*([0-9]{4})(?![0-9])', text.upper())}
    address = place['address']
    requested_codes = postcodes(query)
    if requested_codes and not requested_codes <= postcodes(address):
        return False
    postal_area_only = re.fullmatch(r'[A-Z]{3}[ -]*[0-9]{4}(?:,?\s+MALTA)?', query.upper())
    if postal_area_only and not re.search(
            r'\b(?:triq|trejq(?:a|et)|misra[ħh]|pjazza|sqaq|vjal|passa[ġg][ġg]|street|road|avenue|lane|square)\b',
            address, re.I):
        return False
    door = re.match(r'^\s*(\d+[A-Z]?)(?=[,\s]|$)', query.upper())
    if door:
        address_without_postcode = re.sub(r'(?<![A-Z])[A-Z]{3}[ -]*[0-9]{4}(?![0-9])', '', address.upper())
        if not re.search(r'(?<![A-Z0-9])'+re.escape(door[1])+r'(?![A-Z0-9])', address_without_postcode):
            return False
    return True


def residential_phone_key(raw):
    # Match complete phone numbers, never prefixes or last-digit guesses.
    raw = str(raw or '').strip()
    if not re.fullmatch(r'\+?[0-9][0-9 ()\-.]*', raw):
        return ''
    digits = re.sub(r'\D', '', raw)
    international = raw.startswith('+') or digits.startswith('00')
    if not raw.startswith('+') and digits.startswith('00'):
        digits = digits[2:]
    if len(digits) == 8 and not international:
        return '+356' + digits
    if len(digits) == 11 and digits.startswith('356'):
        return '+' + digits
    return '+' + digits if international and 8 <= len(digits) <= 15 and not digits.startswith(('0', '356')) else ''


def residential_phone_prefix(raw):
    """Return a prefix for suggestions only, never for a save or exact match."""
    raw = str(raw or '').strip()
    if not re.fullmatch(r'\+?[0-9][0-9 ().-]*', raw):
        return ''
    digits = re.sub(r'\D', '', raw)
    if raw.startswith('+') or digits.startswith('00'):
        digits = digits if raw.startswith('+') else digits[2:]
        return '+' + digits if len(digits) >= (7 if digits.startswith('356') else 5) else ''
    if digits.startswith('356') and len(digits) >= 9:
        return '+' + digits
    return '+356' + digits if 4 <= len(digits) <= 8 else ''


def save_google_result_to_route(place, add_to_current_route=True, *, verification_key=None, query=None, from_manager=False, residential_phone=None, keep_review=False, import_source=None):
    """Save or reuse a result, optionally adding it to the route atomically."""
    checked = st.session_state.get(verification_key) if verification_key else None
    if not valid_google_result(place) or not checked or checked[0] != query or not any(
        all(candidate.get(field) == place.get(field) for field in ('place_id', 'address', 'latitude', 'longitude'))
        for candidate in checked[1]
    ):
        raise ValueError('Verify the address with Google and select the correct result before saving.')
    if import_source and (not current_import_row(import_source) or add_to_current_route
                          or len(place['address']) > 240):
        raise ValueError('This review row changed. Verify the current entry again.')
    name = (place.get('name') or '').strip()
    address = format_address_postcodes((place.get('address') or '').strip())
    place_id = (place.get('place_id') or '').strip()
    is_home = bool(place.get('is_home'))
    phone = str(place.get('phone') or '').strip()
    if len(phone) > 50 or '\n' in phone or '\r' in phone:
        raise ValueError('Enter a phone number of up to 50 characters.')
    hours = place.get('weekly_hours') or {}
    if not name or not isinstance(hours, dict):
        raise ValueError('Google did not return a valid outlet name or opening hours.')
    try:
        latitude = float(place['latitude'])
        longitude = float(place['longitude'])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError('Google did not return valid coordinates for this outlet.') from exc
    if not (math.isfinite(latitude) and math.isfinite(longitude)
            and -90 <= latitude <= 90 and -180 <= longitude <= 180):
        raise ValueError('Google returned invalid coordinates for this outlet.')

    with closing(sqlite3.connect(DB_PATH, timeout=15)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN IMMEDIATE')
        existing = db.execute(
            'SELECT id, name, address, place_id, is_home, phone FROM locations '
            'WHERE COALESCE(is_depot, 0) = 0 ORDER BY id'
        ).fetchall()
        match = next((row for row in existing if not is_home and not row['is_home'] and place_id and
                      (row['place_id'] or '').strip() == place_id), None)
        if match is None:
            match = next((row for row in existing if
                          bool(row['is_home']) == is_home and
                          (row['name'] or '').strip().casefold() == name.casefold() and
                          format_address_postcodes((row['address'] or '').strip()).casefold() == address.casefold()), None)
        if residential_phone:
            same_phone = [row for row in existing if row['is_home']
                          and residential_phone_key(row['phone']) == residential_phone]
            if same_phone:
                raise ValueError('This phone number is already saved. Re-enter it to choose the saved address.')
            if match is not None:
                if str(match['phone'] or '').strip():
                    raise ValueError('This name and address already have another number. Review it in Outlets.')
                db.execute(
                'UPDATE locations SET phone = ?, '
                'latitude = CASE WHEN latitude IS NULL OR longitude IS NULL THEN ? ELSE latitude END, '
                'longitude = CASE WHEN latitude IS NULL OR longitude IS NULL THEN ? ELSE longitude END, '
                'place_id = CASE WHEN latitude IS NULL OR longitude IS NULL THEN ? ELSE place_id END '
                'WHERE id = ?',
                (residential_phone, latitude, longitude, place_id, match['id']),
            )
        if import_source and match is not None:
            saved_address = format_address_postcodes(str(match['address'] or '')).strip()
            if normalise_location_text(saved_address) != normalise_location_text(address):
                raise ValueError('This outlet has a different saved address. Review it in Outlets before replacing it.')
            address = ' '.join(saved_address.split())
            db.execute(
                "UPDATE locations SET "
                "latitude=CASE WHEN latitude IS NULL OR longitude IS NULL THEN ? ELSE latitude END, "
                "longitude=CASE WHEN latitude IS NULL OR longitude IS NULL THEN ? ELSE longitude END, "
                "place_id=CASE WHEN TRIM(COALESCE(place_id, '')) = '' THEN ? ELSE place_id END "
                "WHERE id=? AND (latitude IS NULL OR longitude IS NULL OR TRIM(COALESCE(place_id, '')) = '')",
                (latitude, longitude, place_id, match['id']),
            )
        if match is None:
            cursor = db.execute(
                'INSERT INTO locations (name, address, latitude, longitude, service_minutes, '
                'notes, weekly_hours, place_id, is_home, phone) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                (name, address, latitude, longitude, 5, '', json.dumps(hours), place_id, int(is_home), phone),
            )
            outlet_id = cursor.lastrowid
            created = True
        else:
            outlet_id = int(match['id'])
            created = False
        added = bool(add_to_current_route and append_active_route([outlet_id], db=db))

    if import_source:
        confirm_import_address(import_source, {**place, 'address': address}, outlet_id)
        return
    if added:
        st.session_state.pop('last_route', None)
    if add_to_current_route:
        st.session_state.keep_outlet_search_open = True
        st.session_state.keep_stop_editor_open = False
    if not keep_review:
        st.session_state['_clear_address_entry_after_save'] = True
    if not add_to_current_route:
        st.session_state.save_notice = (f'Saved to database: {name}' if created
                                        else f'This location is already saved: {name}')
    elif created:
        st.session_state.save_notice = f'Outlet saved and added to route: {name}'
    elif added:
        st.session_state.save_notice = f'Existing outlet added to route: {name}'
    else:
        st.session_state.save_notice = f'This outlet is already in your route: {name}'
    st.rerun()


if st.session_state.get('route_notice'):
    st.info(st.session_state.pop('route_notice'))
if st.session_state.get('save_notice'):
    st.success(st.session_state.pop('save_notice'))


def parse_optional_time(value, label):
    value = (value or '').strip()
    if not value:
        return None
    try:
        minutes(value)
    except Exception:
        raise ValueError(f'{label} must be HH:MM or blank.')
    return value


def editor(default=None, prefix='new'):
    default = default or {}
    hours = default.get('weekly_hours') or {}
    if isinstance(hours, str):
        try:
            hours = json.loads(hours)
        except (ValueError, TypeError):
            hours = {}
    # Change widget keys when a different Google result is chosen so Streamlit
    # doesn't retain the previous business's stale form values.
    form_version = st.session_state.get('new_place_version', 0) if prefix == 'new_outlet' else 0
    widget_prefix = f'{prefix}_{form_version}'
    saved_as_home = bool(default.get('is_home'))
    with st.form(widget_prefix):
        name = st.text_input('Name' if saved_as_home else 'Outlet name',
                             value=default.get('name') or '', key=f'{widget_prefix}_name', autocomplete='off')
        address = st.text_input('Address', value=default.get('address') or '',
                                key=f'{widget_prefix}_address', autocomplete='off')
        is_home = st.checkbox('Private home', value=bool(default.get('is_home')), key=f'{widget_prefix}_is_home')
        phone = st.text_input('Phone number (optional)',
                              value=default.get('phone') or '',
                              key=f'{widget_prefix}_phone', max_chars=50, autocomplete='off')
        if not saved_as_home:
            st.caption('If you change Private home, save once to update the fields.')
        place_only = (default.get('latitude') is None and default.get('longitude') is None
                      and bool(default.get('place_id')))
        if place_only:
            lat, lon = None, None
            st.caption('This location is identified by its saved Google Maps place.')
        else:
            a,b = st.columns(2)
            if ROUTES96_TRIAL:
                lat, lon = default.get('latitude'), default.get('longitude')
            else:
                lat = a.number_input('Latitude', min_value=-90., max_value=90., value=float(default.get('latitude') or 35.90), format='%.6f', key=f'{widget_prefix}_lat')
                lon = b.number_input('Longitude', min_value=-180., max_value=180., value=float(default.get('longitude') or 14.50), format='%.6f', key=f'{widget_prefix}_lon')
        weekly = {}
        if not saved_as_home:
            st.markdown('**Opening hours**')
            if prefix == 'new_outlet':
                st.caption('Google hours are prefilled when available. Leave a day blank if unknown or unrestricted.')
            else:
                st.caption('Saved hours appear here. Leave unknown days blank, or enter CLOSED for a confirmed closure.')
            day_names = ['Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday']
            for i in range(0,7,2):
                cols = st.columns(2)
                for col, day in zip(cols, day_names[i:i+2]):
                    current = hours.get(day, [])
                    value = 'CLOSED' if current == 'CLOSED' else ', '.join(f'{p[0]}-{p[1]}' for p in current)
                    weekly[day] = col.text_input(f'{day} (HH:MM-HH:MM; multiple periods comma-separated)', value=value, key=f'{widget_prefix}_{day}', autocomplete='off')
        service = st.number_input('Unload minutes', min_value=0, max_value=240, value=int(default.get('service_minutes') if default.get('service_minutes') is not None else 5), key=f'{widget_prefix}_service')
        notes = st.text_area('Notes', value=default.get('notes') or '', key=f'{widget_prefix}_notes')
        submitted = st.form_submit_button('Save outlet')
        if submitted:
            try:
                if not name.strip(): raise ValueError('Enter an outlet name.')
                if ROUTES96_TRIAL and not default.get('id'):
                    raise ValueError('Verify new addresses with Google before saving.')
                if not ROUTES96_TRIAL and not place_only and not (-90 <= lat <= 90 and -180 <= lon <= 180): raise ValueError('Invalid coordinates.')
                if len(phone.strip()) > 50 or '\n' in phone or '\r' in phone:
                    raise ValueError('Enter a phone number of up to 50 characters.')
                # Preserve any previously saved business hours while a location
                # is marked as a home; home routing does not use those hours.
                parsed = dict(hours) if saved_as_home else {}
                for day, raw in weekly.items():
                    periods=[]
                    if raw.strip().casefold() == 'closed':
                        periods='CLOSED'
                    elif raw.strip():
                        for part in raw.split(','):
                            pair=part.strip().split('-',1)
                            if len(pair)!=2: raise ValueError(f'{day}: use HH:MM-HH:MM.')
                            start,end=pair[0].strip(),pair[1].strip()
                            if minutes(end) <= minutes(start): raise ValueError(f'{day}: closing must be after opening.')
                            periods.append([start,end])
                    parsed[day]=periods
                new_id = upsert_location({'name':name.strip(),'address':format_address_postcodes(address.strip()),'latitude':lat,'longitude':lon,
                    'open_time':default.get('open_time'),'close_time':default.get('close_time'),
                    'weekly_hours':json.dumps(parsed),'service_minutes':int(service),
                    'notes':notes,'place_id':default.get('place_id') or '', 'is_home':is_home,
                    'phone':phone.strip()}, default.get('id'))
                if prefix.startswith('edit_'):
                    st.session_state.pop('outlet_card_edit_id', None)
                    active_query = (st.session_state.get('saved_outlets_search') or '').strip().casefold()
                    edited_location = {'name': name, 'address': address, 'phone': phone}
                    if active_query and not matches_location(edited_location, active_query):
                        st.session_state.clear_saved_outlet_search = True
                if prefix == 'new_outlet' and new_id is not None:
                    append_active_ids([new_id])
                st.session_state.save_notice = f'Outlet saved and added to route: {name.strip()}' if prefix == 'new_outlet' else f'Outlet saved: {name.strip()}'
                if prefix == 'new_outlet':
                    st.session_state['_clear_address_entry_after_save'] = True
                st.session_state.new_place = None
                st.session_state.show_new_outlet = False
                st.session_state.places_matches = []
                st.rerun()
            except ValueError as exc: st.error(str(exc))

locations=all_locations()
by_id={int(loc['id']):loc for loc in locations}
try:
    planner_route_snapshot = active_route_snapshot()
except ValueError as exc:
    st.error(str(exc))
    st.stop()
ids=[i for i in planner_route_snapshot[1] if i in by_id]
if len(ids) != len(planner_route_snapshot[1]):
    st.warning('Some route stops are no longer in saved locations. The stored route has not been rewritten.')
route_locations=[by_id[i] for i in ids]
def add_manual_hours(hours, days, first_start, first_end, second_start='', second_end=''):
    """Fill unknown days only, leaving Google's known hours untouched."""
    result = dict(hours or {})
    if not days:
        raise ValueError('Choose at least one day.')
    pairs = [(first_start.strip(), first_end.strip())]
    if second_start.strip() or second_end.strip():
        pairs.append((second_start.strip(), second_end.strip()))
    previous_end = -1
    for start, end in pairs:
        try:
            start_min, end_min = minutes(start), minutes(end)
        except (ValueError, TypeError, IndexError):
            raise ValueError('Enter opening and closing times as HH:MM.')
        if start_min >= end_min or start_min < previous_end:
            raise ValueError('Closing must be after opening, and periods must not overlap.')
        previous_end = end_min
    for day in days:
        if not result.get(day):
            result[day] = [[start, end] for start, end in pairs]
    return result


def review_hours_to_add(existing, reported):
    if not isinstance(existing, dict) or not isinstance(reported, dict):
        raise ValueError('Opening hours could not be read.')
    additions = {}
    for day in (*REVIEW_DAYS, 'Sunday'):
        value = reported.get(day)
        if existing.get(day) or not value:
            continue
        if value == 'CLOSED':
            additions[day] = value
        elif isinstance(value, list):
            periods = []
            for pair in value:
                if not isinstance(pair, list) or len(pair) != 2 or not all(
                    isinstance(t, str) and re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]', t)
                    for t in pair
                ) or pair[0] >= pair[1]:
                    break
                periods.append(pair)
            else:
                periods.sort()
                if all(a[1] <= b[0] for a, b in zip(periods, periods[1:])):
                    additions[day] = periods
    return additions


def save_review_opening_hours(expected, reported):
    with closing(sqlite3.connect(DB_PATH, timeout=15)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN IMMEDIATE')
        current = db.execute('SELECT * FROM locations WHERE id=?', (expected['id'],)).fetchone()
        identifying_fields = ('name', 'address', 'place_id', 'latitude', 'longitude')
        if (current is None or current['is_home'] or current['is_depot']
                or any(current[k] != expected[k] for k in identifying_fields)):
            raise ValueError('This outlet changed. Reopen it and confirm the hours again.')
        existing = json.loads(current['weekly_hours'] or '{}')
        additions = review_hours_to_add(existing, reported)
        if not additions:
            raise ValueError('There are no missing hours to save.')
        db.execute('UPDATE locations SET weekly_hours=? WHERE id=?',
                   (json.dumps({**existing, **additions}), expected['id']))
    return len(additions)


def save_verified_outlet_details(expected, place, *, address_only=False):
    """Save a selected Google address and only its missing phone/hours."""
    outlet_id = int(expected['id'])
    with closing(sqlite3.connect(DB_PATH, timeout=15)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN IMMEDIATE')
        current = db.execute('SELECT * FROM locations WHERE id=?', (outlet_id,)).fetchone()
        identity = ('name', 'address', 'place_id', 'latitude', 'longitude', 'is_home')
        if current is None or any(current[key] != expected.get(key) for key in identity):
            raise ValueError('This outlet changed. Reopen it and verify again.')
        try:
            existing_hours = json.loads(current['weekly_hours'] or '{}')
            if not isinstance(existing_hours, dict):
                raise ValueError()
        except (ValueError, TypeError):
            raise ValueError('Saved opening hours need attention before importing Google details.')

        is_home = bool(current['is_home'])
        additions = {} if is_home or address_only else review_hours_to_add(
            existing_hours, place.get('weekly_hours') or {})
        current_phone = (current['phone'] or '').strip()
        google_phone = str(place.get('phone') or '').strip()
        if len(google_phone) > 50 or '\n' in google_phone or '\r' in google_phone:
            google_phone = ''
        phone_added = not address_only and not is_home and not current_phone and bool(google_phone)
        new_phone = current_phone or (google_phone if phone_added else '')
        new_hours = {**existing_hours, **additions}
        address = format_address_postcodes(place.get('address'))
        changed = db.execute(
            "UPDATE locations SET address=?, latitude=?, longitude=?, place_id=?, weekly_hours=?, phone=? "
            "WHERE id=? AND COALESCE(address,'')=? AND COALESCE(is_depot,0)=0",
            (address, place['latitude'], place['longitude'], place['place_id'],
             json.dumps(new_hours, ensure_ascii=False), new_phone, outlet_id,
             expected.get('address') or ''),
        ).rowcount
        if changed != 1:
            raise ValueError('This outlet changed. Reopen it and verify again.')

    return additions, phone_added, address, new_phone


OUTLET_HOURS_DAYS = (*REVIEW_DAYS, 'Sunday')


def missing_new_outlet_hours(hours):
    return [day for day in OUTLET_HOURS_DAYS if not hours.get(day)]


def show_missing_new_outlet_hours(slot, hours):
    missing = missing_new_outlet_hours(hours)
    if missing:
        detail = 'No regular opening hours confirmed.' if len(missing) == len(OUTLET_HOURS_DAYS) else (
            'Opening hours still unknown: ' + ', '.join(day[:3] for day in missing) + '.')
        slot.warning(f'{detail} You can save the outlet and fill them in later.')
    else:
        slot.empty()


def check_missing_pharmacy_hours(source, candidate, status):
    base_hours = candidate.get('weekly_hours') or {}
    if not any(not base_hours.get(day) for day in REVIEW_DAYS):
        return base_hours
    identity = f"{candidate.get('place_id','')}|{candidate.get('name','')}|{candidate.get('latitude','')}|{candidate.get('longitude','')}"
    key = f'pharmacy_lookup_{source}_' + hashlib.sha256(identity.encode('utf-8')).hexdigest()[:16]
    auto_lookup = bool(re.search(r'\bpharmac(?:y|ies)\b', candidate.get('name', ''), re.I))
    request_lookup = st.button('Find hours on pharmacy.mt', key=key + '_button')
    if request_lookup or (auto_lookup and key not in st.session_state):
        status.warning('Google did not return all regular opening hours. Checking pharmacy.mt now…')
        try:
            st.session_state[key] = lookup_pharmacy_hours(
                candidate['name'], candidate['latitude'], candidate['longitude'])
        except (requests.RequestException, OSError, ValueError, KeyError, TypeError):
            st.session_state[key] = None
    pharmacy = st.session_state.get(key)
    if pharmacy:
        available = review_hours_to_add(base_hours, pharmacy['hours'])
        if available:
            st.write('**Possible missing hours from pharmacy.mt:**')
            for day, times in available.items():
                summary = 'Closed' if times == 'CLOSED' else ', '.join(a+'-'+b for a,b in times)
                st.write(f'{day}: {summary}')
            st.link_button('Check the pharmacy.mt listing', pharmacy['url'])
            st.caption('Check the listing. Sunday and public holiday rota times can differ.')
            if st.checkbox('Use these hours for the missing days', key=key + '_use'):
                return {**base_hours, **available}
    return base_hours


def render_save_confirmed_import(source, candidate, query, state_key):
    error_key = f'pilot_confirm_error_{source}'
    if error := st.session_state.pop(error_key, None):
        st.error(error)
    place_key = hashlib.sha256(candidate['place_id'].encode()).hexdigest()[:12]
    is_home = st.checkbox('Residential address', value=bool(re.match(r'^\s*\d+[A-Za-z]?(?:\s|,)', query)),
                          key=f'pilot_import_home_{source}_{place_key}')
    name = st.text_input('Save as', value=candidate['name'][:120], max_chars=120,
                         key=f'pilot_import_name_{source}_{place_key}', autocomplete='off').strip()
    chosen = dict(candidate, name=name, is_home=is_home, phone='')
    if is_home:
        chosen['weekly_hours'] = {}
    else:
        hours_notice = st.empty()
        chosen['weekly_hours'] = check_missing_pharmacy_hours(source, candidate, hours_notice)
        show_missing_new_outlet_hours(hours_notice, chosen['weekly_hours'])
    def save():
        try:
            save_google_result_to_route(chosen, add_to_current_route=False, verification_key=state_key,
                                        query=query, import_source=source)
        except (ValueError, TypeError, sqlite3.Error, OSError) as exc:
            st.session_state[error_key] = f'Could not save this address: {exc}'
    st.button('Confirm', key=f'pilot_confirm_google_{source}', type='primary', disabled=not name,
              help='Save this verified address to the shared database and update this line.', on_click=save)


def exact_residential_matches(query, results):
    # Places search returns candidates rather than an approval flag. Only
    # a unique full-address match with a door number is safe to auto-save.
    def address_key(value, strip_postcode=False):
        value = format_address_postcodes(value)
        if strip_postcode:
            value = re.sub(r'\b[A-Z]{3} \d{4}\b', '', value, flags=re.I)
        return normalise_location_text(re.sub(r'\bMalta\s*[,.]?\s*$', '', value, flags=re.I))
    has_postcode = bool(re.search(r'\b[A-Z]{3} \d{4}\b', format_address_postcodes(query), re.I))
    key = address_key(query, strip_postcode=not has_postcode)
    if not re.match(r'^\d+[a-z]?\s+\D', key):
        return []
    return [item for item in results if address_key(item['address'], strip_postcode=not has_postcode) == key]


def render_google_search(query, locations, ids, *, source='main', replacement=None,
                         review=False, review_location=None, database_only=False, residential=None, button_label=None):
    query = ' '.join((query or '').split())
    state_key = f'google_address_verified_{source}'
    prompt = button_label or ('Save' if residential else 'Verify with Google')
    max_query_length = 180 if ROUTES96_TRIAL else 240
    query_ready = 3 <= len(query) <= max_query_length and query.isprintable()
    review_quota = driver_review_budget.remaining()
    quota_label = st.empty() if review_quota is not None else None
    if quota_label is not None:
        quota_label.caption(f"Driver test: {review_quota['places']} of 2 Google verifications left.")
    requested = st.button(prompt, key=f'google_check_{source}',
                 disabled=not query_ready or (review_quota is not None and review_quota['places'] <= 0),
                 help='Only searches when tapped. A Google request may incur a charge.')
    if requested:
        st.session_state.pop(state_key, None)
        try:
            options = {'trial_places': True} if ROUTES96_TRIAL else {}
            if review or (replacement is not None and not replacement.get('is_home')):
                options['include_phone'] = True
            # Ground short acronyms in Malta and satisfy the relay's minimum
            # without changing the displayed query or address matching rules.
            lookup_query = f'{query}, Malta' if ROUTES96_TRIAL and len(query) == 3 else query
            progress = ('Checking the address on Google…' if residential else
                        'Checking Google for the address and regular opening hours…')
            with st.spinner(progress, show_time=True):
                results = search_place(lookup_query, **options)
            valid = [item for item in results if valid_google_result(item)
                     and google_result_matches_address_parts(query, item)]
            from uuid import uuid4
            st.session_state[state_key] = (query, valid, uuid4().hex)
        except (MapsError, TypeError, ValueError, KeyError) as exc:
            st.error(str(exc))
        if quota_label is not None:
            quota_label.caption(f"Driver test: {driver_review_budget.remaining()['places']} of 2 Google verifications left.")
    checked = st.session_state.get(state_key)
    if not checked or checked[0] != query:
        if source == 'manager_add' and query_ready and review_quota is not None and review_quota['places'] <= 0:
            st.info('This driver test has no Google verifications left. New addresses still need verification. '
                    'Use a saved outlet, or ask for a fresh test allowance.')
        return
    matches = checked[1]
    if not matches:
        st.info('No matching address found on Google. Check the address and try again. Nothing was saved.')
        return
    if residential:
        exact = exact_residential_matches(query, matches)
        if len(exact) == 1:
            selected_home = exact[0]
            if source == 'residential_manager':
                st.text(f"Verified address: {selected_home['address']}")
                save_residential = st.button('Save outlet', key='manager_save_verified_residential', type='primary')
            else:
                save_residential = requested
        else:
            st.info('Google found possible matches. Choose one only if its pin is the correct delivery location. Nothing was saved.')
            options = exact if exact else matches
            choice_key = f'google_choice_{source}_home_{checked[2]}'
            selected = st.selectbox('Choose the correct Google result', range(len(options)),
                                    index=None, key=choice_key, placeholder='Select an address',
                                    format_func=lambda i: (options[i]['address'] if
                                        options[i]['name'] in options[i]['address'] else
                                        f"{options[i]['name']} | {options[i]['address']}"))
            if selected is None:
                return
            selected_home = options[selected]
            pin = f"{float(selected_home['latitude']):.7f},{float(selected_home['longitude']):.7f}"
            st.link_button('Check this pin on Google Maps',
                           'https://www.google.com/maps/search/?' + urlencode({'api': 1, 'query': pin}))
            save_residential = st.button('Confirm and save address', key=f'{choice_key}_confirm', type='primary')
        if save_residential:
            name, phone = residential
            chosen = dict(selected_home, name=name, phone=phone, is_home=True, weekly_hours={})
            try:
                save_google_result_to_route(chosen, add_to_current_route=False, verification_key=state_key,
                                            query=query, residential_phone=phone)
            except (ValueError, TypeError, sqlite3.Error, OSError) as exc:
                st.error(f'Could not save this residential address: {exc}')
        return
    query_key = hashlib.sha256(query.encode('utf-8')).hexdigest()[:14]
    result_key = f'google_choice_{source}_{query_key}_{checked[2]}'
    selected = st.selectbox('Select the exact Google Maps address', range(len(matches)),
                            index=0 if source.startswith('bulk_') and len(matches)==1 else None,
                            format_func=lambda i: f"{matches[i]['name']} | {matches[i]['address']}",
                            key=result_key, placeholder='Choose the correct address')
    if selected is None:
        return
    chosen = dict(matches[selected])
    if source.startswith('bulk_'):
        st.text(f"{chosen['name']} | {chosen['address']}")
        render_save_confirmed_import(source, chosen, query, state_key)
        return
    if review or replacement is not None or database_only:
        st.write(chosen['address'])
    if review:
        st.caption('Source: Google Maps')
        phone = chosen.get('phone')
        st.write(f'Phone: {phone}' if phone else 'Google Maps did not return a phone number.')
        hours = chosen.get('weekly_hours') or {}
        if hours:
            st.write('**Regular opening hours on Google Maps**')
            for day in (*REVIEW_DAYS, 'Sunday'):
                periods = hours.get(day)
                if periods:
                    summary = 'Closed' if periods == 'CLOSED' else ', '.join(f'{a}-{b}' for a, b in periods)
                    st.write(f'{day}: {summary}')
        else:
            st.info('Google Maps did not return regular opening hours.')
        if review_location is not None and not str(review_location.get('address') or '').strip():
            st.caption('Save the matched address without changing hours. You can confirm the hours separately.')
            if st.button('Save verified address only', key=f'review_save_address_{review_location["id"]}'):
                try:
                    save_verified_outlet_details(review_location, chosen, address_only=True)
                except (OSError, sqlite3.Error, TypeError, ValueError, KeyError) as exc:
                    st.error(f'Could not save the verified address: {exc}')
                else:
                    st.session_state.review_notice = 'Verified address saved. Opening hours still need review.'
                    st.rerun()
        if review_location is not None and hours:
            try:
                existing = json.loads(review_location.get('weekly_hours') or '{}')
                missing_hours = review_hours_to_add(existing, hours)
                if missing_hours:
                    st.caption('Only missing days will be saved. Existing details stay as they are.')
                    verified = st.checkbox(
                        'I checked these regular hours with the outlet or against a schedule it publishes',
                        help='Do not use the same Google result or a Sunday duty roster as independent confirmation.',
                        key=f'{result_key}_{selected}_confirmed_review_hours',
                    )
                    if st.button('Save confirmed hours', key=f'review_save_hours_{review_location["id"]}',
                                 disabled=not verified):
                        days_saved = save_review_opening_hours(review_location, hours)
                        st.session_state.review_notice = (
                            f"Saved opening hours for {review_location['name']} ({days_saved} days).")
                        st.session_state.pop(state_key, None)
                        st.session_state.pop('last_route', None)
                        st.rerun()
                else:
                    st.caption('This result does not fill any missing opening hours.')
            except (OSError, sqlite3.Error, TypeError, ValueError) as exc:
                st.error(f'Could not save opening hours: {exc}')
        return
    if replacement is not None:
        st.caption('Source: Google Maps')
        if not replacement.get('is_home'):
            phone = (chosen.get('phone') or '').strip()
            st.write(f'Phone: {phone}' if phone else 'Google Maps did not return a phone number.')
            hours = chosen.get('weekly_hours') or {}
            if hours:
                st.write('**Regular opening hours on Google Maps**')
                for day in (*REVIEW_DAYS, 'Sunday'):
                    periods = hours.get(day)
                    if periods == 'CLOSED':
                        summary = 'Closed'
                    elif periods:
                        summary = ', '.join(f'{a}-{b}' for a, b in periods)
                    else:
                        summary = 'Not returned or needs review'
                    st.write(f'{day}: {summary}')
            else:
                st.info('Google Maps did not return regular opening hours.')
            st.caption('This saves the verified address and fills only missing phone or opening-hours fields. Existing details stay as they are.')
        save_label = 'Save verified address' if replacement.get('is_home') else 'Save verified address and details'
        if st.button(save_label, key=f'google_replace_{source}_{query_key}'):
            try:
                additions, phone_added, address, new_phone = save_verified_outlet_details(replacement, chosen)
            except (ValueError, sqlite3.Error, TypeError, KeyError) as exc:
                st.error(f'Could not save the verified Google details. Nothing was changed: {exc}')
                return
            editor_name = f'review_{replacement["id"]}' if source.startswith('replace_review_') else f'edit_{replacement["id"]}'
            widget_prefix = f'{editor_name}_0'
            form_values = {f'{widget_prefix}_address': address}
            if phone_added:
                form_values[f'{widget_prefix}_phone'] = new_phone
            for day, periods in additions.items():
                form_values[f'{widget_prefix}_{day}'] = (
                    'CLOSED' if periods == 'CLOSED' else ', '.join(f'{start}-{end}' for start, end in periods)
                )
            st.session_state['_verified_editor_values'] = form_values
            st.session_state.pop('last_route', None)
            st.session_state.pop(state_key, None)
            saved_bits = [f'opening hours for {len(additions)} days'] if additions else []
            if phone_added:
                saved_bits.append('phone number')
            if saved_bits:
                st.session_state.save_notice = f"Verified address and {' and '.join(saved_bits)} saved from Google Maps."
            elif replacement.get('is_home'):
                st.session_state.save_notice = 'Verified address saved from Google Maps.'
            elif (chosen.get('phone') or '').strip() or chosen.get('weekly_hours'):
                st.session_state.save_notice = 'Verified address saved. Existing contact details were preserved.'
            else:
                st.session_state.save_notice = 'Verified address saved from Google Maps. No missing phone or opening hours were returned.'
            st.rerun()
        return
    is_home = st.checkbox('This is a private home or flat', key=f'save_as_home_{source}')
    chosen['is_home'] = is_home
    result_identity = str(chosen.get('place_id') or chosen.get('address') or chosen.get('name') or '')
    if st.session_state.get(f'home_result_identity_{source}') != result_identity:
        st.session_state[f'home_result_identity_{source}'] = result_identity
        st.session_state.pop(f'home_delivery_name_{source}', None)
        st.session_state.pop(f'home_delivery_phone_{source}', None)
    if is_home:
        label = st.text_input('Delivery name (optional)', key=f'home_delivery_name_{source}',
                              help='Use a name or flat number to distinguish deliveries at the same address.', autocomplete='off')
        chosen['name'] = label.strip() or chosen['address']
        chosen['weekly_hours'] = {}
        st.caption('You can find this home later by name or phone number.')
    elif database_only:
        name_key = hashlib.sha256(result_identity.encode('utf-8')).hexdigest()[:16]
        name = st.text_input('Outlet name', value=chosen['name'], max_chars=120,
                             key=f'manager_new_name_{checked[2]}_{name_key}', autocomplete='off')
        chosen['name'] = name.strip()
    chosen_id = (chosen.get('place_id') or '').strip()
    duplicates = [loc for loc in locations if bool(loc.get('is_home')) == is_home and (
        (not is_home and chosen_id and (loc.get('place_id') or '').strip() == chosen_id) or
        ((loc.get('name') or '').strip().casefold() == (chosen.get('name') or '').strip().casefold()
         and format_address_postcodes((loc.get('address') or '').strip()).casefold()
             == format_address_postcodes((chosen.get('address') or '').strip()).casefold()))]
    if duplicates:
        st.info('This location is already saved.')
        if not database_only:
            st.button('Add saved outlet to route', key=f'add_saved_google_{source}',
                      disabled=duplicates[0]['id'] in ids, on_click=add_to_route,
                      args=(duplicates[0]['id'], route_draft_slot))
        return
    hours_notice = st.empty() if not is_home else None
    if not is_home:
        chosen['weekly_hours'] = check_missing_pharmacy_hours(source, matches[selected], hours_notice)
    with st.container() if database_only else st.expander('Optional outlet details'):
        chosen['phone'] = st.text_input('Phone number (optional)', key=f'home_delivery_phone_{source}',
                                        max_chars=50, autocomplete='off')
        if not is_home:
            st.write('**Google opening hours returned:**')
            if chosen.get('weekly_hours'):
                for day, periods in chosen['weekly_hours'].items():
                    st.write(f"{day}: {'Closed' if periods == 'CLOSED' else (', '.join(a+'–'+b for a,b in periods) if periods else 'No hours returned')}")
            else:
                st.info('Google did not return regular opening hours.')
        days = list(OUTLET_HOURS_DAYS)
        existing_hours = chosen.get('weekly_hours') or {}
        unknown_days = [] if is_home else [day for day in days if not existing_hours.get(day)]
        hours_error = None
        if unknown_days:
            identity = (chosen.get('place_id') or chosen.get('address') or chosen['name'])
            widget_id = source + '_' + hashlib.sha256(identity.encode('utf-8')).hexdigest()[:16]
            with st.expander('Add missing opening hours') if database_only else st.container():
                st.caption('Choose days with the same hours. Known hours stay unchanged. Leave days you do not know blank.')
                use_manual = st.checkbox('Add hours before saving', key=f'hours_enabled_{widget_id}')
                if use_manual:
                    selected_days = st.multiselect('Days open', unknown_days,
                        default=[day for day in unknown_days if day in days[:5]],
                        key=f'hours_days_{widget_id}')
                    opening = st.text_input('Opens (24-hour time, e.g. 08:30)', key=f'hours_open_{widget_id}', autocomplete='off')
                    closing_hour = st.text_input('Closes (e.g. 19:00)', key=f'hours_close_{widget_id}', autocomplete='off')
                    split = st.checkbox('Closes and reopens during the day', key=f'hours_split_{widget_id}')
                    opening2 = st.text_input('Reopens (e.g. 16:00)', key=f'hours_open2_{widget_id}', autocomplete='off') if split else ''
                    closing2 = st.text_input('Finally closes (e.g. 19:00)', key=f'hours_close2_{widget_id}', autocomplete='off') if split else ''
                    try:
                        chosen['weekly_hours'] = add_manual_hours(existing_hours, selected_days, opening, closing_hour, opening2, closing2)
                    except ValueError as exc:
                        hours_error = str(exc)
                        st.info(hours_error)
                st.caption('For different hours on other days, edit the saved location in Outlet Manager.')
    if hours_notice is not None:
        show_missing_new_outlet_hours(hours_notice, chosen.get('weekly_hours') or {})
    if not database_only and st.button('Save and add to route', key=f'save_google_to_route_{source}', disabled=bool(hours_error)):
        try:
            save_google_result_to_route(chosen, verification_key=state_key, query=query, keep_review=source.startswith('bulk_'))
        except (ValueError, TypeError, sqlite3.Error, OSError) as exc:
            st.error(f'Could not save this location and add it to the route: {exc}')
    save_label = 'Save outlet' if database_only else 'Save to database only'
    if st.button(save_label, key=f'save_google_only_{source}', disabled=bool(hours_error) or not chosen['name']):
        try:
            save_google_result_to_route(chosen, add_to_current_route=False, verification_key=state_key,
                                        query=query, from_manager=database_only, keep_review=source.startswith('bulk_'))
        except (ValueError, TypeError, sqlite3.Error, OSError) as exc:
            st.error(f'Could not save this location: {exc}')


def render_route_maps_links(result, order_label):
    route_segments = navigation_segments(result, max_waypoints=3)
    if route_segments:
        first_segment_url = route_segments[0][2]
        if result[0].get('_gps_origin'):
            url = urlsplit(first_segment_url)
            first_segment_url = urlunsplit(url._replace(query=urlencode(
                [(k, v) for k, v in parse_qsl(url.query)
                 if k not in ('origin', 'origin_place_id')])))
        if len(route_segments) == 1:
            st.link_button(f'Open {order_label} route in Google Maps',
                           first_segment_url, type='primary', use_container_width=True)
        else:
            segment_label = 'Start edited route' if order_label == 'edited' else 'Start route'
            st.link_button(f'{segment_label} · segment 1 of {len(route_segments)} in Google Maps',
                           first_segment_url, type='primary', use_container_width=True)
            st.caption(f"Segment 1: {result[route_segments[0][0]].get('name') or 'Start'} → {result[route_segments[0][1]].get('name') or 'Next stop'}.")
            with st.expander('Continue route in Google Maps'):
                st.caption(f'Open each segment after completing the previous one. Every segment follows the {order_label} stop order.')
                for segment_number, (start_index, end_index, segment_url) in enumerate(route_segments[1:], start=2):
                    start_name = result[start_index].get('name') or 'Previous stop'
                    end_name = result[end_index].get('name') or 'Next stop'
                    st.link_button(f'Segment {segment_number}: {start_name} → {end_name}',
                                   segment_url, use_container_width=True)
            st.caption(f'This route is split into {len(route_segments)} Google Maps segments so iPhone Maps includes every stop.')
    else:
        st.caption('Use the individual navigation links below for this route.')


def render_saved_route_navigation(saved_route, locations_by_id):
    # Use the saved order without re-running optimisation or changing the active list.
    order = json.loads(saved_route['stop_ids'])
    if any(stop_id not in locations_by_id for stop_id in order):
        st.warning('A stop on this saved route is no longer available.')
        return
    start_id = saved_route.get('start_stop_id')
    end_id = saved_route.get('end_stop_id')
    order = [stop_id for stop_id in order if stop_id not in (start_id, end_id)]
    if end_id is not None and end_id not in locations_by_id:
        st.warning('The finish on this saved route is no longer available.')
        return
    stops = [locations_by_id[stop_id] for stop_id in order]
    if not stops and end_id is None:
        st.info('No delivery stops left on this saved route.')
        return
    st.caption(f"Saved order for {saved_route['name']}. No new optimisation is run.")
    try:
        depot_point = json.loads(get_setting('depot_json') or '{}')
    except (TypeError, ValueError):
        depot_point = {}
    if not isinstance(depot_point, dict):
        depot_point = {}
    origin = depot_point if start_id is None else locations_by_id.get(start_id)
    finish = depot_point if saved_route['return_to_txp'] else locations_by_id.get(end_id)
    if origin and finish and all(has_routing_location(point) for point in (origin, *stops, finish)):
        render_route_maps_links([origin, *stops, finish], 'saved')
    else:
        st.info('The full itinerary is unavailable because a start, finish or stop has no usable map location.')
        st.link_button('Navigate to first delivery', navigate_to_stop_url(stops[0] if stops else locations_by_id[end_id]), width='stretch')
    with st.expander('Navigate to each stop', expanded=False):
        for ix, stop in enumerate(stops, start=1):
            st.link_button(f"{ix}. {stop['name']}", navigate_to_stop_url(stop), width='stretch')
        if end_id is not None:
            st.link_button(f"Finish: {locations_by_id[end_id]['name']}",
                           navigate_to_stop_url(locations_by_id[end_id]), width='stretch')
        if saved_route['return_to_txp'] and depot_point.get('name'):
            st.link_button('Return to depot', navigate_to_stop_url(depot_point), width='stretch')


@st.fragment
def render_residential_entry(scope='residential', *, from_manager=False):
    use_route_draft(route_draft_slot)
    label_mode = 'visible' if from_manager else 'collapsed'
    phone = st.text_input('Residential telephone number', placeholder='Telephone number',
                          key=f'{scope}_phone', label_visibility=label_mode,
                          live='250ms', max_chars=30, type='search', autocomplete='off')
    phone_key = residential_phone_key(phone)
    if st.session_state.get(f'{scope}_phone_context') != phone_key:
        st.session_state[f'{scope}_phone_context'] = phone_key
        for key in (f'{scope}_confirm', f'{scope}_name', f'{scope}_address',
                    f'google_address_verified_{scope}'):
            st.session_state.pop(key, None)
    saved = []
    suggestions = []
    prefix = residential_phone_prefix(phone)
    if phone_key or prefix:
        for loc in all_locations():
            if not loc.get('is_home'):
                continue
            number = residential_phone_key(loc.get('phone'))
            if phone_key and number == phone_key:
                saved.append(loc)
            elif prefix and number.startswith(prefix):
                suggestions.append((loc, number))
    if not saved and suggestions:
        st.caption('Saved residential numbers')
        for loc, number in suggestions[:6]:
            label = f"{loc['name']} | number ending {number[-4:]}"
            if not from_manager and loc.get('address'):
                label += f" | {loc['address']}"
            st.button(label, key=f'{scope}_phone_suggestion_{loc["id"]}', width='stretch',
                      on_click=st.session_state.__setitem__, args=(f'{scope}_phone', number))
        if len(suggestions) > 6:
            st.caption('Type another digit to narrow the matches.')
    if not phone_key:
        if phone and sum(c.isdigit() for c in phone) >= 8 and not suggestions:
            st.caption('Enter a full Maltese number or include the international country code.')
        return
    if saved:
        if from_manager:
            st.info('This number is already saved. Use Outlet Manager search to open its contact card.')
            for loc in saved:
                st.text(f"{loc['name']} | {loc['address'] or 'Address not saved'}")
            return
        existing_ids = active_ids()
        for loc in saved:
            label = f"{loc['name']} | {loc['address'] or 'Address not saved'}"
            on_route = loc['id'] in existing_ids
            has_pin = (loc.get('latitude') is not None and loc.get('longitude') is not None
                       or bool(loc.get('place_id')))
            st.button(label + (' (on route)' if on_route else ''), key=f'residential_add_{loc["id"]}',
                      disabled=on_route or not has_pin, width='stretch',
                      on_click=add_to_route, args=(loc['id'], route_draft_slot))
            if not has_pin:
                st.caption('Verify this saved address in Outlets before adding it.')
        return
    if not from_manager and not st.checkbox('Is this a residential delivery?', key=f'{scope}_confirm'):
        return
    st.caption('New number. Only the address goes to Google; name and phone stay in Routes.')
    name = st.text_input('Recipient name', key=f'{scope}_name', max_chars=120, autocomplete='off').strip()
    address = st.text_input('Full residential address', key=f'{scope}_address', max_chars=180,
                            placeholder='Door or flat, street, locality and postcode', autocomplete='off').strip()
    if name and address:
        render_google_search(address, locations, active_ids(), source=scope,
                             residential=(name, phone_key),
                             button_label='Verify address' if from_manager else None)

def render_planner():
    with st.container(key='route_draft_strip', gap='small'):
        tabs_column, new_column, actions_column = st.columns([3, 1, 2], gap='small', vertical_alignment='center')
        if actions_column.button('Route menu', key='new_route_top'):
            st.session_state.r96_route_actions = True
            st.session_state.r96_open_saved = False
            st.session_state.confirm_new_route = False
            st.session_state.r96_name_before_new = False
            st.session_state.pop('r96_new_replace', None)
            st.session_state.r96_save_only = False
            st.session_state.pending_route_load = None
            st.session_state.pop('pending_saved_route_delete', None)
        if ROUTES96_TRIAL:
            if draft_two_exists:
                chosen = tabs_column.radio(
                    'Route draft', [1, 2], index=route_draft_slot - 1,
                    format_func=lambda slot: f'Route {slot}', horizontal=True,
                    label_visibility='collapsed', key=f'route_draft_selector_{route_draft_slot}',
                )
                if chosen != route_draft_slot:
                    _persist_draft_options(_route_options())
                    _open_draft(chosen)
            else:
                tabs_column.markdown('**Route 1**')
                with new_column.popover('+', help='Add a second route'):
                    for copy, label, key in (
                        (False, 'New empty route', 'draft_create_empty'),
                        (True, 'Copy this route', 'draft_create_copy'),
                    ):
                        if st.button(label, key=key, width='stretch', disabled=copy and not ids):
                            try:
                                create_second_draft(copy_from=planner_route_snapshot if copy else None,
                                                    options=_route_options() if copy else None)
                                _persist_draft_options(_route_options())
                            except (ValueError, sqlite3.Error) as exc:
                                st.warning(str(exc))
                            else:
                                _open_draft(2)
    release_outlets = [row for row in locations if not row.get('is_depot')]
    release_by_id = {int(row['id']): row for row in release_outlets}
    st.subheader('Add a delivery stop')
    if st.session_state.pop('clear_outlet_query', False):
        st.session_state['outlet_query'] = ''
    requested_query = st.session_state.pop('pending_outlet_query', None)
    if requested_query is not None:
        st.session_state['outlet_query'] = requested_query
        route_search_changed()

    all_route_search_locations = release_outlets

    @st.fragment
    def render_outlet_search():
        # Typing refreshes suggestions only. Do not rerender the app tabs,
        # camera, route list or optimisation controls for every edit.
        use_route_draft(route_draft_slot)
        ids = active_ids()
        with st.container(key='outlet_picker', gap=None):
            query = st.text_input('Outlet name or address', placeholder='Outlet, street or locality',
                                  key='outlet_query', type='search', live='180ms',
                                  on_change=route_search_changed, autocomplete='off')
            raw_query = format_address_postcodes(query.strip())
            # A three-letter business can be verified without broadening autocomplete.
            letter_count = sum(char.isalpha() for char in raw_query)
            phone_ready = (all(char.isdecimal() or char in '+-(). ' for char in raw_query)
                           and sum(char.isdecimal() for char in raw_query) >= 4)
            search_ready = letter_count >= 4 or phone_ready or bool(canonical_postcode(raw_query))
            verify_ready = letter_count >= 3 or phone_ready
            if search_ready:
                local_matches = [loc for loc in all_route_search_locations if matches_location(loc, raw_query)]
            elif letter_count == 3:
                exact_name = normalise_location_text(raw_query)
                local_matches = [loc for loc in all_route_search_locations
                                 if normalise_location_text(loc.get('name')) == exact_name]
            else:
                local_matches = []
            if local_matches:
                entries = []
                for loc in local_matches:
                    name = loc['name']
                    place = location_locality(loc)
                    visible_place = place or ('Locality unverified' if loc.get('address') else 'Address not saved')
                    label = name if place and name.casefold().endswith(place.casefold()) else f'{name} · {visible_place}'
                    entries.append((loc, label))
                label_counts = Counter(label.casefold() for _, label in entries)
                with st.container(key='outlet_suggestions', gap=None):
                    for loc, label in entries:
                        address = str(loc.get('address') or '').strip()
                        # Distinguish same-name results and show home addresses; keep other rows compact.
                        if (loc.get('is_home') or label_counts[label.casefold()] > 1) and address and address.casefold() not in label.casefold():
                            label = f'{label} · {address}'
                        on_route = loc['id'] in ids
                        st.button(f'{label} (on route)' if on_route else label, key=f'add_{loc["id"]}',
                                  width='stretch', disabled=on_route, on_click=add_to_route, args=(loc['id'], route_draft_slot))
        if search_ready and not local_matches:
            st.info('No saved match. Check the spelling and locality, or look it up.')
            for suggestion_index, (label, replacement_query) in enumerate(suggest_saved_corrections(raw_query, all_route_search_locations)):
                if st.button(f'Did you mean {label}?', key=f'route_typo_{suggestion_index}'):
                    st.session_state['pending_outlet_query'] = replacement_query
                    st.rerun()
        if verify_ready:
            render_google_search(raw_query, locations, ids)
    render_outlet_search()

    render_residential_entry()

    mode = st.session_state.get('route_entry_tool')
    with st.container(key='route_entry_toolbar'):
        paperclip, camera_column, chauffeur, microphone, postcode = st.columns(
            [1, 1, 1, 1, 2], gap='small', vertical_alignment='bottom')
        for col, key, label in (
            (paperclip, 'import', 'Attach stop list'),
            (chauffeur, 'chauffeur', 'Routes assistant'),
            (microphone, 'mic', 'Microphone'),
            (postcode, 'postcode', 'PostCode'),
        ):
            with col:
                if st.button(label, key=f'route_tool_{key}', help=label):
                    st.session_state.route_entry_tool = None if mode == key else key
                    mode = st.session_state.route_entry_tool
        with camera_column:
            scan = capture_route_photo(key='outlet_address_camera',
                                       ack=st.session_state.get('last_outlet_scan'))
    if isinstance(scan, dict) and scan.get('id') and scan.get('id') != st.session_state.get('last_outlet_scan'):
        st.session_state.last_outlet_scan = scan['id']
        st.session_state.pop('outlet_scan_warning', None)
        scan_log = logging.getLogger('uvicorn.error')
        try:
            if scan.get('error'):
                raise AddressScanError('Could not open this photo. Try a new photo or a JPEG.')
            if scan.get('shortcut'):
                recognised = consume_scan(scan['shortcut'])
                if recognised is None:
                    raise AddressScanError('TXP Scan expired. Take a new photo from the camera button.')
                try:
                    lines, fields = parse_shortcut_text(recognised)
                except ValueError as exc:
                    raise AddressScanError(str(exc)) from exc
                if not lines:
                    raise AddressScanError('TXP Scan did not return any readable text.')
                set_review(lines, source='shortcut', metadata=fields)
            else:
                scan_log.info('Routes camera: photo received')
                with st.spinner('Photo received. Reading the text...', show_time=True):
                    stage_camera_photo(scan.get('image'))
            scan_log.info('Routes camera: review ready')
            st.session_state.route_entry_tool = None
        except AddressScanError as exc:
            scan_log.info('Routes camera: photo could not be processed')
            st.session_state.outlet_scan_warning = str(exc)
        except Exception as exc:
            scan_log.warning('Routes camera: reader failed (%s)', type(exc).__name__)
            st.session_state.outlet_scan_warning = 'The photo arrived, but the reader stopped. Try again.'
        st.rerun()
    if scan_warning := st.session_state.get('outlet_scan_warning'):
        st.warning(scan_warning)
    def verify_entry(address, source):
        if not source.startswith('bulk_'):
            render_google_search(address, locations, ids, source=source)
            return
        phone_pattern = r'(?<!\w)(?:\+|00)?(?:\d[ ().\-]*){8,}(?!\w)'
        address_part = re.search(r'(?:^|,\s*)(\d{1,5}[A-Za-z]?(?:\s|,).+)$', address)
        business = re.search(r'\b(?:pharmacy|stores|supermarket|shop|clinic)\b', address, re.I)
        default = address_part[1].strip() if address_part else (address.strip() if business else '')
        if re.search(phone_pattern, default):
            default = ''
        with st.popover('Verify with Google', help='Check this entry only. Nothing is saved automatically.'):
            query = st.text_input('Outlet or address to verify', value=default[:180], max_chars=180,
                                  key=f'pilot_verify_query_{source}',
                                  help='Remove any recipient name or telephone number before searching.', autocomplete='off')
            if re.search(phone_pattern, query):
                st.warning('Enter just the outlet or address, without a telephone number.')
            else:
                render_google_search(query, locations, active_ids(), source=source, button_label='Search Google')

    if mode == 'import':
        render_96_import(release_outlets, release_by_id, active_ids, append_active_ids, inline=True, verify=verify_entry)
        with st.expander('Upload a photo instead'):
            st.caption('If the camera or TXP Scan cannot open here, choose or drop a JPEG or PNG up to 3 MB.')
            photo_file = st.file_uploader('Address photo', type=['jpg', 'jpeg', 'png'],
                                          max_upload_size=3, key='routes_fallback_photo')
            if st.button('Scan uploaded photo', key='scan_fallback_photo', disabled=photo_file is None):
                try:
                    if not 0 < photo_file.size <= 3_000_000:
                        raise AddressScanError('Choose a JPEG or PNG up to 3 MB.')
                    with st.spinner('Reading the photo...', show_time=True):
                        stage_camera_photo(base64.b64encode(photo_file.getvalue()).decode('ascii'))
                except AddressScanError as exc:
                    st.warning(str(exc))
    elif mode in ('chauffeur', 'mic'):
        render_96_assistant(release_outlets, release_by_id, active_ids, append_active_ids,
                            mode='voice' if mode == 'mic' else 'typing', verify=verify_entry)
    elif mode == 'postcode':
        st.caption('Search addresses already saved in Routes. Use a postcode with or without a space.')
        with st.form('route_postcode_form'):
            postcode_input = st.text_input('Postcode', key='route_postcode', placeholder='MST 9059', autocomplete='off')
            house = st.text_input('House number (optional)', key='route_house', placeholder='12', autocomplete='off')
            submitted = st.form_submit_button('Find saved address')
        if submitted:
            st.session_state.route_postcode_lookup = (canonical_postcode(postcode_input),
                                                       re.sub(r'[^A-Z0-9]', '', house.upper()))
        code, building = st.session_state.get('route_postcode_lookup', ('', ''))
        if submitted and not code:
            st.info('Enter three letters and four digits, for example MST 9059 or MST9059.')
        if code:
            postcode_choices = []
            for loc in all_route_search_locations:
                address = str(loc.get('address') or '')
                stored_codes = postcode_codes(address)
                stored_house = re.match(r'^\s*(\d+[A-Z]?)(?=[,\s]|$)', address.upper())
                if code in stored_codes and (not building or (stored_house and stored_house[1] == building)):
                    postcode_choices.append(loc)
            if not postcode_choices:
                st.info('No saved address found. Try the street and town in the main search.')
            for loc in postcode_choices:
                label = f"{loc['name']} · {loc.get('address') or location_locality(loc)}"
                st.button(label, key=f'route_postcode_add_{loc["id"]}', disabled=loc['id'] in ids,
                          on_click=add_to_route, args=(loc['id'], route_draft_slot))
    render_96_review(release_outlets, release_by_id, active_ids, append_active_ids, only_camera=True, verify=verify_entry)
    def _toggle_optimisation():
        st.session_state.r96_optimisation = not st.session_state.get('r96_optimisation', False)

    def _toggle_stop_editor():
        opening = not st.session_state.get('keep_stop_editor_open', False)
        if opening:
            st.session_state.pop('compact_selected_stop', None)
        st.session_state.keep_stop_editor_open = opening

    show_optimisation = st.session_state.get('r96_optimisation', False)
    def close_route_actions():
        st.session_state.r96_route_actions = False
        st.session_state.r96_open_saved = False
        st.session_state.confirm_new_route = False
        st.session_state.r96_name_before_new = False
        st.session_state.pop('r96_new_replace', None)
        st.session_state.r96_save_only = False
        st.session_state.pending_route_load = None
        st.session_state.pop('pending_saved_route_delete', None)
        st.session_state.pop('saved_routes_notice', None)
        st.session_state.pop('saved_route_maps_id', None)
        st.session_state.pop('route_menu_expected', None)
        st.session_state.pop('route_load_expected', None)

    def finish_start_new():
        for key in ('route_name','temporary_start_id','temporary_end_id','pilot_bulk','last_route',
                    'pilot_dialogue_heard','pilot_dialogue_reply','pilot_dialogue_offer',
                    'pilot_dictation_groups','pilot_chat_preview','pilot_voice_reply'):
            st.session_state.pop(key, None)
        st.session_state.pop('route_gps_start', None)
        st.session_state.pop('route_alternative_start', None)
        st.session_state['start_from_txp'] = True
        st.session_state['return_to_txp'] = True
        st.session_state.r96_optimisation = False
        close_route_actions()
        st.session_state.route_notice = 'Started a new route. Your saved outlets are unchanged.'
        st.rerun()

    @st.dialog('Route menu', width='small', position='center', on_dismiss=close_route_actions)
    def show_route_actions():
        # A dialog can rerun independently of the page.
        use_route_draft(route_draft_slot)
        if not st.session_state.get('r96_open_saved') and not st.session_state.get('confirm_new_route'):
            if st.button('New route', key='r96_start_new', width='stretch'):
                st.session_state.route_menu_expected = active_route_snapshot()
                st.session_state.confirm_new_route = True
                st.rerun()
            if st.button('Save current route', key='r96_save_current', width='stretch', disabled=not active_ids()):
                st.session_state.route_menu_expected = active_route_snapshot()
                st.session_state.r96_save_only = True
                st.session_state.r96_name_before_new = True
                st.session_state.confirm_new_route = True
                st.rerun()
            if st.button('Show saved routes', key='r96_open', width='stretch'):
                st.session_state.r96_open_saved = True
                st.rerun()
        if st.session_state.get('r96_route_actions') and st.session_state.get('r96_open_saved'):
            st.markdown('**Saved routes**')
            notice = st.session_state.pop('saved_routes_notice', None)
            if notice:
                st.success(notice)
            try:
                stored_routes = list_routes()
                if not stored_routes:
                    st.info('No saved routes yet. Close this menu to save your current route.')
                else:
                    pending_delete = st.session_state.get('pending_saved_route_delete')
                    pending_load = st.session_state.get('pending_route_load')
                    if pending_delete is not None:
                        st.warning(f"Delete the saved route '{pending_delete['name']}'? Your current route and saved outlets will stay as they are.")
                        cancel_column, delete_column = st.columns(2)
                        if cancel_column.button('Cancel deletion', key='cancel_saved_route_delete'):
                            st.session_state.pop('pending_saved_route_delete', None)
                            st.rerun()
                        if delete_column.button('Confirm deletion', key='confirm_saved_route_delete', type='primary'):
                            try:
                                with closing(sqlite3.connect(DB_PATH, timeout=15)) as db, db:
                                    db.row_factory = sqlite3.Row
                                    db.execute('BEGIN IMMEDIATE')
                                    row = db.execute('SELECT * FROM saved_routes WHERE id=?', (pending_delete['id'],)).fetchone()
                                    if row is None or dict(row) != pending_delete:
                                        raise ValueError('This route changed or was already deleted. Cancel and select it again.')
                                    db.execute('DELETE FROM saved_routes WHERE id=?', (pending_delete['id'],))
                            except (ValueError, sqlite3.Error, OSError) as exc:
                                st.error(f'Could not delete the saved route: {exc}')
                            else:
                                st.session_state.pop('pending_saved_route_delete', None)
                                st.session_state.saved_routes_notice = f"Deleted saved route: {pending_delete['name']}"
                                st.rerun()
                    elif pending_load is not None:
                        st.warning(f"Load '{pending_load['name']}' and replace your current stop list? Save your current route first if you want to keep it.")
                        if st.button('Confirm load', key='confirm_open_saved_route'):
                            restored = activate_route(pending_load['id'],
                                expected_active=st.session_state.route_load_expected,
                                expected_saved=pending_load)
                            st.session_state['return_to_txp'] = restored['return_to_txp']
                            st.session_state['temporary_end_id'] = restored['end_stop_id']
                            st.session_state['start_from_txp'] = restored['start_stop_id'] is None
                            st.session_state.pop('route_gps_start', None)
                            st.session_state.pop('route_alternative_start', None)
                            st.session_state['temporary_start_id'] = restored['start_stop_id']
                            st.session_state.pop('compact_selected_stop', None)
                            st.session_state.pop('last_route', None)
                            close_route_actions()
                            st.session_state.keep_stop_editor_open = True
                            st.session_state.keep_outlet_search_open = False
                            st.session_state.route_notice = f"Opened route: {restored['name']}"
                            st.rerun()
                        if st.button('Cancel loading', key='cancel_open_saved_route'):
                            st.session_state.pending_route_load = None
                            st.rerun()
                    else:
                        for route in stored_routes:
                            route_id = route['id']
                            with st.container(border=True):
                                st.write(route['name'], unsafe_allow_html=False)
                                load_column, delete_column, maps_column = st.columns(3)
                                if load_column.button('Load', key=f'open_saved_route_{route_id}', width='stretch'):
                                    st.session_state.route_load_expected = active_route_snapshot()
                                    st.session_state.pending_route_load = route
                                    st.rerun()
                                if delete_column.button('Delete', key=f'request_saved_route_delete_{route_id}', width='stretch'):
                                    with closing(sqlite3.connect(DB_PATH, timeout=15)) as db:
                                        db.row_factory = sqlite3.Row
                                        row = db.execute('SELECT * FROM saved_routes WHERE id=?', (route_id,)).fetchone()
                                        if row is None:
                                            raise ValueError('This saved route is no longer available.')
                                        st.session_state.pending_saved_route_delete = dict(row)
                                    st.rerun()
                                if ROUTES96_TRIAL:
                                    maps_open = st.session_state.get('saved_route_maps_id') == route_id
                                    if maps_column.button('Maps', key=f'saved_route_maps_{route_id}', width='stretch'):
                                        st.session_state.saved_route_maps_id = None if maps_open else route_id
                                        st.rerun()
                                    if maps_open:
                                        render_saved_route_navigation(route, by_id)
            except (ValueError, sqlite3.Error, OSError) as exc:
                st.error(f'Could not open saved routes: {exc}')
            if st.button('Back', key='r96_back_from_load'):
                st.session_state.pending_route_load = None
                st.session_state.pop('saved_route_maps_id', None)
                st.session_state.pop('pending_saved_route_delete', None)
                st.session_state.r96_open_saved = False
                st.rerun()
        if st.session_state.get('confirm_new_route'):
            route_expected = st.session_state.get('route_menu_expected')
            if route_expected is None:
                st.warning('Close the route menu and review the current stops again.')
                return
            route_before_clear = list(route_expected[1])
            save_only = bool(st.session_state.get('r96_save_only'))
            pending = st.session_state.get('r96_new_replace')
            if pending:
                from trial_saved_replace import replace_saved_route
                old, reviewed_ids, return_flag, end_id, start_id = pending
                suffix = '?' if save_only else ' and then start a new route?'
                st.warning(f"Replace the saved route '{old['name']}'{suffix}")
                replace_label = 'Replace saved route' if save_only else 'Replace and start new route'
                if st.button(replace_label, type='primary', key='r96_replace_and_new', width='stretch'):
                    try:
                        if save_only and route_before_clear != reviewed_ids:
                            raise ValueError('The current stops changed. Cancel and review the route again.')
                        replace_saved_route(old, reviewed_ids, return_flag, end_id, start_id,
                                            clear_active=not save_only, expected_active=route_expected)
                        if save_only:
                            close_route_actions()
                            st.session_state.save_notice = f"Replaced '{old['name']}' with the current stop order."
                            st.rerun()
                        finish_start_new()
                    except (ValueError, sqlite3.Error, OSError) as exc:
                        st.error(f'Could not replace the saved route. {exc}')
                if st.button('Cancel replacement', key='r96_cancel_replace_new', width='stretch'):
                    st.session_state.pop('r96_new_replace', None)
                    st.session_state.r96_name_resume = old['name']
                    st.rerun()
                return
            save_clear, name = False, ''
            naming = save_only or bool(route_before_clear and st.session_state.get('r96_name_before_new'))
            if naming:
                current_name = get_setting('active_route_name') if save_only else None
                if not current_name or current_name == 'New delivery route':
                    current_name = malta_now().strftime('%d %b %Y %H:%M')
                default_name = st.session_state.pop('r96_name_resume', current_name)
                name = st.text_input('Route name', value=default_name, key='r96_save_before_clear', autocomplete='off')
                save_label = 'Save route' if save_only else 'Save and start new route'
                save_clear = st.button(save_label, type='primary', key='r96_save_clear', width='stretch', disabled=not route_before_clear)
                clear_only = False
                if st.button('Back', key='r96_back_from_name', width='stretch'):
                    st.session_state.r96_name_before_new = False
                    if save_only:
                        st.session_state.r96_save_only = False
                        st.session_state.confirm_new_route = False
                    st.rerun()
            else:
                if route_before_clear:
                    st.write('Save your current route before starting a new one?')
                    if st.button('Yes, save it', type='primary', key='r96_name_before_clear', width='stretch'):
                        st.session_state.r96_name_before_new = True
                        st.rerun()
                clear_label = 'No, start without saving' if route_before_clear else 'Start new route'
                clear_only = st.button(clear_label, key='r96_clear_only', width='stretch')
            if save_clear or clear_only:
                try:
                    if save_clear:
                        return_flag = st.session_state.get('return_to_txp', True)
                        end_id = None if return_flag else st.session_state.get('temporary_end_id')
                        start_id = (None if st.session_state.get('start_from_txp', True) or
                                    st.session_state.get('route_alternative_start') == 'Use my current location'
                                    else st.session_state.get('temporary_start_id'))
                        from trial_saved_replace import lookup_saved_route
                        existing = lookup_saved_route(name.strip()) if 0 < len(name.strip()) <= 100 else None
                        if existing is not None:
                            st.session_state.r96_new_replace = (existing, route_before_clear, return_flag, end_id, start_id)
                            st.rerun()
                        save_route(name, route_before_clear, return_flag, end_id, start_id,
                                   expected_active=route_expected, clear_active=not save_only)
                        if save_only:
                            close_route_actions()
                            st.session_state.save_notice = f"Saved '{name.strip()}' with the current stop order."
                            st.rerun()
                    if clear_only:
                        set_active_ids([], expected=route_expected, name='New delivery route')
                    finish_start_new()
                except (ValueError, sqlite3.Error, OSError) as exc:
                    st.error(f'Could not clear the route: {exc}')
            if st.button('Cancel', key='r96_cancel_clear', width='stretch'):
                close_route_actions()
                st.rerun()
    if st.session_state.get('r96_route_actions'):
        show_route_actions()
    applied_order = active_optimised_order(planner_route_snapshot) if ROUTES96_TRIAL else None
    if ROUTES96_TRIAL and ids and not st.session_state.get('r96_endpoint_defaults_loaded'):
        st.session_state.r96_endpoint_defaults_loaded = True
        try:
            all_saved = list_routes()
            name = get_setting('active_route_name')
            named = next((r for r in all_saved if r['name'] == name and json.loads(r['stop_ids']) == ids), None)
            matching = [r for r in all_saved if json.loads(r['stop_ids']) == ids]
            restore = named or (matching[0] if not name and len(matching) == 1 else None)
            if applied_order:
                restore = {'start_stop_id': applied_order['start_id'],
                           'end_stop_id': applied_order['end_id'],
                           'return_to_txp': applied_order['end_id'] is None}
            if applied_order and applied_order.get('gps') and 'route_alternative_start' not in st.session_state:
                st.session_state['route_alternative_start'] = 'Use my current location'
            if restore:
                for key, value in {
                    'start_from_txp': restore['start_stop_id'] is None,
                    'temporary_start_id': restore['start_stop_id'],
                    'return_to_txp': bool(restore['return_to_txp']),
                    'temporary_end_id': restore['end_stop_id'],
                }.items():
                    if key not in st.session_state:
                        st.session_state[key] = value
        except (sqlite3.Error, OSError, TypeError, ValueError):
            pass
    st.subheader('Your delivery route')
    # Reserve the main navigation spot before the stop editor and calculation
    # options. Populate it only when the current order has usable Maps links.
    route_start_actions = st.container(key='route_start_actions', gap='small')
    if st.session_state.pop('optimised_order_saved', False):
        st.success('Optimised delivery order saved to your current route.')
    if ROUTES96_TRIAL and ids and not applied_order and not st.session_state.get('r96_open_saved'):
        try:
            exact_saved = [item for item in list_routes() if json.loads(item['stop_ids']) == ids]
            active_saved_name = get_setting('active_route_name')
            named_saved = next((item for item in exact_saved if item['name'] == active_saved_name), None)
            current_saved = named_saved or (exact_saved[0] if len(exact_saved) == 1 else None)
            if current_saved is not None:
                with route_start_actions:
                    render_saved_route_navigation(current_saved, by_id)
        except (sqlite3.Error, OSError, TypeError, ValueError):
            st.caption('Open a saved route from the + menu to navigate.')

    if applied_order and not st.session_state.get('r96_optimisation'):
        for key, value in {
            'start_from_txp': applied_order['start_id'] is None and not applied_order.get('gps'),
            'temporary_start_id': applied_order['start_id'],
            'return_to_txp': applied_order['end_id'] is None,
            'temporary_end_id': applied_order['end_id'],
            'route_alternative_start': 'Use my current location' if applied_order.get('gps') else 'Start from a delivery stop',
        }.items():
            if key not in st.session_state:
                st.session_state[key] = value

    depot_raw = get_setting('depot_json')
    depot = json.loads(depot_raw) if depot_raw else None

    editor_start_id = (None if st.session_state.get('start_from_txp', True) or
                       st.session_state.get('route_alternative_start') == 'Use my current location'
                       else st.session_state.get('temporary_start_id'))
    editor_end_id = (None if st.session_state.get('return_to_txp', True)
                     else st.session_state.get('temporary_end_id'))
    editor_ids = [i for i in ids if i not in (editor_start_id, editor_end_id)]
    with st.container(key='planner_visible_stops', gap=None):
        for label, endpoint_id in [('Start', editor_start_id), ('Finish', editor_end_id)]:
            if endpoint_id in ids:
                st.caption(f"{label}: {by_id[endpoint_id]['name']} (set in Optimise)")
        if not editor_ids:
            st.info('No deliveries yet. Search for an outlet above to add your first stop.')
        show_stop_details = st.session_state.get('show_route_stop_details', False)
        for pos, loc in enumerate((by_id[i] for i in editor_ids), start=1):
            locality = location_locality(loc)
            name = loc['name']
            address = str(loc.get('address') or '').strip()
            if show_stop_details:
                detail = f"{address or 'No address'} · {loc.get('service_minutes', 5)} min"
            elif loc.get('is_home'):
                detail = address or locality
            else:
                detail = locality if locality and not name.casefold().endswith(locality.casefold()) else ''
            st.write(f"**{pos}. {name}**" + (f" · {detail}" if detail else ""))
    show_editor = bool(editor_ids and st.session_state.get('keep_stop_editor_open', False))
    with st.container(key='planner_action_pair'):
        edit_column, optimise_column = st.columns(2, gap='small')
        edit_column.button('Close editor' if show_editor else 'Edit stops',
                           on_click=_toggle_stop_editor, key='r96_open_stop_editor',
                           disabled=not editor_ids, width='stretch')
        optimise_column.button('Hide options' if show_optimisation else 'Optimise',
                               on_click=_toggle_optimisation, key='r96_open_optimisation',
                               width='stretch')
    endpoint_panel = st.container() if show_optimisation else None
    if show_editor:
        def update_stop_details():
            st.session_state.show_route_stop_details = st.session_state.route_stop_details_checkbox

        st.checkbox('Show stop details', key='route_stop_details_checkbox',
                    value=show_stop_details, on_change=update_stop_details)
        if applied_order:
            st.caption('Use Move up or Move down to change the order before opening Google Maps.')
        if editor_ids:
            if st.session_state.get('stop_action_notice'):
                st.warning(st.session_state.pop('stop_action_notice'))
            # A form keeps selections on the phone without rerunning and
            # collapsing the section until the user applies the action.
            with st.form('edit_stop_action_form'):
                selected_stop = st.selectbox(
                    'Choose a stop to change', editor_ids, index=None,
                    format_func=lambda stop_id: by_id[stop_id]['name'],
                    key='compact_selected_stop', placeholder='Type an outlet name',
                )
                stop_action = st.radio(
                    'Stop action', ['Move up', 'Move down', 'Remove from route'],
                    horizontal=True, key='compact_stop_action',
                )
                apply_stop_action = st.form_submit_button('Apply stop action')
            if apply_stop_action:
                keep_edit_section_open()
                expected = st.session_state.get('compact_rendered_route')
                try:
                    if expected != planner_route_snapshot:
                        raise ValueError('The route changed in another tab. Review the current stops and try again.')
                    if selected_stop not in editor_ids:
                        raise ValueError('Choose a stop before applying an action.')
                    selected_position = editor_ids.index(selected_stop)
                    if ((stop_action == 'Move up' and selected_position == 0) or
                            (stop_action == 'Move down' and selected_position == len(editor_ids) - 1)):
                        raise ValueError('That stop cannot move any further in that direction.')
                    updated = list(expected[1])
                    position = updated.index(selected_stop)
                    if stop_action == 'Remove from route':
                        updated.remove(selected_stop)
                    else:
                        target = updated.index(editor_ids[selected_position + (-1 if stop_action == 'Move up' else 1)])
                        updated[position], updated[target] = updated[target], updated[position]
                    if applied_order and stop_action != 'Remove from route':
                        apply_manual_order(expected, updated, applied_order)
                    else:
                        set_active_ids(updated, expected=expected)
                except (ValueError, sqlite3.Error) as exc:
                    st.session_state.stop_action_notice = str(exc)
                st.rerun()
            st.session_state.compact_rendered_route = planner_route_snapshot
        st.caption('Removing a stop leaves the saved outlet in your database.')
    manual_order = bool((applied_order or {}).get('manual'))
    if manual_order:
        st.info('Google Maps will use your edited order. Previous arrival estimates no longer apply.')
        manual_start_id = applied_order['start_id']
        manual_end_id = applied_order['end_id']
        if applied_order.get('gps'):
            # The first URL omits the origin so Maps uses the phone's location.
            # Supply a non-GPS point just to build that URL; it is not sent.
            point = by_id[ids[0]]
            origin = {**point, 'name': 'Current location', '_gps_origin': True}
        else:
            origin = by_id.get(manual_start_id) if manual_start_id is not None else depot
        finish = by_id.get(manual_end_id) if manual_end_id is not None else depot
        ordered = [by_id[i] for i in ids if i not in (manual_start_id, manual_end_id)]
        if origin and finish:
            with route_start_actions:
                render_route_maps_links([origin, *ordered, finish], 'edited')
        else:
            st.warning('The start or finish is unavailable. Use the individual stop links.')
        with st.expander('Navigate to each edited stop'):
            for i, stop in enumerate(ordered, start=1):
                st.link_button(f"{i}. {stop['name']}", navigate_to_stop_url(stop))
            if finish:
                st.link_button(f"Finish: {finish['name']}", navigate_to_stop_url(finish))
    if show_optimisation:
        with endpoint_panel:
            st.subheader('Where do you start and finish?')
            with st.container(key='planner_endpoint_pair', gap='small'):
                start_column, return_column = st.columns(2, gap='small')
                if 'start_from_txp' in st.session_state:
                    start_from_txp = start_column.checkbox('Start at TXP', key='start_from_txp')
                else:
                    start_from_txp = start_column.checkbox('Start at TXP', value=True, key='start_from_txp')
                if 'return_to_txp' in st.session_state:
                    return_to_txp = return_column.checkbox('Return to TXP', key='return_to_txp')
                else:
                    return_to_txp = return_column.checkbox('Return to TXP', value=True, key='return_to_txp')
            temporary_start = current_start = None
            use_current_start = False
            if not start_from_txp:
                start_choice = st.radio(
                    'Starting point', ['Start from a delivery stop', 'Use my current location'],
                    key='route_alternative_start',
                )
                use_current_start = start_choice == 'Use my current location'
                if use_current_start:
                    from current_location import capture_current_location
                    reading = capture_current_location(key='route_current_location')
                    if reading:
                        if reading['status'] == 'success':
                            st.session_state.route_gps_start = reading
                        else:
                            st.session_state.pop('route_gps_start', None)
                            st.warning(reading['message'])
                    position = st.session_state.get('route_gps_start')
                    if position and time.time() * 1000 - position['timestamp'] <= 300_000:
                        current_start = {'id': 'TXP', 'name': 'Current location',
                                         'latitude': position['latitude'], 'longitude': position['longitude'],
                                         'service_minutes': 0, 'weekly_hours': '{}'}
                        st.caption(f"Location ready (estimated accuracy: {position['accuracy']:.0f} m). All delivery stops stay on the route.")
                    else:
                        st.info('Tap the location button and allow access to use your current position.')
                else:
                    if st.session_state.get('temporary_start_id') not in ids:
                        st.session_state['temporary_start_id'] = None
                    start_id = st.selectbox(
                        'Choose the temporary start stop', [None] + ids,
                        format_func=lambda value: ('Select a start stop' if value is None else
                                                   f"{by_id[value]['name']} · {by_id[value].get('address') or 'No address'}"),
                        key='temporary_start_id',
                    )
                    if start_id is None or start_id not in ids:
                        st.info('Choose a stop on the current route as the temporary start stop.')
                    else:
                        temporary_start = by_id[start_id]
                        st.caption('You start here after delivery; no unloading time or opening hours are applied at the start.')
            temporary_end = None
            if not return_to_txp:
                if st.session_state.get('temporary_end_id') not in ids:
                    st.session_state['temporary_end_id'] = None
                end_id = st.selectbox(
                    'Choose the temporary end stop',
                    [None] + ids,
                    format_func=lambda value: ('Select an end stop' if value is None else
                                               f"{by_id[value]['name']} · {by_id[value].get('address') or 'No address'}"),
                    key='temporary_end_id',
                )
                if end_id is None or end_id not in ids:
                    st.info('Choose a stop on the current route as the temporary end stop.')
                else:
                    temporary_end = by_id[end_id]
            rule_key = 'optimizer_required_prefix'
            if rule_key not in st.session_state:
                old_rule = st.session_state.get('optimizer_first_stop_id')
                if old_rule is not None:
                    st.session_state[rule_key] = [old_rule]
            valid_rules = set(ids)
            if temporary_start is not None:
                valid_rules.discard(temporary_start['id'])
            if temporary_end and not return_to_txp:
                valid_rules.discard(temporary_end['id'])
            prefix = list(dict.fromkeys(i for i in st.session_state.get(rule_key, []) if i in valid_rules))
            st.session_state[rule_key] = prefix
            with st.expander('Extra optimiser rules', expanded=bool(prefix)):
                st.caption('Add the deliveries you need to visit first after your chosen start. '
                           'The optimiser will arrange the remaining stops.')
                for position, stop_id in enumerate(prefix, 1):
                    label, action = st.columns([3, 1], gap='small')
                    label.write(f"{position}. {by_id[stop_id]['name']}")
                    if action.button('Remove', key=f'prefix_rule_remove_{stop_id}'):
                        st.session_state[rule_key] = [i for i in prefix if i != stop_id]
                        _persist_draft_options(_route_options())
                        st.rerun()
                choices = [i for i in ids if i in valid_rules and i not in prefix]
                if choices:
                    chosen = st.selectbox('Next required stop', [None, *choices],
                                          format_func=lambda i: (by_id[i]['name'] + ' \u00b7 ' + (location_locality(by_id[i]) or by_id[i].get('address') or 'No location saved')) if i is not None else 'Choose a stop',
                                          key='r96_prefix_next')
                    if st.button('Add new rule', key='r96_prefix_add', disabled=chosen not in choices):
                        st.session_state[rule_key] = [*prefix, chosen]
                        _persist_draft_options(_route_options())
                        st.rerun()
                elif prefix:
                    st.caption('All available delivery stops are already in the required order.')
            required_prefix_ids = tuple(prefix)
            routing_stop_count = (len(route_locations) - int(bool(temporary_start)) +
                                  int(bool(temporary_start and temporary_end and
                                           temporary_start['id'] == temporary_end['id'] and not return_to_txp)))
            remaining_delivery_count = len(route_locations) - int(bool(temporary_start))
            if temporary_start and remaining_delivery_count == 0:
                st.info('Add another delivery stop after your chosen starting point.')

        preview_at = malta_now()
        scheduled = st.session_state.get('r96_schedule_departure', False)
        def _toggle_departure():
            st.session_state.r96_schedule_departure = not st.session_state.get('r96_schedule_departure', False)
        st.button('Use current time' if scheduled else 'Set future departure',
                  key='r96_toggle_departure', on_click=_toggle_departure)
        future_date = future_time = None
        departure_error = None
        if scheduled:
            proposed = (preview_at + timedelta(minutes=15)).replace(second=0, microsecond=0)
            cdate, ctime = st.columns(2)
            typed_date = cdate.text_input(
                'Departure date', value=(None if 'r96_departure_date_text' in st.session_state
                                         else proposed.strftime('%d/%m/%Y')),
                placeholder='DD/MM/YYYY', max_chars=10, live='180ms', key='r96_departure_date_text',
             autocomplete='off')
            typed_time = ctime.text_input(
                'Departure time (Malta)', value=proposed.strftime('%H:%M'),
                placeholder='HH:MM', max_chars=5, live='180ms', key='r96_departure_time_text',
             autocomplete='off')
            date_error = None
            try:
                if not re.fullmatch(r'\d{1,2}/\d{1,2}/\d{4}', typed_date.strip()):
                    raise ValueError()
                future_date = datetime.strptime(typed_date.strip(), '%d/%m/%Y').date()
            except ValueError:
                date_error = 'Enter a valid departure date as DD/MM/YYYY.'
            with cdate.popover('Pick date'):
                calendar_date = future_date or proposed.date()
                calendar_key = f'r96_departure_calendar_{calendar_date.isoformat()}'
                def _use_picked_date(key):
                    picked = st.session_state.get(key)
                    if picked is not None:
                        st.session_state.r96_departure_date_text = picked.strftime('%d/%m/%Y')
                st.date_input('Calendar departure date', value=calendar_date, format='DD/MM/YYYY',
                              key=calendar_key, on_change=_use_picked_date, args=(calendar_key,))
            try:
                if date_error:
                    raise ValueError(date_error)
                if not re.fullmatch(r'\d{1,2}:\d{2}', typed_time.strip()):
                    raise ValueError('Enter a valid departure time as HH:MM.')
                try:
                    future_time = datetime.strptime(typed_time.strip(), '%H:%M').time()
                except ValueError as exc:
                    raise ValueError('Enter a valid departure time as HH:MM.') from exc
                confirmed_departure = resolve_departure(preview_at, future_date, future_time)
                st.caption(confirmed_departure.strftime('Departure: %a %d %b %Y at %H:%M (Malta)'))
            except ValueError as exc:
                departure_error = str(exc)
        else:
            st.caption('Depart now: Routes uses Malta time when you click Calculate.')
        if ROUTES96_TRIAL:
            _persist_draft_options(_route_options())
        delivery_date = future_date or preview_at.date()
        signature_departure = future_time.strftime('%H:%M') if scheduled and future_time else 'now'
        max_hours = None
        standard_mode = 'Standard · 1 Google matrix request'
        traffic_mode = 'Traffic-aware · matrix + journey legs'
        compare_mode = 'Compare 2–4 traffic-aware orders'
        modes = [standard_mode, traffic_mode]
        if routing_stop_count <= 5:
            modes.append(compare_mode)
        if ROUTES96_TRIAL:
            modes = [standard_mode]
        selected_mode = st.selectbox(
            'Driving-time mode', modes, index=0, key='txp_driving_mode',
            help='Standard compares every small-route order using one consistent matrix. '
                 'Traffic-aware modes need additional potentially billable Google requests.',
        ) or standard_mode
        traffic = selected_mode != standard_mode
        compare_orders = selected_mode == compare_mode
        if traffic:
            st.warning('Traffic-aware mode uses extra potentially billable Google requests. '
                       'The result depends on the selected departure time and cannot '
                       'guarantee a global time-dependent optimum.')
        if routing_stop_count > 5:
            st.caption('Multiple traffic-aware candidates require five or fewer outlets.')
        # Explicitly opt into more candidates. Default remains the historical 2.
        candidate_count = 2
        if traffic and compare_orders and routing_stop_count <= 5:
            candidate_count = st.selectbox(
                'Traffic-aware candidate orders to compare', options=[2, 3, 4], index=0,
                help='For 3–4 candidates, include alternatives finishing at different outlets, such as Krypton-last. This is NOT global time-dependent optimisation.')
            st.warning(
                f'Up to {candidate_count * (routing_stop_count + 1)} individual Google '
                f'traffic-leg requests PLUS the initial matrix request. '
                'The actual number may be lower. Check the budget below before calculating.')
        def hours_unverified(loc, day):
            if loc.get('is_home'):
                return False
            try:
                raw = loc.get('weekly_hours') or '{}'
                schedule = json.loads(raw) if isinstance(raw, str) else raw
                if not isinstance(schedule, dict):
                    return True
                periods = schedule.get(day.strftime('%A'))
                return periods is None or periods == [] or periods == ''
            except (ValueError, TypeError, AttributeError):
                return True
        unverified_names = [loc['name'] for loc in route_locations
                            if (not temporary_start or loc['id'] != temporary_start['id'])
                            and hours_unverified(loc, delivery_date)]
        if unverified_names:
            st.caption('Missing opening hours: treated as open all day for planning. Hours remain unverified for ' + ', '.join(unverified_names) + '.')
        # Disabled Streamlit widgets can retain a previous value on some reruns.
        # Derive an unequivocal effective mode for signatures, budgets and execution.
        compare_enabled = bool(traffic and compare_orders and routing_stop_count <= 5)
        estimate = estimate_requests(routing_stop_count, traffic, compare_enabled,
                                     candidate_count=candidate_count)
        matrix_elements = estimate_matrix_elements(routing_stop_count,
                                                   distinct_end=bool((temporary_start or current_start) and return_to_txp))
        total_word = 'request' if estimate['total_requests'] == 1 else 'requests'
        leg_word = 'request' if estimate['leg_requests'] == 1 else 'requests'
        st.markdown(
            f'**Google Routes budget: up to {estimate["total_requests"]} HTTP {total_word}** '
            f'({estimate["matrix_requests"]} batched matrix request + '
            f'{estimate["leg_requests"]} traffic leg {leg_word}).'
        )
        st.markdown(
            f'**Matrix elements: {matrix_elements}** '
            f'({"current location" if use_current_start else "chosen start" if temporary_start else "TXP"} and {routing_stop_count} route stop(s)'
            f'{", plus TXP finish" if (temporary_start or current_start) and return_to_txp else ""}).'
        )
        st.caption(
            'Upper bounds, not a price quote. Google bills by applicable SKU and '
            'elements. Google Places searches are separate. No request is made '
            'until you explicitly calculate.'
        )
        if matrix_elements > MAX_MATRIX_ELEMENTS:
            st.error(f'This route exceeds the Google matrix limit of '
                     f'{MAX_MATRIX_ELEMENTS} elements. Split the route before calculating.')

        # The import marker is display/navigation metadata; omit it so existing
        # calculation fingerprints still prevent accidental repeat charges.
        # Applying a result changes display order, not the inputs that generated
        # its journal entry. Reuse the pre-sort input order for this revision.
        signature_ids = (applied_order['source_ids'] if applied_order else ids)
        fingerprint_locations = [routing_fingerprint_location(by_id[i]) for i in signature_ids
                                 if i in by_id]
        fingerprint_finish = (routing_fingerprint_location(temporary_end)
                              if temporary_end else None)
        signature = calculation_signature(
            signature_ids, delivery_date, signature_departure, max_hours, traffic, compare_enabled,
            fingerprint_locations, depot, candidate_count=candidate_count,
            temporary_end=(None if return_to_txp else
                           {'location': fingerprint_finish} if fingerprint_finish else {'pending': True}),
            temporary_start=(None if start_from_txp else
                             {'location': routing_fingerprint_location(temporary_start or current_start)} if (temporary_start or current_start) else {'pending': True}),
            required_prefix_ids=required_prefix_ids,
        )
        if route_draft_slot == 2:
            signature = hashlib.sha256(f'draft2:{signature}'.encode('ascii')).hexdigest()
        journal = None
        latest = None
        saved = None
        try:
            journal = CalculationJournal()
            latest = journal.latest(signature)
            saved = journal.last_success(signature)
        except (sqlite3.Error, OSError, ValueError) as exc:
            st.error('The separate calculation journal is unavailable. '
                     'To prevent accidental Google charges, calculation is disabled. '
                     f'Details: {exc}')

        with st.expander('Save this route', expanded=False):
            if use_current_start:
                st.caption('Your GPS position is not saved. Choose it again when you reopen the route.')
            if (applied_order or {}).get('manual'):
                st.caption('Saves your edited stop order. Travel times are not saved here.')
            elif saved is not None:
                st.caption('Saves the last calculated stop order and finish. Travel times are not saved here.')
            else:
                st.caption('No calculated order for these settings yet. This will save the current stop order.')
            with st.form('save_named_route_form'):
                route_to_save = st.text_input('Route name', key='saved_route_name_input', autocomplete='off')
                save_named = st.form_submit_button('Save route')
            if save_named:
                st.session_state.pop('trial_route_replace', None)
                try:
                    order, was_optimised = route_order(ids, None if (applied_order or {}).get('manual') else saved)
                    if not start_from_txp and not use_current_start and temporary_start is None:
                        raise ValueError('Choose a temporary start stop before saving this route.')
                    name = route_to_save.strip()
                    end_id = None if return_to_txp else (temporary_end or {}).get('id')
                    start_id = (temporary_start or {}).get('id')
                    existing = None
                    if ROUTES96_TRIAL and 0 < len(name) <= 100:
                        from trial_saved_replace import lookup_saved_route
                        existing = lookup_saved_route(name)
                    detail = 'last calculated order' if was_optimised else 'current stop order'
                    if existing is not None:
                        st.session_state.trial_route_replace = (signature, existing, order, return_to_txp, end_id, start_id, detail)
                    else:
                        save_route(name, order, return_to_txp, end_id, start_id)
                        st.session_state.save_notice = f"Saved '{name}' with its {detail}."
                        st.rerun()
                except (ValueError, sqlite3.Error, OSError) as exc:
                    st.error(f'Could not save route: {exc}')
            pending_replace = st.session_state.get('trial_route_replace') if ROUTES96_TRIAL else None
            if pending_replace:
                sig, old, order, return_to_depot, end_id, start_id, detail = pending_replace
                if sig != signature:
                    st.session_state.pop('trial_route_replace', None)
                    st.info('The route changed. Tap Save route again to review the replacement.')
                else:
                    st.warning(f"Replace the saved route '{old['name']}' with its {detail}?")
                    yes, no = st.columns(2)
                    if yes.button('Replace saved route', key='trial_confirm_replace'):
                        st.session_state.pop('trial_route_replace', None)
                        try:
                            from trial_saved_replace import replace_saved_route
                            replace_saved_route(old, order, return_to_depot, end_id, start_id)
                            st.session_state.save_notice = f"Replaced '{old['name']}' with its {detail}."
                            st.rerun()
                        except (ValueError, sqlite3.Error, OSError) as exc:
                            st.error(f'Could not replace route: {exc}')
                    if no.button('Cancel replacement', key='trial_cancel_replace'):
                        st.session_state.pop('trial_route_replace', None)
                        st.rerun()

        already_attempted = latest is not None
        active_attempt = bool(latest and latest['state'] == 'in_progress')
        retry_key = f'allow_route_repeat_{signature}_{latest["id"] if latest else "new"}'
        authorised_repeat = st.checkbox(
            'I authorise another calculation for these exact inputs '
            '(Google may charge again)',
            key=retry_key, disabled=not already_attempted or active_attempt,
        )
        if active_attempt:
            st.warning('This exact calculation was already started and may have '
                       'contacted Google. No second calculation is permitted while '
                       'it is marked in progress.')
            if journal is not None and journal.is_stale(latest):
                acknowledgement = st.checkbox(
                    'I confirm the earlier calculation is no longer running',
                    key=f'ack_abandoned_{latest["id"]}',
                )
                if st.button('Mark abandoned calculation as interrupted',
                             disabled=not acknowledgement):
                    try:
                        journal.interrupt_if_stale(latest['id'])
                        st.rerun()
                    except (GuardBlocked, sqlite3.Error, OSError) as exc:
                        st.error(f'Cannot release the abandoned attempt: {exc}')
            else:
                st.caption(f'If this calculation was interrupted, a manual recovery '
                           f'option appears after {RECOVERY_MINUTES} minutes. '
                           'Do not release an attempt while another calculation is running.')
        elif already_attempted and not authorised_repeat:
            state = latest['state']
            requests_started = latest['matrix_count'] + latest['leg_count']
            if state == 'succeeded':
                st.info('This exact calculation has already succeeded. Saved '
                        'results are shown below without making a new Google request.')
            else:
                st.warning(f'The most recent attempt for these inputs ended as '
                           f'**{state}** after recording up to '
                           f'**{requests_started} Google request attempts**. '
                           'An error does not guarantee a request was free. '
                           'A new attempt needs explicit permission.')

        if traffic and not scheduled:
            st.info('Choose a future departure for traffic-aware estimates.')
        if departure_error:
            st.warning(departure_error)
        review_quota = driver_review_budget.remaining()
        review_can_calculate = (review_quota is None or
            (review_quota['matrix'] > 0 and not traffic and
             matrix_elements <= driver_review_budget.MAX_REVIEW_ELEMENTS))
        if review_quota is not None:
            st.caption(f"Driver test: {review_quota['matrix']} of 1 standard optimisations left (at most 25 elements).")
            if traffic:
                st.info('Choose Standard optimisation for the driver test.')
        route_points = [*route_locations]
        if depot and (start_from_txp or return_to_txp):
            route_points.append(depot)
        if current_start is not None:
            route_points.append(current_start)
        missing_pins = list(dict.fromkeys(point.get('name') or 'Unnamed location'
                                         for point in route_points if not has_routing_location(point)))
        if missing_pins:
            st.warning('Missing a usable map location: ' + ', '.join(missing_pins) +
                       '. Verify it in Outlet Manager or remove it from this route before calculating. '
                       'Your route has not been changed.')
        can_calculate = bool(
            not missing_pins and
            review_can_calculate and not departure_error and (not traffic or scheduled) and journal is not None and (depot or (not start_from_txp and not return_to_txp)) and route_locations and remaining_delivery_count > 0 and
            (start_from_txp or temporary_start is not None or current_start is not None) and
            (return_to_txp or temporary_end is not None) and
            matrix_elements <= MAX_MATRIX_ELEMENTS and not active_attempt and
            (not already_attempted or authorised_repeat)
        )
        if ROUTES96_TRIAL and not can_calculate and not active_attempt and not already_attempted:
            if not depot and (start_from_txp or return_to_txp):
                st.info('Choose a custom start and finish above, or set up TXP in Settings.')
            elif not start_from_txp and not use_current_start and temporary_start is None:
                st.info('Choose your start stop above.')
            elif not return_to_txp and temporary_end is None:
                st.info('Choose your final stop above.')
        if st.button('Calculate optimised route', type='primary', disabled=not can_calculate):
            attempt_id = None
            completed = False
            failure_class = 'CalculationInterrupted'
            try:
                # Validate everything possible *before* reserving or contacting Google.
                departure_at = resolve_departure(malta_now(), future_date, future_time)
                departure = departure_at.strftime('%H:%M')
                if departure_at.date() != delivery_date:
                    raise ValueError('The day changed. Press Calculate again to use today.')
                depot_stop = {} if not (start_from_txp or return_to_txp) else {
                    'id': 'TXP', 'name': depot['name'],
                    'address': depot['address'], 'latitude': depot['latitude'],
                    'longitude': depot['longitude'], 'service_minutes': 0,
                    'weekly_hours': '{}',
                }
                stops = make_stops(depot_stop, [by_id[i] for i in signature_ids if i in by_id],
                                   None if return_to_txp else temporary_end,
                                   None if start_from_txp else temporary_start)
                delivery_indices = {stop.get('id'): index for index, stop in enumerate(stops[1:-1], 1)}
                if any(i not in delivery_indices for i in required_prefix_ids):
                    raise ValueError('A required early stop is no longer a delivery on this route.')
                prefix_stop_indices = tuple(delivery_indices[i] for i in required_prefix_ids)
                if current_start is not None:
                    stops[0] = dict(current_start)
                    if not return_to_txp:
                        stops[-1] = {**current_start, '_temporary_finish_marker': True}
                for stop in stops:
                    if not has_routing_location(stop):
                        raise ValueError(f'Invalid coordinates for {stop.get("name", "location")}.')
                unique_stops = stops[:-1] if (not temporary_start or not return_to_txp) else stops
                place_only_count = sum(stop.get('latitude') is None and stop.get('longitude') is None
                                       and bool(stop.get('place_id')) for stop in unique_stops)
                if place_only_count * 2 > 50:
                    raise ValueError('Too many saved Google places in this route. Split the route before calculating.')
                if matrix_elements > MAX_MATRIX_ELEMENTS:
                    raise ValueError('Route exceeds the Google matrix element limit.')
                if traffic and departure_at <= datetime.now(ZoneInfo('Europe/Malta')):
                    raise ValueError('Traffic-aware estimates require a future departure date and time.')
                windows = windows_for_date(stops, delivery_date)
                for node, periods in windows.items():
                    if not periods:
                        raise OptimisationError(
                            f'{stops[node]["name"]} is closed on the selected delivery date.'
                        )
                if not ROUTES96_TRIAL and not os.getenv('GOOGLE_MAPS_API_KEY', '').strip():
                    raise MapsError('GOOGLE_MAPS_API_KEY is not available in this Codespace.')

                # This is a second, atomic duplicate check against all Streamlit
                # sessions. It runs before the first possible Google call.
                attempt_id = journal.begin(signature, estimate,
                                           allow_repeat=bool(authorised_repeat))
                comparison_info = None
                with st.spinner('Requesting driving times and optimising…'):
                    journal.note_request(attempt_id, 'matrix')
                    if ROUTES96_TRIAL:
                        from integrated_matrix import trial_route_matrix
                        calculate_matrix = trial_route_matrix
                    else:
                        calculate_matrix = route_matrix
                    matrix = calculate_matrix(
                        stops, traffic=traffic,
                        departure_at=departure_at if traffic else None,
                    )
                    if temporary_end and not return_to_txp:
                        matrix = constrain_finish(stops, matrix, temporary_end['id'])
                    result = optimise(stops, matrix, departure, max_hours, windows,
                                      prefix_stop_indices=prefix_stop_indices)
                    # Keep the detailed alternative-route report in the current
                    # Streamlit session only, NOT in the durable request journal.
                    # It scores all feasible stop permutations with the SAME
                    # matrix; this has no additional API usage.
                    report = None
                    if routing_stop_count <= 7:
                        report = snapshot_report(stops, matrix, departure,
                                                 max_hours, windows, top_count=5,
                                                 prefix_stop_indices=prefix_stop_indices)

                    def charged_traffic_leg(origin, destination, when):
                        if destination.get('_temporary_finish_marker'):
                            return 0
                        journal.note_request(attempt_id, 'leg')
                        return traffic_leg_minutes(origin, destination, when)

                    if traffic:
                        if compare_enabled:
                            result, comparison_info = compare_traffic_candidates(
                                stops, matrix, delivery_date, departure, windows,
                                charged_traffic_leg, max_hours=max_hours,
                                max_requests=estimate['leg_requests'],
                                candidate_count=candidate_count,
                                prefix_stop_indices=prefix_stop_indices,
                            )
                        else:
                            ordered_windows = windows_for_date(result, delivery_date)
                            result = validate_traffic_route(
                                result, delivery_date, departure, ordered_windows,
                                charged_traffic_leg, max_hours,
                            )
                    else:
                        # For larger routes the OR-Tools fallback may not provide a
                        # separate drive-time breakdown. Preserve its existing logic.
                        if any('drive_minutes' not in item for item in result):
                            for k, item in enumerate(result):
                                prev = next((i for i, stop in enumerate(stops)
                                             if stop['id'] == result[k-1]['id']), 0) if k else 0
                                dest = next((i for i, stop in enumerate(stops)
                                             if stop['id'] == item['id']), 0)
                                item['drive_minutes'] = 0 if k == 0 else matrix[prev][dest]
                                item['service_minutes'] = (0 if k in (0, len(result)-1)
                                    else int(item.get('service_minutes') or 5))
                                item['wait_minutes'] = None

                    # The last internal node is virtual for temporary finishes.
                    # Do not show or navigate to a fictitious return to TXP.
                    if temporary_end and not return_to_txp:
                        if not result[-1].get('_temporary_finish_marker'):
                            raise OptimisationError('Temporary finish validation failed.')
                        result = result[:-1]
                        if report:
                            for entry in report.get('top_routes', []) + report.get('best_by_last', []):
                                entry['order'] = entry['order'][:-1]
                                entry['order_ids'] = entry['order_ids'][:-1]
                        if comparison_info:
                            for entry in comparison_info.get('comparisons', []):
                                entry['order'] = entry['order'][:-1]

                    if temporary_start:
                        if not result[0].get('_temporary_start_marker'):
                            raise OptimisationError('Temporary start validation failed.')
                        result[0] = {key: value for key, value in result[0].items()
                                     if key not in ('_temporary_start_marker', '_start_delivery_id')}
                        result[0]['id'] = temporary_start['id']
                        if report:
                            for entry in report.get('top_routes', []) + report.get('best_by_last', []):
                                entry['order_ids'][0] = str(temporary_start['id'])

                # Contact numbers belong in the saved locations database, not the
                # separate request journal containing optimisation results.
                result = [{key: value for key, value in stop.items() if key != 'phone'}
                          for stop in result]
                if current_start is not None:
                    for field in ('latitude', 'longitude'):
                        result[0].pop(field, None)
                    result[0]['_gps_origin'] = True
                payload = {
                    'route': result, 'traffic': bool(traffic),
                    'departure_at': departure_at.isoformat(),
                    'unverified_names': unverified_names,
                    'comparison_info': comparison_info,
                    'returns_to_txp': bool(return_to_txp),
                    'start_stop_id': (temporary_start or {}).get('id'),
                }
                journal.succeed(attempt_id, payload)
                if report is not None:
                    st.session_state[f'snapshot_report_{signature}'] = report
                completed = True
                saved = {'payload': payload}
                if ROUTES96_TRIAL:
                    try:
                        apply_calculated_order(planner_route_snapshot, saved,
                                               start_id=(temporary_start or {}).get('id'),
                                               end_id=(temporary_end or {}).get('id'), gps=use_current_start)
                    except (ValueError, sqlite3.Error, OSError) as exc:
                        st.warning(f'Calculation saved; the delivery list was not changed. {exc}')
                    else:
                        st.session_state.optimised_order_saved = True
                        st.session_state.keep_stop_editor_open = True
                        st.rerun()
                if unverified_names:
                    st.success('Route optimised. Stops without opening hours were treated as open all day.')
                else:
                    st.success('Route calculated and validated.' if traffic else 'Route optimised.')
            except (ValueError, MapsError, OptimisationError, GuardBlocked,
                    RequestBudgetExceeded, sqlite3.Error, OSError) as exc:
                failure_class = type(exc).__name__
                st.error(str(exc))
            except Exception as exc:
                failure_class = type(exc).__name__
                st.error(f'Unexpected calculation error ({failure_class}). '
                         'The attempt will be retained to prevent a silent retry.')
            finally:
                if attempt_id is not None and not completed:
                    # Record even uncertain failures. Do not store provider error
                    # strings or secrets in the durable journal.
                    try:
                        journal.fail(attempt_id, failure_class)
                    except (sqlite3.Error, OSError):
                        st.error('Could not record the failure. The attempt remains '
                                 'blocked until its journal state can be inspected.')

        # Render only a successful result for the CURRENT input signature. The
        # journal also restores results after a browser refresh without new charges.
        if saved is not None:
            payload = saved['payload']
            result = payload['route']
            if ROUTES96_TRIAL:
                chosen_start = (temporary_start or {}).get('id')
                chosen_end = (temporary_end or {}).get('id')
                visible_result_ids = [stop.get('id') for stop in result[1:-1]]
                current_delivery_ids = [i for i in ids if i not in (chosen_start, chosen_end)]
                if visible_result_ids != current_delivery_ids and st.button(
                        'Apply calculated order to delivery stops', key='apply_cached_delivery_order'):
                    try:
                        apply_calculated_order(planner_route_snapshot, saved,
                                               start_id=chosen_start, end_id=chosen_end, gps=use_current_start)
                    except (ValueError, sqlite3.Error, OSError) as exc:
                        st.warning(f'The delivery list was not changed. {exc}')
                    else:
                        st.session_state.optimised_order_saved = True
                        st.session_state.keep_stop_editor_open = True
                        st.rerun()
        if saved is not None and not manual_order:
            unverified_result = payload.get('unverified_names', [])
            comparison_info = payload.get('comparison_info')
            result_returns_to_txp = payload.get('returns_to_txp', True)
            # Mobile-first result: names and arrival times without a wide table.
            # Stored route data is used directly, no new provider request.
            rows = []
            for ix, stop in enumerate(result):
                clock = escape(str(stop.get('arrival_exact') or stop.get('arrival') or ''))
                label = escape(str(stop.get('name') or 'Unnamed stop'))
                rows.append('<div class="txp-quick-stop">'
                            f'<span class="txp-quick-time">{clock[:5]}</span>'
                            f'<span class="txp-quick-name">{ix + 1}. {label}</span>'
                            '</div>')
            st.markdown('<div class="txp-quick-route">' + ''.join(rows) + '</div>',
                        unsafe_allow_html=True)
            with route_start_actions:
                render_route_maps_links(result, 'optimised')
            map_stops = [dict(stop) for stop in result]
            if map_stops and map_stops[0].get('_gps_origin'):
                gps = st.session_state.get('route_gps_start')
                if gps and time.time() * 1000 - gps.get('timestamp', 0) <= 300_000:
                    map_stops[0]['latitude'] = gps['latitude']
                    map_stops[0]['longitude'] = gps['longitude']
            embed_key = os.getenv('ROUTES_MAPS_EMBED_KEY', '').strip()
            map_url = embedded_directions_url(map_stops, embed_key)
            if embed_key:
                with st.expander('Preview the route map', expanded=False):
                    if map_url:
                        st.iframe(map_url, height=440, alt='Google Maps with the optimised route highlighted')
                    else:
                        st.caption('Google Maps cannot preview this route. Use the full-route or individual navigation links.')
            if len(result) - 2 > 3:
                st.caption('Important for iPhone: Google Maps URLs support at most '
                           'three intermediate stops in some mobile browsers. '
                           'If a stop is omitted, use the individual navigation links below.')
            with st.expander('Navigate to each stop (iPhone-safe)', expanded=False):
                st.caption('Tap each stop when ready. Google Maps starts directions '
                           'from your current GPS location. No billable API request.')
                for ix, stop in enumerate(result[1:], start=1):
                    title = ('Return to depot' if result_returns_to_txp and ix == len(result) - 1
                             else f'{ix}. {stop["name"]}')
                    st.link_button(title, navigate_to_stop_url(stop),
                                   use_container_width=True)
            if unverified_result:
                st.warning('PROVISIONAL: opening hours not verified for '
                           + ', '.join(unverified_result) + '.')
            if comparison_info is not None:
                st.info(f'Compared {comparison_info["candidates_checked"]} '
                        f'traffic-dependent candidate orders using '
                        f'{comparison_info["google_leg_requests"]} individual '
                        'Google leg queries. Not a global optimum.')
                st.subheader('Traffic comparison results')
                for index, candidate in enumerate(comparison_info['comparisons']):
                    status = ('Selected' if index == comparison_info['winner_index']
                              else 'Candidate')
                    path = ' → '.join(candidate['order'])
                    if candidate['feasible']:
                        st.write(f'**{status} {index + 1}:** {path} | '
                                 f'Finish {candidate["return_time"]} | '
                                 f'{candidate["duration_minutes"]:.3f} min total | '
                                 f'{candidate["driving_minutes"]:.3f} min driving')
                    else:
                        st.write(f'**Candidate {index + 1}:** {path} | '
                                 'Not validated / infeasible')
                saving = comparison_info['minutes_saved_vs_first']
                if saving is None:
                    st.warning('First candidate was not validated; minutes saved '
                               'cannot be calculated.')
                else:
                    st.success(f'Time saved versus first candidate: {saving:.3f} min.')

            # A complete comparison using the ONE already-purchased snapshot
            # matrix. It is intentionally session-only: never persist raw matrix.
            report = st.session_state.get(f'snapshot_report_{signature}')
            if report is not None:
                with st.expander('Why this route won: same-matrix comparison', expanded=False):
                    st.caption(
                        f'Compared {report["evaluated_orders"]} feasible stop orders '
                        'using one consistent Google matrix, full sub-minute '
                        'driving precision, opening hours and unloading. '
                        'Traffic-dependent results may differ at actual journey times.')
                    st.write('**Five fastest feasible orders (snapshot)**')
                    for i, item in enumerate(report['top_routes']):
                        st.write(f'{i + 1}. {" → ".join(item["order"])} | '
                                 f'{item["duration_minutes"]:.3f} min elapsed | '
                                 f'{item["driving_minutes"]:.3f} min driving')
                    st.write('**Best feasible route for each possible LAST outlet**')
                    for item in report['best_by_last']:
                        st.write(f'Last: **{item["last_outlet"]}** | '
                                 f'{" → ".join(item["order"])} | '
                                 f'{item["duration_minutes"]:.3f} min elapsed')
                    st.caption('Matrix digest: ' + (report['matrix_digest'] or 'unavailable') +
                               '. Raw matrix is not saved to the request journal.')
                    st.caption('This detailed comparison stays in the current session; '
                               'it is not written to the request journal or exported.')
            else:
                st.caption('Detailed matrix comparison is available in the original '
                           'calculation session only. Opening the saved result does '
                           'not make another billable Google request.')

            with st.expander('Detailed timing table', expanded=False):
                st.dataframe([{
                    'Stop': i + 1, 'Location': stop['name'],
                    'Arrival': stop['arrival'], 'Departure': stop['departure'],
                    'Arrival exact': stop.get('arrival_exact', ''),
                    'Departure exact': stop.get('departure_exact', ''),
                    'Drive (min)': stop.get('drive_minutes', ''),
                    'Wait (min)': (stop.get('wait_minutes') if stop.get('wait_minutes')
                                   is not None else '—'),
                    'Unload (min)': stop.get('service_minutes', ''),
                    'Address': stop.get('address', ''),
                } for i, stop in enumerate(result)], use_container_width=True,
                             hide_index=True)
            if not payload.get('traffic', False):
                st.caption('Traffic-unaware Google driving times (not live traffic). '
                           'Seconds retained while optimising; display values '
                           'are rounded. Opening-hours waiting is reported for '
                           'up to 7 outlets.')
            st.caption('Google Maps • Travel-time data provided by Google Maps Platform '
                       'Routes API. Routes may differ with traffic and departure time.')
            out = io.StringIO()
            fields = ['Stop', 'Location', 'Arrival', 'Departure', 'Address',
                      'Opening hours status']
            writer = csv.DictWriter(out, fieldnames=fields)
            writer.writeheader()
            for i, stop in enumerate(result):
                writer.writerow({
                    'Stop': i + 1, 'Location': stop['name'],
                    'Arrival': stop['arrival'], 'Departure': stop['departure'],
                    'Address': stop.get('address', ''),
                    'Opening hours status': ('Unverified - provisional'
                        if stop['name'] in unverified_result
                        else 'No missing hours flagged'),
                })
            st.download_button('Download route CSV', out.getvalue(),
                               'delivery_route.csv', 'text/csv')
def render_outlets():
    st.subheader(f'Outlet Manager ({len(locations)})')

    def reset_manager_add_fields():
        for key in list(st.session_state):
            if key.startswith(('residential_manager_', 'google_choice_manager_add_',
                               'google_choice_residential_manager_')) or key in {
                'manager_new_query', 'google_address_verified_manager_add',
                'google_address_verified_residential_manager',
            }:
                st.session_state.pop(key, None)

    def set_add_outlet_open(open_form):
        reset_manager_add_fields()
        st.session_state.pop('manager_add_kind', None)
        st.session_state.manager_add_outlet_open = open_form

    if not st.session_state.get('manager_add_outlet_open'):
        st.button('Add new outlet', key='manager_open_add', type='primary',
                  on_click=set_add_outlet_open, args=(True,))
    else:
        with st.container(key='manager_add_outlet', border=True):
            st.markdown('**Add new outlet**')
            st.caption('Verify the address, then save it to the database. Your current route stays unchanged.')
            st.button('Cancel', key='manager_cancel_add', on_click=set_add_outlet_open, args=(False,))
            kind = st.radio('Delivery type', ['Business', 'Residential'], horizontal=True,
                            key='manager_add_kind', on_change=reset_manager_add_fields)
            if kind == 'Residential':
                render_residential_entry('residential_manager', from_manager=True)
            else:
                new_query = st.text_input('Outlet name or full address', key='manager_new_query',
                                          placeholder='Include the locality', max_chars=180, autocomplete='off')
                render_google_search(new_query, locations, ids, source='manager_add', database_only=True)
    st.caption('Deleting an outlet here permanently removes its database record. To remove a delivery only, use Delete on Current Route.')
    if st.session_state.pop('clear_saved_outlet_search', False):
        st.session_state['saved_outlets_search'] = ''
    search = st.text_input('Search saved outlets', key='saved_outlets_search',
                           placeholder='Name, address or phone number', type='search', live='400ms',
                           on_change=saved_search_changed, autocomplete='off')
    query = search.strip().casefold()
    outlet_types = ('All', 'Retail', 'Personal')

    def cycle_outlet_type():
        current = st.session_state.get('saved_outlet_type', 'All')
        st.session_state.saved_outlet_type = outlet_types[(outlet_types.index(current) + 1) % len(outlet_types)]
        st.session_state.saved_search_result_limit = 15

    outlet_type = st.session_state.get('saved_outlet_type', 'All')
    st.button(f'Show: {outlet_type}', key='saved_outlet_cycle_type', on_click=cycle_outlet_type,
              help='Tap to cycle through All, Retail and Personal.')
    scoped = [loc for loc in locations if outlet_type == 'All'
              or bool(loc.get('is_home')) == (outlet_type == 'Personal')]
    visible_ids = {int(loc['id']) for loc in scoped}
    for key in ('editing_saved_outlet_id', 'saved_outlet_selected', 'review_missing_id'):
        selected = st.session_state.get(key)
        if selected is not None and selected not in visible_ids:
            st.session_state[key] = None

    letter = st.pills('Filter by first letter', ['All'] + list('ABCDEFGHIJKLMNOPQRSTUVWXYZ') + ['#'],
                      default='All', required=True, key='saved_outlet_letter', wrap=True)
    def initial(name):
        normalized = unicodedata.normalize('NFKD', str(name or '').strip().translate(str.maketrans({'Ħ':'H','ħ':'h'})))
        return normalized[0].upper() if normalized and normalized[0].isascii() and normalized[0].isalpha() else '#'
    matches = [loc for loc in scoped if (not query or matches_location(loc, query))
               and (letter == 'All' or initial(loc.get('name')) == letter)]
    def toggle_outlet_editor(outlet_id):
        st.session_state.pop('outlet_card_edit_id', None)
        previous = st.session_state.get('editing_saved_outlet_id')
        st.session_state.editing_saved_outlet_id = None if previous == outlet_id else outlet_id

    def render_outlet_permanent_delete(loc, *, source):
        outlet_id = int(loc['id'])
        key = f'{source}_{outlet_id}'
        confirmed = st.checkbox(f"Confirm permanent deletion of {loc['name']}", key=f'confirm_delete_{key}',
                                help='Removes this outlet from the database and current draft. The other draft and saved routes are protected.')
        if not st.button('Permanently delete outlet', key=f'delete_outlet_{key}', disabled=not confirmed):
            return
        try:
            with closing(sqlite3.connect(DB_PATH, timeout=15)) as db, db:
                db.row_factory = sqlite3.Row
                db.execute('BEGIN IMMEDIATE')
                saved_table = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='saved_routes'").fetchone()
                if saved_table:
                    in_saved = []
                    for route in db.execute('SELECT name, stop_ids FROM saved_routes ORDER BY name'):
                        stop_ids = json.loads(route['stop_ids'])
                        if not isinstance(stop_ids, list):
                            raise ValueError('A saved route could not be read. No outlet was deleted.')
                        if outlet_id in [int(item) for item in stop_ids]:
                            in_saved.append(route['name'])
                    if in_saved:
                        names = ', '.join(in_saved[:3]) + (' and more' if len(in_saved) > 3 else '')
                        raise ValueError(f'This outlet is used by saved routes: {names}. Remove it from those routes before deleting it.')
                other_slot = 3 - route_draft_slot
                _, other_ids = active_route_snapshot(db, slot=other_slot)
                if outlet_id in other_ids:
                    raise ValueError(f'This outlet is used by Route {other_slot}. Remove it from that draft before deleting.')
                _, current_ids = active_route_snapshot(db, slot=route_draft_slot)
                changed = db.execute(
                    "DELETE FROM locations WHERE id=? AND name=? AND COALESCE(address,'')=? AND COALESCE(is_depot,0)=0",
                    (outlet_id, loc['name'], loc.get('address') or ''),
                ).rowcount
                if changed != 1:
                    raise ValueError('The outlet changed or was already removed. Reopen the record before trying again.')
                if outlet_id in current_ids:
                    write_active_route(db, [i for i in current_ids if i != outlet_id], slot=route_draft_slot)
        except (sqlite3.Error, TypeError, ValueError, OSError) as exc:
            st.error(f'Could not delete the outlet: {exc}')
            return
        if st.session_state.get('editing_saved_outlet_id') == outlet_id:
            st.session_state.editing_saved_outlet_id = None
        st.session_state.pop('saved_outlet_selected', None)
        st.session_state.pop('review_missing_id', None)
        st.session_state.pop('last_route', None)
        st.session_state.save_notice = f"Deleted {loc['name']} from the outlet database."
        st.rerun()

    def outlet_display_label(loc):
        return f"{loc['name']} · Personal" if loc.get('is_home') else loc['name']

    def render_outlet_address_editor(loc, source):
        if loc.get('is_depot'):
            return
        key = f'{source}_{loc["id"]}'
        st.markdown('**Verify or change the address with Google**')
        st.caption('The saved outlet name is prefilled. Press Verify with Google to search it; edit the query only if needed.')
        address = st.text_input('Outlet name or address to verify', value=(loc.get('name') or '').strip(),
                                key=f'new_address_{key}', max_chars=240, autocomplete='off')
        render_google_search(address, locations, ids, source=f'replace_{key}', replacement=loc)

    def close_outlet_edit():
        st.session_state.pop('outlet_card_edit_id', None)

    def open_outlet_edit(outlet_id):
        st.session_state.outlet_card_edit_id = outlet_id

    def render_outlet_editor(loc):
        outlet_id = int(loc['id'])
        is_home = bool(loc.get('is_home'))
        editor_kind = 'personal_outlet_editor' if is_home else 'inline_outlet_editor'
        with st.container(key=f'{editor_kind}_{outlet_id}', border=True):
            st.subheader(loc['name'])
            if st.session_state.get('outlet_card_edit_id') == outlet_id:
                st.button('Cancel edit', key=f'outlet_card_cancel_{outlet_id}', on_click=close_outlet_edit)
                render_outlet_address_editor(loc, source='inline')
                editor(loc, f'edit_{outlet_id}')
                render_outlet_permanent_delete(loc, source='inline')
                return
            st.caption('Private home' if is_home else 'Outlet')
            st.text(f"Address: {loc.get('address') or 'Not saved'}")
            st.text(f"Telephone: {loc.get('phone') or 'Not saved'}")
            service = loc.get('service_minutes')
            st.text(f"Unload time: {5 if service is None else service} min")
            pin_saved = (bool(loc.get('place_id')) or
                         loc.get('latitude') is not None and loc.get('longitude') is not None)
            st.text('Map location: ' + ('Saved' if pin_saved else 'Not saved'))
            if not is_home:
                try:
                    hours = json.loads(loc.get('weekly_hours') or '{}')
                except (ValueError, TypeError):
                    hours = {}
                st.caption('Opening hours')
                schedule = []
                for day in (*REVIEW_DAYS, 'Sunday'):
                    periods = hours.get(day) if isinstance(hours, dict) else None
                    if periods == 'CLOSED':
                        label = 'Closed'
                    elif isinstance(periods, list) and periods:
                        label = ', '.join(
                            f'{span[0]}–{span[1]}' for span in periods
                            if isinstance(span, (list, tuple)) and len(span) == 2
                        ) or 'Not saved'
                    else:
                        label = 'Not saved'
                    schedule.append(f'{day}: {label}')
                left, right = st.columns(2, gap='small', wrap=False)
                left.text('\n'.join(schedule[:4]))
                right.text('\n'.join(schedule[4:]))
            st.text(f"Notes: {loc.get('notes') or 'None'}")
            st.button('Edit', key=f'outlet_card_edit_{outlet_id}', on_click=open_outlet_edit, args=(outlet_id,))

    selected_id = st.session_state.get('editing_saved_outlet_id')
    if not matches:
        st.info('No saved outlets match that search.')
    elif query or letter != 'All':
        st.caption(f'{len(matches)} matching outlet(s). Choose one to edit.')
        limit = st.session_state.get('saved_search_result_limit', 15)
        for candidate in matches[:limit]:
            label = outlet_display_label(candidate)
            candidate_id = int(candidate['id'])
            expanded = selected_id == candidate_id
            row_kind = 'personal_outlet_row' if candidate.get('is_home') else 'business_outlet_row'
            row = st.container(key=f'{row_kind}_{candidate_id}')
            row.button(label, key=f"saved_match_{candidate_id}", width='stretch',
                      on_click=toggle_outlet_editor, args=(candidate_id,),
                      help='Close outlet details' if expanded else 'Open outlet details')
            if expanded:
                render_outlet_editor(candidate)
        if len(matches) > limit:
            if st.button('Show more matches', key='saved_show_more'):
                st.session_state.saved_search_result_limit = limit + 15
                st.rerun()
    else:
        st.caption(f'{len(matches)} matching outlet(s). Choose one to edit.')
        match_by_id = {int(loc['id']): loc for loc in matches}
        if 'saved_outlet_selected' not in st.session_state and selected_id in match_by_id:
            st.session_state.saved_outlet_selected = selected_id
        current = match_by_id.get(st.session_state.get('saved_outlet_selected'))
        with st.container(key='personal_outlet_picker' if current and current.get('is_home') else 'standard_outlet_picker'):
            selected_id = st.selectbox(
                'Choose a saved outlet', [None] + list(match_by_id),
                format_func=lambda loc_id: ('Choose an outlet' if loc_id is None else
                    outlet_display_label(match_by_id[loc_id])),
                key='saved_outlet_selected', on_change=close_outlet_edit,
            )
        st.session_state.editing_saved_outlet_id = selected_id
        if selected_id in match_by_id:
            render_outlet_editor(match_by_id[selected_id])
    def needs_opening_hours(location):
        if location.get('is_home'):
            return False
        try:
            hours = json.loads(location.get('weekly_hours') or '{}')
        except (ValueError, TypeError):
            return True
        return not isinstance(hours, dict) or any(not hours.get(day) for day in REVIEW_DAYS)

    if st.session_state.get('review_notice'):
        st.success(st.session_state.pop('review_notice'))
    incomplete = [loc for loc in scoped if needs_opening_hours(loc)]
    if incomplete:
        with st.expander(f'Review missing opening hours ({len(incomplete)})'):
            st.caption('Review missing opening hours from Monday to Saturday. A phone number is optional.')
            review_by_id = {int(loc['id']): loc for loc in incomplete}
            review_id = st.selectbox('Location to review', [None] + list(review_by_id),
                format_func=lambda i: ('Choose a location' if i is None else
                    f"{review_by_id[i]['name']} · {review_by_id[i].get('address') or 'No address'} · #{i}"),
                key='review_missing_id')
            if review_id is not None:
                review_loc = review_by_id[review_id]
                search_url = maps_search_link(review_loc)
                if not review_loc.get('is_home') and not review_loc.get('is_depot'):
                    review_query = st.text_input('Outlet name to verify', value=(review_loc.get('name') or '').strip(),
                                                 key=f'review_google_query_{review_id}', max_chars=180,
                                                 autocomplete='off')
                    render_google_search(review_query, locations, ids, source=f'review_{review_id}',
                                         review=True, review_location=review_loc)
                if search_url:
                    st.link_button('Search on Google Maps', search_url)
                links = saved_maps_links(DB_PATH, review_id)
                for index, url in enumerate(links, 1):
                    label = 'Open saved Google Maps location' if len(links) == 1 else f'Open saved Google Maps location {index}'
                    st.link_button(label, url)
                if links:
                    st.caption('Compare your saved Maps location with the possible pharmacy.mt listing before confirming.')
                report = Path(DB_PATH).parent / 'pharmacy-matches-20261127.json'
                record = load_results(report).get(review_id, {})
                candidate = record.get('match')
                if candidate:
                    st.write('**Possible match from pharmacy.mt:**')
                    st.write(candidate.get('name', ''))
                    addr = candidate.get('address') or {}
                    if isinstance(addr, dict):
                        st.write(', '.join(str(addr.get(k) or '') for k in ('streetAddress','addressLocality')).strip(', '))
                    if candidate.get('phone'):
                        st.write('Phone: ' + candidate['phone'])
                    for day, periods in (candidate.get('hours') or {}).items():
                        if day in REVIEW_DAYS:
                            st.write(f"{day}: " + ('Closed' if periods == 'CLOSED' else ', '.join('–'.join(p) for p in periods)))
                    st.link_button('View listing on pharmacy.mt', candidate['url'])
                    confirmed = st.checkbox('This is the correct location', key=f'review_confirm_{review_id}')
                    if st.button('Save missing details to database', key=f'review_apply_{review_id}', disabled=not confirmed):
                        try:
                            apply_candidate(DB_PATH, record)
                            st.session_state.review_notice = 'Missing details saved.'
                            st.rerun()
                        except (ValueError, sqlite3.Error) as exc:
                            st.error(str(exc))
                if st.toggle('Edit this location manually', key=f'review_edit_manually_{review_id}'):
                    editor(review_loc, f'review_{review_id}')
                    render_outlet_address_editor(review_loc, source='review')
                    render_outlet_permanent_delete(review_loc, source='review')
def render_settings():
    st.subheader('Depot / base settings')
    st.caption('TXP is the route start. You can choose a temporary finish when planning a route.')
    current=get_setting('depot_json')
    current=json.loads(current) if current else {'name':'TXP — Ta’ Xbiex Perfumery Ltd.','address':'WF2V+68 Ta’ Xbiex, Malta','latitude':None,'longitude':None}
    st.write('**TXP depot address**')
    st.code(current['address'])
    if st.button('Find / verify TXP on Google Maps'):
        try:
            results=search_place('WF2V+68 Ta’ Xbiex Perfumery Malta')
            st.session_state.depot_matches=results
        except MapsError as exc: st.error(str(exc))
    dep_matches=st.session_state.get('depot_matches',[])
    if dep_matches:
        idx=st.selectbox('Confirm TXP location',range(len(dep_matches)),format_func=lambda i:f"{dep_matches[i]['name']} — {dep_matches[i]['address']}")
        if st.button('Set selected location as the TXP depot'):
            p=dep_matches[idx]; p['name']='TXP — Ta’ Xbiex Perfumery Ltd.'
            p['address'] = format_address_postcodes(p.get('address'))
            save_setting('depot_json',json.dumps(p)); st.success('TXP depot saved.'); st.rerun()
    if current.get('latitude') is not None:
        st.success(f"TXP coordinates: {current['latitude']}, {current['longitude']}")
    st.divider()
    st.subheader('Settings and Backups')
    st.caption(f'Active trial database: {DB_PATH}')
    st.write(f"Google Maps secret available: {bool(os.getenv('GOOGLE_MAPS_API_KEY'))}")
    buf=io.StringIO(); fields=['name','address','latitude','longitude','weekly_hours','service_minutes','notes','place_id','is_home','phone']; w=csv.DictWriter(buf,fieldnames=fields);w.writeheader()
    for row in locations: w.writerow({k:row.get(k) for k in fields})
    st.download_button('Export outlets CSV',buf.getvalue(),'outlets_backup.csv','text/csv')


route_view, outlet_view, settings_view = st.tabs(
    ('Routes', 'Outlets', 'Settings'), key='main_app_tabs', on_change='rerun', default='Routes',
)
if route_view.open:
    with route_view:
        render_planner()
if outlet_view.open:
    with outlet_view:
        render_outlets()
if settings_view.open:
    with settings_view:
        render_settings()
