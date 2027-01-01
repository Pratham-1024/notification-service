import pytest

from app.workers.base_worker import SendResult, decide_outcome, is_retryable_status

RETRY_DELAYS = [1, 10, 60]


@pytest.mark.parametrize("status, expected", [
    (None, True),    # no HTTP response at all: network error or timeout
    (429, True),
    (500, True),
    (503, True),
    (599, True),     # upper boundary of 5xx
    (499, False),    # just below 5xx
    (400, False),
    (401, False),
    (403, False),
])
def test_is_retryable_status(status, expected):
    assert is_retryable_status(status) is expected


@pytest.mark.parametrize(
    "success, retryable, attempt, expected_status, expected_delay, expected_reason",
    [
        # success
        (True,  False, 1, "SENT",     None, None),
        (True,  False, 3, "SENT",     None, None),   # success after earlier failures
        # retryable failure, attempts left
        (False, True,  1, "RETRYING", 1,    None),
        (False, True,  2, "RETRYING", 10,   None),
        (False, True,  3, "RETRYING", 60,   None),
        # retryable failure, budget spent
        (False, True,  4, "DEAD",     None, "retries_exhausted"),
        # non-retryable failure, dies immediately regardless of attempts left
        (False, False, 1, "DEAD",     None, "permanent"),
        (False, False, 3, "DEAD",     None, "permanent"),
    ],
)
def test_decide_outcome(success, retryable, attempt,
                        expected_status, expected_delay, expected_reason):
    result = SendResult(success=success, retryable=retryable)

    outcome = decide_outcome(result, attempt, RETRY_DELAYS)

    assert outcome.status == expected_status
    assert outcome.retry_delay == expected_delay
    assert outcome.dead_reason == expected_reason