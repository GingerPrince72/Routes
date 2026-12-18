"""Build a fixed temporary finish while preserving the existing route solver."""
from decimal import Decimal


def make_stops(depot, deliveries, finish=None, start_location=None):
    start = dict(depot)
    items = [dict(item) for item in deliveries]
    if start_location is not None:
        if not any(item['id'] == start_location['id'] for item in items):
            raise ValueError('Temporary start must be on the current route.')
        start = {**start_location, 'id': 'TXP', 'service_minutes': 0,
                 'weekly_hours': '{}', '_temporary_start_marker': True,
                 '_start_delivery_id': start_location['id']}
        items = [item for item in items if item['id'] != start_location['id']]
    if finish is None:
        return [start] + items + [dict(depot)]
    finish_id = finish['id']
    if not any(item['id'] == finish_id for item in items):
        # A location that is not a delivery is a destination only.
        items.append({**finish, 'service_minutes': 0, 'weekly_hours': '{}',
                      '_finish_only': True})
    marker = {**start, '_temporary_finish_marker': True}
    return [start] + items + [marker]


def constrain_finish(stops, matrix, finish_id):
    """Make only the chosen location able to reach the virtual endpoint.

    Existing solvers already enforce the 24-hour/route-duration limit, so
    impossible arcs greater than one day cannot become a valid route.
    """
    if not stops[-1].get('_temporary_finish_marker'):
        raise ValueError('Temporary endpoint marker missing.')
    candidates = [i for i in range(1, len(stops)-1) if stops[i].get('id') == finish_id]
    if len(candidates) != 1:
        raise ValueError('Temporary end stop is unavailable or ambiguous.')
    n = len(stops)
    if len(matrix) != n or any(len(row) != n for row in matrix):
        raise ValueError('Invalid travel-time matrix.')
    result = [list(row) for row in matrix]
    for i in range(n - 1):
        result[i][-1] = Decimal(0) if i == candidates[0] else Decimal(1000000)
    return result
