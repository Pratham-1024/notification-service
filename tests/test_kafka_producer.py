import json

import pytest

from app.services import kafka_producer


class FakeKafkaMessage:
    def __init__(self, topic):
        self._topic = topic

    def topic(self):
        return self._topic

    def partition(self):
        return 0


class FakeProducer:
    """Stands in for confluent_kafka.Producer. Delivery reports fire inside flush()."""
    def __init__(self):
        self.sent = []
        self.pending = []
        self.delivery_error = None    # set to make the broker report a failure
        self.unflushed = 0            # flush() return value: messages still undelivered
        self.produce_error = None     # set to make produce() itself raise
        self.flush_timeout = None

    def produce(self, topic, key, value, callback):
        if self.produce_error:
            raise self.produce_error
        self.sent.append({"topic": topic, "key": key, "value": json.loads(value)})
        self.pending.append((callback, topic))

    def flush(self, timeout):
        self.flush_timeout = timeout
        if self.unflushed == 0:
            for callback, topic in self.pending:
                if self.delivery_error:
                    callback(self.delivery_error, None)
                else:
                    callback(None, FakeKafkaMessage(topic))
        self.pending = []
        return self.unflushed


@pytest.fixture
def fake_producer(monkeypatch):
    fake = FakeProducer()
    monkeypatch.setattr(kafka_producer, "producer", fake)
    return fake


def publish(**overrides):
    args = dict(notification_id="n1", channel="push", template_id="t1",
                recipient="device-1", variables={"name": "Pratham"})
    args.update(overrides)
    return kafka_producer.publish_notification(**args)


def test_notification_is_sent_to_the_channel_topic_keyed_by_id(fake_producer):
    assert publish() is True

    [sent] = fake_producer.sent
    assert sent["topic"] == "notifications.push"
    assert sent["key"] == "n1"
    assert sent["value"] == {
        "notification_id": "n1", "channel": "push", "template_id": "t1",
        "recipient": "device-1", "variables": {"name": "Pratham"},
    }


def test_each_channel_has_its_own_topic(fake_producer):
    publish(channel="email")
    publish(channel="sms")

    assert [s["topic"] for s in fake_producer.sent] == [
        "notifications.email", "notifications.sms",
    ]


def test_flush_is_bounded_by_a_timeout(fake_producer):
    publish()

    assert fake_producer.flush_timeout == kafka_producer.FLUSH_TIMEOUT_SECONDS
    assert fake_producer.flush_timeout > 0


def test_a_delivery_failure_is_reported_as_false(fake_producer):
    fake_producer.delivery_error = "Local: Message timed out"

    assert publish() is False


def test_a_flush_timeout_is_reported_as_false(fake_producer):
    fake_producer.unflushed = 1

    assert publish() is False


def test_an_exception_while_producing_is_reported_as_false(fake_producer):
    fake_producer.produce_error = BufferError("local queue is full")

    assert publish() is False


def test_dlq_event_carries_ids_and_reason_but_no_payload(fake_producer):
    ok = kafka_producer.publish_to_dlq(
        notification_id="n1", channel="push", template_id="t1",
        attempts=4, reason="retries_exhausted", error="provider down",
    )

    assert ok is True
    [sent] = fake_producer.sent
    assert sent["topic"] == "notifications.dlq"
    assert sent["key"] == "n1"
    event = sent["value"]
    assert event["reason"] == "retries_exhausted"
    assert event["attempts"] == 4
    assert event["error"] == "provider down"
    assert "failed_at" in event
    assert "recipient" not in event and "variables" not in event


def test_poison_event_is_a_pointer_with_a_deterministic_key(fake_producer):
    ok = kafka_producer.publish_poison_to_dlq(
        source_topic="notifications.push", partition=2, offset=41,
        key="abc", size=16, error="bad json",
    )

    assert ok is True
    [sent] = fake_producer.sent
    assert sent["topic"] == "notifications.dlq"
    assert sent["key"] == "notifications.push:2:41"
    event = sent["value"]
    assert event["reason"] == "poison_message"
    assert (event["partition"], event["offset"], event["size"]) == (2, 41, 16)