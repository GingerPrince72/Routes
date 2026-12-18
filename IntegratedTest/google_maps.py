"""Google Places and Routes helpers for the Malta delivery planner."""

import math
import os
from decimal import Decimal, InvalidOperation
from datetime import timezone
from urllib.parse import urlencode

import requests

PLACES_ENDPOINT = 'https://places.googleapis.com/v1/places:searchText'
ROUTES_ENDPOINT = 'https://routes.googleapis.com/distanceMatrix/v2:computeRouteMatrix'
MAX_MATRIX_ELEMENTS = 625  # DRIVE + TRAFFIC_UNAWARE / TRAFFIC_AWARE; not OPTIMAL.
MATRIX_FIELDS = 'originIndex,destinationIndex,duration,condition,status'


class MapsError(RuntimeError):
    pass


def key():
    value = os.getenv('GOOGLE_MAPS_API_KEY', '').strip()
    if not value:
        raise MapsError('GOOGLE_MAPS_API_KEY is not available in this Codespace.')
    return value


def _post(url, payload, mask, timeout=45):
    try:
        response = requests.post(
            url,
            json=payload,
            headers={
                'X-Goog-Api-Key': key(),
                'X-Goog-FieldMask': mask,
                'Content-Type': 'application/json',
            },
            timeout=timeout,
        )
        response.raise_for_status()
        return response.json()
    except requests.exceptions.HTTPError as exc:
        status = exc.response.status_code if exc.response is not None else 'unknown'
        try:
            message = exc.response.json().get('error', {}).get('message', 'API request rejected')
        except Exception:
            message = 'API request rejected'
        raise MapsError(f'Google API HTTP {status}: {message}') from None
    except (requests.exceptions.RequestException, ValueError) as exc:
        raise MapsError(f'Google API connection/response error: {exc}') from exc


def _parse_periods(place):
    """Google Places weekday numbering is Sunday=0 through Saturday=6."""
    regular = place.get('regularOpeningHours')
    if not regular:
        return None
    days = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday']
    periods = regular.get('periods')
    if not periods:
        return None
    result = {day: 'CLOSED' for day in days}
    unverified = set()
    for period in periods:
        opening, closing = period.get('open') or {}, period.get('close') or {}
        if not all(field in opening for field in ('day', 'hour')):
            return None
        if not all(field in closing for field in ('day', 'hour')):
            # Google can represent 24-hour opening with no closing time.
            # Keep the schedule unknown instead of incorrectly marking it closed.
            return None
        day_num = opening['day']
        close_day = closing['day']
        if (not isinstance(day_num, int) or not 0 <= day_num <= 6 or
                not isinstance(close_day, int) or not 0 <= close_day <= 6):
            return None
        if closing['day'] != day_num:
            # The optimizer does not support overnight windows. Mark all
            # affected days as unverified rather than falsely closed.
            cursor = day_num
            while True:
                unverified.add(days[cursor])
                if cursor == close_day:
                    break
                cursor = (cursor + 1) % 7
            continue
        start = f"{opening['hour']:02d}:{opening.get('minute', 0):02d}"
        end = f"{closing['hour']:02d}:{closing.get('minute', 0):02d}"
        day = days[day_num]
        if result[day] == 'CLOSED':
            result[day] = []
        result[day].append([start, end])
    for day in unverified:
        result[day] = []
    return result


def _trial_places(query, *, include_phone=False):
    from driver_review_budget import reserve, ReviewBudgetExhausted
    if not 4 <= len(query) <= 180 or not query.isprintable():
        raise MapsError('Enter an address or outlet name of 4 to 180 characters.')
    try:
        reserve('places')
    except ReviewBudgetExhausted as exc:
        raise MapsError(str(exc)) from exc
    payload = {'query': query}
    if include_phone:
        payload['include_phone'] = True
    try:
        with requests.Session() as session:
            session.trust_env = False
            response = session.post('http://10.77.95.1:8523/places',
                                    json=payload, timeout=(3, 12))
        if response.status_code == 429:
            raise MapsError('Too many Google searches. Try again in a minute.')
        if response.status_code != 200:
            raise MapsError('Google Places is temporarily unavailable in the test copy.')
        return response.json()
    except (requests.RequestException, ValueError):
        raise MapsError('Cannot reach Google Places from the test copy right now.') from None


def search_place(query, *, trial_places=False, include_phone=False):
    q = query.strip()
    payload = {
        'textQuery': q, 'pageSize': 10, 'regionCode': 'MT',
        'languageCode': 'en',
        'locationBias': {'circle': {
            'center': {'latitude': 35.9375, 'longitude': 14.3754},
            'radius': 25000.0,
        }},
    }
    mask = ('places.id,places.displayName,places.formattedAddress,places.location,'
            'places.regularOpeningHours.periods,places.regularOpeningHours.weekdayDescriptions')
    if include_phone:
        mask += ',places.nationalPhoneNumber,places.internationalPhoneNumber'
    data = (_trial_places(q, include_phone=True) if include_phone else _trial_places(q)) if trial_places else _post(PLACES_ENDPOINT, payload, mask)
    out = []
    for place in data.get('places', []):
        loc = place.get('location')
        if not loc:
            continue
        out.append({
            'name': place.get('displayName', {}).get('text', ''),
            'place_id': place.get('id', ''),
            'address': place.get('formattedAddress', ''),
            'latitude': loc['latitude'],
            'longitude': loc['longitude'],
            'weekly_hours': _parse_periods(place) or {},
        })
        if include_phone:
            out[-1]['phone'] = place.get('nationalPhoneNumber') or place.get('internationalPhoneNumber') or ''
    return out


def _coordinate(stop):
    """Validate coordinates before starting any billable request."""
    try:
        lat = float(stop['latitude'])
        lon = float(stop['longitude'])
    except (KeyError, TypeError, ValueError) as exc:
        raise MapsError(f'Invalid coordinates for {stop.get("name", "location")}.') from exc
    if not (math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180):
        raise MapsError(f'Invalid coordinates for {stop.get("name", "location")}.')
    return lat, lon


def _waypoint(stop):
    """Use coordinates if present, otherwise use the saved Google place ID."""
    if stop.get('latitude') is None and stop.get('longitude') is None:
        place_id = str(stop.get('place_id') or '').strip()
        if not place_id:
            raise MapsError(f'No location for {stop.get("name", "location")}.')
        return {'placeId': place_id}
    lat, lon = _coordinate(stop)
    return {'location': {'latLng': {'latitude': lat, 'longitude': lon}}}


def _status_error(item):
    status = item.get('status', {})
    if status is None:
        return False
    if not isinstance(status, dict):
        return True
    # Proto3 can omit the successful default code (0).
    return status.get('code', 0) not in (0, '0')


def _minutes_from_duration(duration):
    """Parse protobuf Duration seconds exactly into Decimal minutes.

    Keep sub-minute precision (including legitimate zero-second short legs).
    Callers MUST round only for human presentation or integer-second solvers.
    """
    if not isinstance(duration, str) or not duration.endswith('s'):
        raise MapsError('Invalid Google journey duration.')
    try:
        seconds = Decimal(duration[:-1])
    except (InvalidOperation, ValueError) as exc:
        raise MapsError('Invalid Google journey duration.') from exc
    if not seconds.is_finite() or seconds < 0:
        raise MapsError('Invalid Google journey duration.')
    return seconds / Decimal(60)


def route_matrix(stops, traffic=False, departure_at=None):
    """Fetch one batched DRIVE matrix in PRECISE Decimal minutes.

    Reuse TXP for matching start/end positions.

    Matrix indices remain aligned with ``stops``. Start and finish can refer to
    the same coordinates without asking Google for a duplicate depot row/column.
    """
    if traffic and (departure_at is None or departure_at.tzinfo is None):
        raise MapsError('Traffic-aware routing requires a timezone-aware departure datetime.')

    n = len(stops)
    if n < 2:
        raise MapsError('At least two locations are required.')

    locations = [_waypoint(stop) for stop in stops]
    depot_repeats = locations[-1] == locations[0]
    unique = stops[:-1] if depot_repeats else stops
    m = len(unique)
    if m * m > MAX_MATRIX_ELEMENTS:
        raise MapsError(
            f'Route matrix requires {m * m} elements; Google limit is '
            f'{MAX_MATRIX_ELEMENTS}. Split the route before calculating.'
        )

    # If there are no distinct destinations, no network request is necessary.
    if m == 1:
        return [[0] * n for _ in range(n)]

    if sum('placeId' in point for point in locations[:m]) * 2 > 50:
        raise MapsError('Too many saved Google places in this matrix. Split the route.')
    waypoints = [{'waypoint': point} for point in locations[:m]]
    payload = {
        'origins': waypoints,
        'destinations': waypoints,
        'travelMode': 'DRIVE',
        'routingPreference': 'TRAFFIC_AWARE' if traffic else 'TRAFFIC_UNAWARE',
    }
    if traffic:
        payload['departureTime'] = (
            departure_at.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')
        )

    rows = _post(ROUTES_ENDPOINT, payload, MATRIX_FIELDS)
    if not isinstance(rows, list):
        raise MapsError('Unexpected Routes matrix response.')

    unique_matrix = [[0 if i == j else None for j in range(m)] for i in range(m)]
    seen = set()
    for item in rows:
        if not isinstance(item, dict):
            raise MapsError('Invalid Google matrix element.')
        i, j = item.get('originIndex'), item.get('destinationIndex')
        if not (type(i) is int and type(j) is int and 0 <= i < m and 0 <= j < m):
            raise MapsError('Invalid Google matrix element indices.')
        if (i, j) in seen:
            raise MapsError('Duplicate Google matrix element.')
        seen.add((i, j))
        if i == j:
            continue  # A location to itself has zero travel time.
        if _status_error(item):
            raise MapsError(f'Google could not route {unique[i]["name"]} → {unique[j]["name"]}.')
        if item.get('condition') != 'ROUTE_EXISTS':
            raise MapsError(f'No usable driving route for {unique[i]["name"]} → {unique[j]["name"]}.')
        unique_matrix[i][j] = _minutes_from_duration(item.get('duration'))

    if any(value is None for row in unique_matrix for value in row):
        raise MapsError('Incomplete Google Routes matrix; optimisation cancelled.')

    def source_index(index):
        return 0 if depot_repeats and index == n - 1 else index

    return [
        [unique_matrix[source_index(i)][source_index(j)] for j in range(n)]
        for i in range(n)
    ]


def traffic_leg_minutes(origin, destination, departure_at):
    from driver_review_budget import enabled
    if enabled():
        raise MapsError('Traffic leg requests are not allowed in driver review.')
    """Request one traffic-aware journey at its actual planned departure time."""
    if departure_at.tzinfo is None:
        raise MapsError('Leg departure requires a timezone-aware datetime.')
    payload = {
        'origins': [{'waypoint': _waypoint(origin)}],
        'destinations': [{'waypoint': _waypoint(destination)}],
        'travelMode': 'DRIVE',
        'routingPreference': 'TRAFFIC_AWARE',
        'departureTime': departure_at.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z'),
    }
    items = _post(ROUTES_ENDPOINT, payload, MATRIX_FIELDS)
    if not isinstance(items, list) or len(items) != 1:
        raise MapsError(f'No traffic-aware route for {origin["name"]} → {destination["name"]}.')
    item = items[0]
    if not isinstance(item, dict) or _status_error(item) or item.get('condition') != 'ROUTE_EXISTS':
        raise MapsError(f'No traffic-aware route for {origin["name"]} → {destination["name"]}.')
    if item.get('originIndex') != 0 or item.get('destinationIndex') != 0:
        raise MapsError('Invalid traffic-aware leg response.')
    return _minutes_from_duration(item.get('duration'))


def _maps_location_label(stop):
    """Prefer searchable business identity over a coordinate-only dropped pin.

    Google Maps URL parameters accept place names and addresses. A Place ID,
    when known, resolves the exact establishment. This function deliberately
    does not append lat/lng to a business name: Google's Maps URL documentation
    warns that names combined with raw coordinates may still show as pins.
    """
    if stop.get('is_imported_pin') == 1 and not stop.get('place_id'):
        lat, lon = _coordinate(stop)
        return f'{lat:.7f},{lon:.7f}'
    name = str(stop.get('name') or '').strip()
    address = str(stop.get('address') or '').strip()
    if name and address and name.casefold() not in address.casefold():
        return f'{name}, {address}'
    if name or address:
        return name or address
    lat, lon = _coordinate(stop)
    return f'{lat:.7f},{lon:.7f}'


def _maps_place_id(stop):
    return str(stop.get('place_id') or '').strip()


def navigation_url(stops):
    """Build a named Google Maps directions URL, without any API requests.

    Long mobile routes should be split with navigation_segments so that
    unsupported waypoints are never silently dropped.
    """
    if len(stops) < 2:
        return None
    args = {
        'api': '1',
        'origin': _maps_location_label(stops[0]),
        'destination': _maps_location_label(stops[-1]),
        'travelmode': 'driving',
    }
    origin_id = _maps_place_id(stops[0])
    destination_id = _maps_place_id(stops[-1])
    if origin_id:
        args['origin_place_id'] = origin_id
    if destination_id:
        args['destination_place_id'] = destination_id
    if len(stops) > 2:
        via = stops[1:-1]
        ids = [_maps_place_id(point) for point in via]
        # Google requires waypoint_place_ids to match each waypoint exactly.
        if all(ids):
            args['waypoints'] = '|'.join(_maps_location_label(point) for point in via)
            args['waypoint_place_ids'] = '|'.join(ids)
        elif any(point.get('is_imported_pin') for point in via):
            # Maps cannot accept a mixture of IDs and missing IDs. Use exact
            # coordinates for every waypoint, or offer individual links instead.
            try:
                coords = [_coordinate(point) for point in via]
            except MapsError:
                return None
            args['waypoints'] = '|'.join(f'{lat:.7f},{lon:.7f}' for lat, lon in coords)
        else:
            args['waypoints'] = '|'.join(_maps_location_label(point) for point in via)
    return 'https://www.google.com/maps/dir/?' + urlencode(args)


def navigation_segments(stops, max_waypoints=3):
    """Split long routes into ordered Maps links safe for mobile browsers.

    Consecutive segments share their boundary stop, so every delivery is
    included and each link stays within the mobile waypoint limit.
    """
    if len(stops) < 2:
        return []
    if isinstance(max_waypoints, bool) or not isinstance(max_waypoints, int) or max_waypoints < 0:
        raise ValueError('Maximum waypoints must be a nonnegative integer.')
    segments = []
    start = 0
    final = len(stops) - 1
    while start < final:
        end = min(start + max_waypoints + 1, final)
        url = None
        while end > start:
            url = navigation_url(stops[start:end + 1])
            if url and len(url) <= 2048:
                break
            end -= 1
        if end <= start or not url:
            return []
        segments.append((start, end, url))
        start = end
    return segments


def embedded_directions_url(stops, api_key):
    """Build a Maps Embed directions URL using a browser-restricted key.

    The key is necessarily visible to the browser. Callers must pass a key
    restricted to Maps Embed API and the app's allowed website origins, never
    the server-side Routes API key.
    """
    key = str(api_key or '').strip()
    if not key or len(stops) < 2 or len(stops) - 2 > 20:
        return None

    def location(stop):
        if stop.get('_gps_origin') and (stop.get('latitude') is None or
                                        stop.get('longitude') is None):
            return None
        if stop.get('latitude') is not None and stop.get('longitude') is not None:
            lat, lon = _coordinate(stop)
            return f'{lat:.7f},{lon:.7f}'
        place_id = _maps_place_id(stop)
        if place_id:
            return f'place_id:{place_id}'
        return _maps_location_label(stop)

    points = [location(stop) for stop in stops]
    if any(not point for point in points):
        return None
    args = {
        'key': key,
        'origin': points[0],
        'destination': points[-1],
        'mode': 'driving',
        'region': 'mt',
    }
    if len(points) > 2:
        args['waypoints'] = '|'.join(points[1:-1])
    return 'https://www.google.com/maps/embed/v1/directions?' + urlencode(args)


def navigate_to_stop_url(stop):
    """One-tap directions from the phone's current location to a named stop.

    Each URL has one destination and no via-points, so iOS mobile-browser
    waypoint limits cannot drop a delivery. No Google Cloud API call is made.
    """
    args = {
        'api': '1',
        'destination': _maps_location_label(stop),
        'travelmode': 'driving',
    }
    place_id = _maps_place_id(stop)
    if place_id:
        args['destination_place_id'] = place_id
    return 'https://www.google.com/maps/dir/?' + urlencode(args)
