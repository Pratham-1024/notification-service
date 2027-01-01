from datetime import datetime, timedelta

import pytest

from app.core.database import SessionLocal
from app.models.models import Notification
from app.workers.retry_scheduler import requeue_due_notifications, run


def past(seconds=5):
    return datetime.utcnow() - timedelta(seconds=seconds)


def test_due_retry_is_published_and_marked_queued(make_notification, scheduler_publisher, reload):
    nid, _ = make_notification(status="RETRYING", attempt_count=1, next_retry_at=past())

    assert requeue_due_notifications() == 1

    row = reload(nid)
    assert row.status == "QUEUED"
    assert row.next_retry_at is None
    [call] = scheduler_publisher.calls
    assert call["notification_id"] == str(nid)
    assert call["channel"] == "push"
    assert call["recipient"] == "device-abc"


def test_retry_that_is_not_due_yet_is_left_alone(make_notification, scheduler_publisher, reload):
    nid, _ = make_notification(
        status="RETRYING", attempt_count=1,
        next_retry_at=datetime.utcnow() + timedelta(seconds=60),
    )

    assert requeue_due_notifications() == 0

    assert reload(nid).status == "RETRYING"
    assert scheduler_publisher.calls == []


def test_notification_stuck_in_pending_is_recovered(make_notification, scheduler_publisher, reload):
    nid, _ = make_notification(
        status="PENDING", created_at=datetime.utcnow() - timedelta(minutes=5),
    )

    assert requeue_due_notifications() == 1

    assert reload(nid).status == "QUEUED"
    assert len(scheduler_publisher.calls) == 1


def test_fresh_pending_notification_is_not_touched(make_notification, scheduler_publisher, reload):
    # the API may still be publishing it
    nid, _ = make_notification(status="PENDING")

    assert requeue_due_notifications() == 0

    assert reload(nid).status == "PENDING"
    assert scheduler_publisher.calls == []


@pytest.mark.parametrize("status", ["SENT", "DEAD", "QUEUED"])
def test_other_statuses_are_never_requeued(make_notification, scheduler_publisher, reload, status):
    nid, _ = make_notification(
        status=status, created_at=datetime.utcnow() - timedelta(minutes=5),
        next_retry_at=past(),
    )

    assert requeue_due_notifications() == 0

    assert reload(nid).status == status
    assert scheduler_publisher.calls == []


def test_failed_publish_puts_a_retry_back_so_the_next_poll_tries_again(
        make_notification, scheduler_publisher, reload):
    nid, _ = make_notification(status="RETRYING", attempt_count=1, next_retry_at=past())
    scheduler_publisher.succeed = False

    assert requeue_due_notifications() == 0

    row = reload(nid)
    assert row.status == "RETRYING"
    assert row.next_retry_at is not None

    scheduler_publisher.succeed = True    # Kafka is back
    assert requeue_due_notifications() == 1
    assert reload(nid).status == "QUEUED"


def test_failed_publish_puts_a_stuck_pending_notification_back(make_notification, scheduler_publisher, reload):
    nid, _ = make_notification(
        status="PENDING", created_at=datetime.utcnow() - timedelta(minutes=5),
    )
    scheduler_publisher.succeed = False

    requeue_due_notifications()

    assert reload(nid).status == "PENDING"


def test_scheduler_stops_hammering_kafka_after_the_first_failure(
        make_notification, scheduler_publisher, reload):
    first, _ = make_notification(status="RETRYING", next_retry_at=past(10), recipient="d-1")
    second, _ = make_notification(status="RETRYING", next_retry_at=past(5), recipient="d-2")
    scheduler_publisher.succeed = False

    requeue_due_notifications()

    assert len(scheduler_publisher.calls) == 1
    assert reload(first).status == "RETRYING"
    assert reload(second).status == "RETRYING"


def test_row_is_committed_as_queued_before_the_message_is_published(make_notification, monkeypatch):
    """The Day 13 bug: publishing before committing let a worker read stale state."""
    nid, _ = make_notification(status="RETRYING", attempt_count=1, next_retry_at=past())
    seen = {}

    def spy(**kwargs):
        with SessionLocal() as other:    # separate connection: sees committed data only
            row = other.get(Notification, nid)
            seen["status"], seen["next_retry_at"] = row.status, row.next_retry_at
        return True

    monkeypatch.setattr("app.workers.retry_scheduler.publish_notification", spy)

    requeue_due_notifications()

    assert seen == {"status": "QUEUED", "next_retry_at": None}



def test_scheduler_survives_an_unexpected_error(monkeypatch):
    def boom(db):
        raise RuntimeError("database went away")

    monkeypatch.setattr("app.workers.retry_scheduler.claim_due", boom)

    assert requeue_due_notifications() == 0     # logged and swallowed, not raised


def test_run_polls_repeatedly_until_interrupted(monkeypatch):
    calls = []

    def fake_requeue():
        calls.append(1)
        if len(calls) == 3:
            raise KeyboardInterrupt

    monkeypatch.setattr("app.workers.retry_scheduler.requeue_due_notifications", fake_requeue)
    monkeypatch.setattr("time.sleep", lambda seconds: None)

    run()

    assert len(calls) == 3