from types import SimpleNamespace

import pytest

from app.core.config import settings
from app.services.cache import CachedTemplate
from app.workers.email_worker import EmailWorker
from app.workers.push_worker import PushWorker
from app.workers.sms_worker import SmsWorker


def build(worker_class):
    # Skip __init__: it would create a real Kafka consumer.
    return worker_class.__new__(worker_class)


class ProviderError(Exception):
    """Like the SDK exceptions: carries an HTTP status under a provider-specific name."""
    def __init__(self, attr, status):
        super().__init__(f"HTTP Error {status}")
        setattr(self, attr, status)


# --- email (SendGrid) -----------------------------------------------------------

EMAIL_TEMPLATE = CachedTemplate(id="t1", channel="email",
                                subject="Hi {{name}}", body="Order {{order_id}} confirmed")
EMAIL_DATA = {"recipient": "someone@example.com",
              "variables": {"name": "Pratham", "order_id": "ORD-1"}}


@pytest.fixture
def sendgrid(monkeypatch):
    state = SimpleNamespace(status=202, error=None, sent=[])

    class FakeClient:
        def __init__(self, api_key):
            pass

        def send(self, message):
            if state.error:
                raise state.error
            state.sent.append(message)
            return SimpleNamespace(status_code=state.status)

    monkeypatch.setattr("app.workers.email_worker.SendGridAPIClient", FakeClient)
    return state


def test_email_is_rendered_and_sent(sendgrid):
    result = build(EmailWorker).send(dict(EMAIL_DATA), EMAIL_TEMPLATE)

    assert result.success is True
    [message] = sendgrid.sent
    payload = str(message.get())
    assert "Hi Pratham" in payload
    assert "Order ORD-1 confirmed" in payload
    assert "someone@example.com" in payload


@pytest.mark.parametrize("error, retryable", [
    (ProviderError("status_code", 401), False),   # bad API key: retrying cannot help
    (ProviderError("status_code", 400), False),
    (ProviderError("status_code", 429), True),
    (ProviderError("status_code", 503), True),
    (ConnectionError("connection reset"), True),  # no HTTP status at all
], ids=["401", "400", "429", "503", "network-error"])
def test_email_exceptions_are_classified(sendgrid, error, retryable):
    sendgrid.error = error

    result = build(EmailWorker).send(dict(EMAIL_DATA), EMAIL_TEMPLATE)

    assert result.success is False
    assert result.retryable is retryable
    assert result.error


@pytest.mark.parametrize("status, retryable", [(400, False), (503, True)])
def test_email_error_responses_are_classified(sendgrid, status, retryable):
    sendgrid.status = status

    result = build(EmailWorker).send(dict(EMAIL_DATA), EMAIL_TEMPLATE)

    assert result.success is False
    assert result.retryable is retryable


def test_email_with_a_broken_template_is_permanent_and_never_sent(sendgrid):
    broken = CachedTemplate(id="t2", channel="email", subject="Hi {{ name", body="x")

    result = build(EmailWorker).send(dict(EMAIL_DATA), broken)

    assert result.success is False
    assert result.retryable is False
    assert "render" in result.error.lower()
    assert sendgrid.sent == []


# --- sms (Twilio) ------------------------------------------------------------------

SMS_TEMPLATE = CachedTemplate(id="t3", channel="sms", subject=None,
                              body="Hi {{name}}, your code is {{code}}")
SMS_DATA = {"recipient": "+15550001111",
            "variables": {"name": "Pratham", "code": "4321"}}


@pytest.fixture
def twilio(monkeypatch):
    state = SimpleNamespace(sid="SM123", error=None, created=[])

    class FakeClient:
        def __init__(self, account_sid, auth_token):
            self.messages = self

        def create(self, **kwargs):
            if state.error:
                raise state.error
            state.created.append(kwargs)
            return SimpleNamespace(sid=state.sid)

    monkeypatch.setattr("app.workers.sms_worker.Client", FakeClient)
    return state


def test_sms_is_rendered_and_sent(twilio):
    result = build(SmsWorker).send(dict(SMS_DATA), SMS_TEMPLATE)

    assert result.success is True
    [call] = twilio.created
    assert call["body"] == "Hi Pratham, your code is 4321"
    assert call["to"] == "+15550001111"
    assert call["from_"] == settings.TWILIO_FROM_NUMBER


def test_sms_without_a_message_sid_is_not_a_success(twilio):
    twilio.sid = None

    result = build(SmsWorker).send(dict(SMS_DATA), SMS_TEMPLATE)

    assert result.success is False
    assert result.retryable is False


@pytest.mark.parametrize("error, retryable", [
    (ProviderError("status", 400), False),        # e.g. invalid phone number
    (ProviderError("status", 429), True),
    (ProviderError("status", 503), True),
    (ConnectionError("connection reset"), True),
], ids=["400", "429", "503", "network-error"])
def test_sms_exceptions_are_classified(twilio, error, retryable):
    twilio.error = error

    result = build(SmsWorker).send(dict(SMS_DATA), SMS_TEMPLATE)

    assert result.success is False
    assert result.retryable is retryable


# --- push (mock with simulated failures) ----------------------------------------------

PUSH_TEMPLATE = CachedTemplate(id="t4", channel="push", subject="Order update", body="Hi {{name}}")


def push(recipient, attempt=1):
    data = {"recipient": recipient, "attempt": attempt, "variables": {"name": "Pratham"}}
    return build(PushWorker).send(data, PUSH_TEMPLATE)


def test_push_to_a_normal_device_succeeds():
    assert push("ok-device-1234567890").success is True


def test_push_permanent_failure_is_not_retryable():
    result = push("fail-permanent-1")

    assert (result.success, result.retryable) == (False, False)


def test_push_transient_failure_is_retryable():
    result = push("fail-transient-1")

    assert (result.success, result.retryable) == (False, True)


@pytest.mark.parametrize("attempt, succeeds", [(1, False), (2, False), (3, True), (4, True)])
def test_flaky_device_succeeds_from_the_third_attempt(attempt, succeeds):
    result = push("flaky-device-1", attempt=attempt)

    assert result.success is succeeds
    if not succeeds:
        assert result.retryable is True


@pytest.mark.parametrize("worker_class, topic, group", [
    (EmailWorker, "notifications.email", "email-workers"),
    (SmsWorker, "notifications.sms", "sms-workers"),
    (PushWorker, "notifications.push", "push-workers"),
])
def test_workers_listen_on_the_topic_the_producer_publishes_to(monkeypatch, worker_class, topic, group):
    captured = {}

    class FakeConsumerClass:
        def __init__(self, config):
            captured.update(config)

    monkeypatch.setattr("app.workers.base_worker.Consumer", FakeConsumerClass)

    worker = worker_class()

    assert worker.topic == topic
    assert captured["group.id"] == group
    assert captured["enable.auto.offset.store"] is False   # offsets are stored only after processing


def test_sms_with_a_broken_template_is_permanent_and_never_sent(twilio):
    broken = CachedTemplate(id="t5", channel="sms", subject=None, body="Hi {{ name")

    result = build(SmsWorker).send(dict(SMS_DATA), broken)

    assert (result.success, result.retryable) == (False, False)
    assert twilio.created == []


def test_push_with_a_broken_template_is_permanent():
    broken = CachedTemplate(id="t6", channel="push", subject="Hi {{ name", body="x")
    data = {"recipient": "device-1", "attempt": 1, "variables": {}}

    result = build(PushWorker).send(data, broken)

    assert (result.success, result.retryable) == (False, False)