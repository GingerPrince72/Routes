from decimal import Decimal
from datetime import timezone
from google_maps import MapsError, MAX_MATRIX_ELEMENTS, _waypoint, _status_error, _minutes_from_duration
import requests

def _trial_matrix_post(payload):
    from driver_review_budget import reserve, ReviewBudgetExhausted
    try:
        reserve('matrix', elements=len(payload['origins']) * len(payload['destinations']),
                traffic=payload.get('routingPreference') != 'TRAFFIC_UNAWARE')
    except ReviewBudgetExhausted as exc:
        raise MapsError(str(exc)) from exc
    try:
        with requests.Session() as session:
            session.trust_env = False
            result = session.post('http://10.77.95.1:8523/matrix', json=payload, timeout=(3,24))
        if result.status_code != 200:
            reason = result.json().get('google_status')
            if reason:
                raise MapsError(f'Google Routes returned HTTP {reason}.')
            raise MapsError(f'Test route calculator returned HTTP {result.status_code}.')
        return result.json()
    except (requests.RequestException, ValueError):
        raise MapsError('Cannot reach the test route calculator right now.') from None

def trial_route_matrix(stops, traffic=False, departure_at=None):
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

    rows = _trial_matrix_post(payload)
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
