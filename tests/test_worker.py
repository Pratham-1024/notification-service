import json
from datetime import datetime, timedelta
from uuid import uuid4

import pytest

from app.core.database import SessionLocal
from app.models.models import Notification
from app.workers.base_worker import BaseWorker, SendResult

from confluent_kafka import KafkaException


class FakeWorker(BaseWorker):
    def __init__(self, result):
        # Deliberately skip super().__init__: it would create a real Kafka consumer.
        self.result = result
        self.sent = []

    def send(self, data, template):
        self.sent.append((data, template))
        return self.result


class ExplodingWorker(FakeWorker):
    def send(self, data, template):
        raise RuntimeError("something unexpected blew up")


class FakeMessage:
    def __init__(self, value, key=None, topic="notifications.push",
                 partition=0, offset=7, error=None):
        self._value, self._key, self._error = value, key, error
        self._topic, self._partition, self._offset = topic, partition, offset

    def value(self): return self._value
    def key(self): return self._key
    def error(self): return self._error
    def topic(self): return self._topic
    def partition(self): return self._partition
    def offset(self): return self._offset


# --- outcomes -----------------------------------------------------------------

def test_successful_send_marks_sent_and_logs_the_attempt(make_notification, reload, delivery_logs, dlq):
    nid, data = make_notification()

    FakeWorker(SendResult(success=True)).process_message(data)

    row = reload(nid)
    assert row.status == "SENT"
    assert row.sent_at is not None
    assert row.attempt_count == 1
    assert row.next_retry_at is None
    [log] = delivery_logs(nid)
    assert (log.attempt_number, log.status, log.error_message) == (1, "SENT", None)
    assert dlq.calls == []


def test_transient_failure_schedules_a_retry(make_notification, reload, delivery_logs, dlq):
    nid, data = make_notification()
    worker = FakeWorker(SendResult(success=False, retryable=True, error="provider timeout"))

    before = datetime.utcnow()
    worker.process_message(data)
    after = datetime.utcnow()

    row = reload(nid)
    assert row.status == "RETRYING"
    assert row.attempt_count == 1
    assert before + timedelta(seconds=1) <= row.next_retry_at <= after + timedelta(seconds=1)
    [log] = delivery_logs(nid)
    assert (log.status, log.error_message) == ("FAILED", "provider timeout")
    assert dlq.calls == []


@pytest.mark.parametrize("attempts_so_far, expected_delay", [(0, 1), (1, 10), (2, 60)])
def test_backoff_follows_the_schedule(make_notification, reload, attempts_so_far, expected_delay):
    nid, data = make_notification(attempt_count=attempts_so_far)
    worker = FakeWorker(SendResult(success=False, retryable=True, error="down"))

    before = datetime.utcnow()
    worker.process_message(data)
    after = datetime.utcnow()

    row = reload(nid)
    assert before + timedelta(seconds=expected_delay) <= row.next_retry_at
    assert row.next_retry_at <= after + timedelta(seconds=expected_delay)


def test_permanent_failure_goes_straight_to_dead_and_is_announced(make_notification, reload, dlq):
    nid, data = make_notification()

    FakeWorker(SendResult(success=False, retryable=False, error="401 unauthorized")).process_message(data)

    row = reload(nid)
    assert row.status == "DEAD"
    assert row.next_retry_at is None
    [call] = dlq.calls
    assert call["notification_id"] == str(nid)
    assert call["channel"] == "push"
    assert call["template_id"] == str(row.template_id)
    assert call["reason"] == "permanent"
    assert call["attempts"] == 1
    assert call["error"] == "401 unauthorized"


def test_exhausted_retries_end_in_dead(make_notification, reload, delivery_logs, dlq):
    nid, data = make_notification(attempt_count=3)    # this is the 4th and last attempt

    FakeWorker(SendResult(success=False, retryable=True, error="still down")).process_message(data)

    assert reload(nid).status == "DEAD"
    [call] = dlq.calls
    assert (call["reason"], call["attempts"]) == ("retries_exhausted", 4)
    assert delivery_logs(nid)[-1].attempt_number == 4


def test_missing_template_is_a_permanent_failure(make_notification, reload, dlq):
    nid, data = make_notification()
    data["template_id"] = str(uuid4())
    worker = FakeWorker(SendResult(success=True))

    worker.process_message(data)

    assert worker.sent == []
    assert reload(nid).status == "DEAD"
    [call] = dlq.calls
    assert (call["reason"], call["error"], call["attempts"]) == ("permanent", "template not found", 0)


# --- guards ----------------------------------------------------------------------

@pytest.mark.parametrize("status", ["SENT", "DEAD", "RETRYING"])
def test_messages_for_notifications_not_waiting_to_send_are_skipped(
        make_notification, reload, delivery_logs, status):
    nid, data = make_notification(status=status, attempt_count=2)
    worker = FakeWorker(SendResult(success=True))

    worker.process_message(data)

    assert worker.sent == []
    assert reload(nid).status == status
    assert reload(nid).attempt_count == 2
    assert delivery_logs(nid) == []


def test_a_pending_notification_is_still_processed(make_notification, reload):
    # The API publishes before it flips PENDING to QUEUED, so a fast worker sees PENDING.
    nid, data = make_notification(status="PENDING")

    FakeWorker(SendResult(success=True)).process_message(data)

    assert reload(nid).status == "SENT"


def test_message_for_an_unknown_notification_is_ignored(make_notification):
    _, data = make_notification()
    data["notification_id"] = str(uuid4())
    worker = FakeWorker(SendResult(success=True))

    worker.process_message(data)   # must not raise

    assert worker.sent == []


@pytest.mark.parametrize("attempts_so_far", [0, 2])
def test_send_receives_the_attempt_number(make_notification, attempts_so_far):
    _, data = make_notification(attempt_count=attempts_so_far)
    worker = FakeWorker(SendResult(success=True))

    worker.process_message(data)

    sent_data, _template = worker.sent[0]
    assert sent_data["attempt"] == attempts_so_far + 1


def test_template_is_cached_after_first_use(make_notification, fake_redis):
    _, data = make_notification()

    FakeWorker(SendResult(success=True)).process_message(data)

    assert fake_redis.get(f"template:{data['template_id']}") is not None


# --- ordering: commit first, announce second ---------------------------------------

def test_dead_is_committed_before_the_dlq_event_is_published(make_notification, monkeypatch):
    nid, data = make_notification()
    seen = {}

    def spy(**kwargs):
        with SessionLocal() as other:    # separate connection: sees committed data only
            seen["status"] = other.get(Notification, nid).status
        return True

    monkeypatch.setattr("app.workers.base_worker.publish_to_dlq", spy)

    FakeWorker(SendResult(success=False, retryable=False, error="x")).process_message(data)

    assert seen["status"] == "DEAD"


def test_dead_status_survives_a_failed_dlq_publish(make_notification, reload, dlq):
    dlq.succeed = False
    nid, data = make_notification()

    FakeWorker(SendResult(success=False, retryable=False, error="x")).process_message(data)

    assert reload(nid).status == "DEAD"


# --- a known gap, documented ----------------------------------------------------------

def test_unexpected_exception_leaves_the_notification_queued(make_notification, reload, delivery_logs):
    """KNOWN GAP: the worker logs the error and run() still stores the offset, so the
    notification stays QUEUED with no message left in Kafka. A sweeper for rows stuck in
    QUEUED would change this test."""
    nid, data = make_notification()

    ExplodingWorker(SendResult(success=True)).process_message(data)   # must not raise

    assert reload(nid).status == "QUEUED"
    assert delivery_logs(nid) == []


# --- reading messages from Kafka ---------------------------------------------------------

def test_parse_accepts_a_valid_message():
    payload = {"notification_id": "n1", "template_id": "t1", "recipient": "r1", "variables": {}}

    result = FakeWorker(None)._parse(FakeMessage(json.dumps(payload).encode()))

    assert result == payload


@pytest.mark.parametrize("raw", [
    None,
    b"this is not json",
    b"\xff\xfe\x00",
    b"[1, 2, 3]",
    b'"just a string"',
    b'{"foo": 1}',
    b'{"notification_id": "n1"}',
], ids=["no-value", "not-json", "not-utf8", "list", "string", "wrong-shape", "missing-fields"])
def test_parse_rejects_poison_messages(raw):
    with pytest.raises(ValueError):
        FakeWorker(None)._parse(FakeMessage(raw))


def test_poison_message_is_announced_as_a_pointer_not_a_copy(monkeypatch):
    calls = []
    monkeypatch.setattr(
        "app.workers.base_worker.publish_poison_to_dlq",
        lambda **kwargs: calls.append(kwargs) or True,
    )
    message = FakeMessage(b"garbage bytes", key=b"abc", partition=2, offset=41)

    FakeWorker(None)._announce_poison(message, ValueError("bad json"))

    [call] = calls
    assert call == {
        "source_topic": "notifications.push", "partition": 2, "offset": 41,
        "key": "abc", "size": len(b"garbage bytes"), "error": "bad json",
    }
    assert "garbage" not in str(call)    # the payload bytes are never copied

class FakeConsumer:
    """Hands out scripted messages, then raises KeyboardInterrupt like Ctrl+C."""
    def __init__(self, messages):
        self.messages = list(messages)
        self.subscribed = None
        self.stored = []
        self.closed = False

    def subscribe(self, topics):
        self.subscribed = topics

    def poll(self, timeout):
        if not self.messages:
            raise KeyboardInterrupt
        return self.messages.pop(0)

    def store_offsets(self, msg):
        self.stored.append(msg)

    def close(self):
        self.closed = True


class OrderSpyWorker(FakeWorker):
    def send(self, data, template):
        self.stored_when_sending = len(self.consumer.stored)
        return super().send(data, template)


def test_run_loop_survives_poison_messages_and_stores_offsets(make_notification, reload, monkeypatch):
    nid, data = make_notification()
    poison_calls = []
    monkeypatch.setattr(
        "app.workers.base_worker.publish_poison_to_dlq",
        lambda **kwargs: poison_calls.append(kwargs) or True,
    )
    worker = FakeWorker(SendResult(success=True))
    worker.topic = "notifications.push"
    worker.consumer = FakeConsumer([
        None,                                                  # poll timed out
        FakeMessage(b"garbage", offset=1),                     # poison
        FakeMessage(json.dumps(data).encode(), offset=2),      # valid
        FakeMessage(b"", offset=3, error="broker transport failure"),
    ])

    worker.run()    # ends when the fake consumer raises KeyboardInterrupt

    assert worker.consumer.subscribed == ["notifications.push"]
    assert [c["offset"] for c in poison_calls] == [1]
    assert reload(nid).status == "SENT"
    assert [m.offset() for m in worker.consumer.stored] == [1, 2]   # the error message is not stored
    assert worker.consumer.closed is True


def test_offset_is_stored_only_after_the_message_is_processed(make_notification):
    _, data = make_notification()
    worker = OrderSpyWorker(SendResult(success=True))
    worker.topic = "notifications.push"
    worker.consumer = FakeConsumer([FakeMessage(json.dumps(data).encode(), offset=5)])

    worker.run()

    assert worker.stored_when_sending == 0      # not yet stored while send() ran
    assert [m.offset() for m in worker.consumer.stored] == [5]


def test_a_failed_offset_store_does_not_crash_the_worker():
    class Rebalanced:
        def store_offsets(self, msg):
            raise KafkaException("partition was reassigned")

    worker = FakeWorker(None)
    worker.consumer = Rebalanced()

    worker._store_offset(FakeMessage(b"x"))    # must not raise


def test_poison_pointer_is_logged_when_the_dlq_publish_fails(monkeypatch, caplog):
    monkeypatch.setattr("app.workers.base_worker.publish_poison_to_dlq", lambda **kwargs: False)

    with caplog.at_level("ERROR"):
        FakeWorker(None)._announce_poison(FakeMessage(b"x", partition=2, offset=41), ValueError("bad"))

    assert "notifications.push[2]@41" in caplog.text


def test_base_worker_send_must_be_implemented_by_subclasses():
    with pytest.raises(NotImplementedError):
        BaseWorker.__new__(BaseWorker).send({}, None)