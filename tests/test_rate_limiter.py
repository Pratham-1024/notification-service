from app.core.config import settings
from app.services.rate_limiter import check_rate_limit

KEY = "rate_limit:user-1:email"


def test_allows_requests_up_to_the_limit():
    for _ in range(settings.RATE_LIMIT_MAX_REQUESTS):
        assert check_rate_limit("user-1", "email") == (True, 0)


def test_blocks_the_request_after_the_limit():
    for _ in range(settings.RATE_LIMIT_MAX_REQUESTS):
        check_rate_limit("user-1", "email")

    allowed, retry_after = check_rate_limit("user-1", "email")

    assert allowed is False
    assert 1 <= retry_after <= settings.RATE_LIMIT_WINDOW_SECONDS


def test_limits_are_tracked_per_user_and_per_channel():
    for _ in range(settings.RATE_LIMIT_MAX_REQUESTS):
        check_rate_limit("user-1", "email")

    assert check_rate_limit("user-2", "email")[0] is True   # other user
    assert check_rate_limit("user-1", "sms")[0] is True     # other channel


def test_rejected_requests_still_count(fake_redis):
    for _ in range(settings.RATE_LIMIT_MAX_REQUESTS + 3):
        check_rate_limit("user-1", "email")

    assert int(fake_redis.get(KEY)) == settings.RATE_LIMIT_MAX_REQUESTS + 3


def test_the_key_expires_on_its_own(fake_redis):
    check_rate_limit("user-1", "email")

    assert 0 < fake_redis.ttl(KEY) <= settings.RATE_LIMIT_WINDOW_SECONDS


def test_later_requests_do_not_extend_the_window(fake_redis):
    check_rate_limit("user-1", "email")
    fake_redis.expire(KEY, 30)          # pretend 30 seconds of the window are left

    check_rate_limit("user-1", "email")

    assert fake_redis.ttl(KEY) <= 30    # EXPIRE ... NX must not reset the timer


def test_fails_open_when_redis_is_down(broken_redis):
    assert check_rate_limit("user-1", "email") == (True, 0)