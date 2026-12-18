"""Offline regression for durable result and repeat-request safeguards."""
import pytest
from calculation_journal import CalculationJournal, GuardBlocked
from request_guard import calculation_signature, estimate_requests


def test_app_calculates_once_and_restores_result_after_refresh(tmp_path):
    path = tmp_path / 'attempts.db'
    signature = calculation_signature([1, 2], '2026-11-13', '08:00', 12, True, True)
    changed = calculation_signature([1, 2], '2026-11-13', '08:15', 12, True, True)
    budget = estimate_requests(4, True, True)
    journal = CalculationJournal(path)
    attempt = journal.begin(signature, budget)
    journal.note_request(attempt, 'matrix')
    payload = {'route': [{'name': 'Synthetic depot'}]}
    journal.succeed(attempt, payload)
    refreshed = CalculationJournal(path)
    assert refreshed.last_success(signature)['payload'] == payload
    assert refreshed.last_success(changed) is None
    with pytest.raises(GuardBlocked):
        refreshed.begin(signature, budget)
    retry = refreshed.begin(signature, budget, allow_repeat=True)
    refreshed.note_request(retry, 'matrix')
    refreshed.fail(retry, 'Simulated provider failure')
    assert refreshed.latest(signature)['state'] == 'failed'
    assert refreshed.last_success(signature)['payload'] == payload
    with pytest.raises(GuardBlocked):
        refreshed.begin(signature, budget)
    assert refreshed.begin(signature, budget, allow_repeat=True) != retry
