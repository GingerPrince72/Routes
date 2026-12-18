"""Departure selection for route planning, in Malta local time."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

MALTA = ZoneInfo('Europe/Malta')


def malta_now():
    return datetime.now(MALTA)


def resolve_departure(now, selected_date=None, selected_time=None):
    """Use cancellation-safe wall-clock fields, rejecting ambiguous DST times."""
    now = now.astimezone(MALTA)
    if selected_date is None and selected_time is None:
        return now
    if selected_date is None or selected_time is None:
        raise ValueError('Choose both a future date and time.')
    wall = datetime.combine(selected_date, selected_time)
    planned = wall.replace(tzinfo=MALTA, fold=0)
    if planned.utcoffset() != planned.replace(fold=1).utcoffset():
        raise ValueError('Choose a time outside the Malta clock-change hour.')
    if planned.astimezone(timezone.utc) <= now.astimezone(timezone.utc):
        raise ValueError('Choose a departure in the future, or switch back to departing now.')
    return planned
