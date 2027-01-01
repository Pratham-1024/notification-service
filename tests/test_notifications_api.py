from uuid import UUID, uuid4

import pytest

from app.core.config import settings
from app.core.database import SessionLocal
from app.models.models import Notification

DEFAULT_VARIABLES = {"name": "Pratham", "order_id": "ORD-1"}


def create_notification(client, headers, template_id, channel="push",
                        recipient="device-token-0001", variables=None):
    return client.post("/notifications", headers=headers, json={
        "template_id": template_id,
        "channel": channel,
        "recipient": recipient,
        "variables": DEFAULT_VARIABLES if variables is None else variables,
    })


def set_status(db, notification_id, status, attempt_count=0):
    db.query(Notification).filter(Notification.id == UUID(notification_id)).update(
        {"status": status, "attempt_count": attempt_count}
    )
    db.commit()


# --- creating -------------------------------------------------------------

def test_create_notification_is_accepted_and_queued(client, auth_headers, push_template, publisher, reload):
    response = create_notification(client, auth_headers, push_template["id"])

    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "QUEUED"
    assert body["attempt_count"] == 0
    assert body["sent_at"] is None

    [call] = publisher.calls
    assert call["notification_id"] == body["id"]
    assert call["channel"] == "push"
    assert call["template_id"] == push_template["id"]
    assert call["recipient"] == "device-token-0001"
    assert call["variables"] == DEFAULT_VARIABLES
    assert reload(body["id"]).status == "QUEUED"


def test_notification_stays_pending_when_kafka_publish_fails(client, auth_headers, push_template, publisher, db):
    publisher.succeed = False

    response = create_notification(client, auth_headers, push_template["id"])

    assert response.status_code == 202
    assert response.json()["status"] == "PENDING"
    assert db.query(Notification).count() == 1   # saved, not lost


def test_create_with_an_unknown_template_returns_404(client, auth_headers, publisher):
    response = create_notification(client, auth_headers, str(uuid4()))

    assert response.status_code == 404
    assert publisher.calls == []


def test_create_with_a_channel_that_does_not_match_the_template_returns_400(
        client, auth_headers, push_template, publisher, db):
    response = create_notification(client, auth_headers, push_template["id"], channel="email")

    assert response.status_code == 400
    assert publisher.calls == []
    assert db.query(Notification).count() == 0


def test_create_with_an_unknown_channel_returns_422(client, auth_headers, push_template):
    response = create_notification(client, auth_headers, push_template["id"], channel="whatsapp")

    assert response.status_code == 422


def test_create_requires_authentication(client, push_template):
    response = create_notification(client, {}, push_template["id"])

    assert response.status_code == 401


def test_variables_are_optional(client, auth_headers, push_template, publisher):
    response = client.post("/notifications", headers=auth_headers, json={
        "template_id": push_template["id"], "channel": "push", "recipient": "device-1",
    })

    assert response.status_code == 202
    assert publisher.calls[0]["variables"] == {}


# --- ordering races (deterministic, using spies) -----------------------------

def test_notification_is_saved_before_it_is_published(client, auth_headers, push_template, monkeypatch):
    """A worker that receives the message must be able to find the row."""
    seen = {}

    def spy(**kwargs):
        with SessionLocal() as other:   # separate connection: sees committed data only
            row = other.get(Notification, UUID(kwargs["notification_id"]))
            seen["status"] = row.status if row else None
        return True

    monkeypatch.setattr("app.api.routes.notifications.publish_notification", spy)

    create_notification(client, auth_headers, push_template["id"])

    assert seen["status"] == "PENDING"


def test_a_fast_worker_is_not_overwritten_by_the_queued_update(
        client, auth_headers, push_template, monkeypatch, reload):
    """If a worker finishes before the API flips PENDING to QUEUED, SENT must survive."""
    def fast_worker(**kwargs):
        with SessionLocal() as other:
            other.query(Notification).filter(
                Notification.id == UUID(kwargs["notification_id"])
            ).update({"status": "SENT"})
            other.commit()
        return True

    monkeypatch.setattr("app.api.routes.notifications.publish_notification", fast_worker)

    response = create_notification(client, auth_headers, push_template["id"])

    assert response.json()["status"] == "SENT"
    assert reload(response.json()["id"]).status == "SENT"


# --- rate limiting ------------------------------------------------------------

def test_rate_limit_blocks_requests_over_the_limit(client, auth_headers, push_template, publisher, db):
    limit = settings.RATE_LIMIT_MAX_REQUESTS
    for _ in range(limit):
        assert create_notification(client, auth_headers, push_template["id"]).status_code == 202

    blocked = create_notification(client, auth_headers, push_template["id"])

    assert blocked.status_code == 429
    assert 1 <= int(blocked.headers["retry-after"]) <= settings.RATE_LIMIT_WINDOW_SECONDS
    assert db.query(Notification).count() == limit   # the blocked request saved nothing
    assert len(publisher.calls) == limit


def test_rate_limit_is_per_user(client, auth_headers, make_user, push_template):
    for _ in range(settings.RATE_LIMIT_MAX_REQUESTS):
        create_notification(client, auth_headers, push_template["id"])
    other_user = make_user("other@example.com")

    response = create_notification(client, other_user, push_template["id"])

    assert response.status_code == 202


def test_rate_limit_is_per_channel(client, auth_headers, make_template, push_template):
    email_template = make_template(name="welcome", channel="email")
    for _ in range(settings.RATE_LIMIT_MAX_REQUESTS):
        create_notification(client, auth_headers, push_template["id"])

    response = create_notification(client, auth_headers, email_template["id"], channel="email")

    assert response.status_code == 202


def test_rate_limiter_fails_open_when_redis_is_down(client, auth_headers, push_template, broken_redis):
    response = create_notification(client, auth_headers, push_template["id"])

    assert response.status_code == 202


# --- reading ------------------------------------------------------------------

def test_get_notification_returns_it_to_its_owner(client, auth_headers, push_template):
    created = create_notification(client, auth_headers, push_template["id"]).json()

    response = client.get(f"/notifications/{created['id']}", headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["id"] == created["id"]


def test_another_users_notification_looks_exactly_like_a_missing_one(
        client, auth_headers, make_user, push_template):
    created = create_notification(client, auth_headers, push_template["id"]).json()
    other_user = make_user("other@example.com")

    not_yours = client.get(f"/notifications/{created['id']}", headers=other_user)
    missing = client.get(f"/notifications/{uuid4()}", headers=other_user)

    assert not_yours.status_code == missing.status_code == 404
    assert not_yours.json() == missing.json()   # no hint that the id exists


def test_get_notification_with_a_malformed_id_returns_422(client, auth_headers):
    assert client.get("/notifications/not-a-uuid", headers=auth_headers).status_code == 422


def test_get_notification_requires_authentication(client):
    assert client.get(f"/notifications/{uuid4()}").status_code == 401


def test_list_returns_only_the_callers_notifications(client, auth_headers, make_user, push_template):
    other_user = make_user("other@example.com")
    for _ in range(2):
        create_notification(client, auth_headers, push_template["id"])
    create_notification(client, other_user, push_template["id"])

    mine = client.get("/notifications", headers=auth_headers).json()
    theirs = client.get("/notifications", headers=other_user).json()

    assert len(mine) == 2
    assert len(theirs) == 1


def test_list_paginates(client, auth_headers, push_template):
    for _ in range(3):
        create_notification(client, auth_headers, push_template["id"])

    assert len(client.get("/notifications?limit=2", headers=auth_headers).json()) == 2
    assert len(client.get("/notifications?skip=2&limit=2", headers=auth_headers).json()) == 1


def test_list_requires_authentication(client):
    assert client.get("/notifications").status_code == 401


# --- replay --------------------------------------------------------------------

def test_replay_resets_a_dead_notification_for_the_scheduler(
        client, auth_headers, push_template, db, reload):
    created = create_notification(client, auth_headers, push_template["id"]).json()
    set_status(db, created["id"], "DEAD", attempt_count=4)

    response = client.post(f"/notifications/{created['id']}/replay", headers=auth_headers)

    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "RETRYING"
    assert body["attempt_count"] == 0
    assert body["next_retry_at"] is not None
    row = reload(created["id"])
    assert (row.status, row.attempt_count) == ("RETRYING", 0)


def test_replay_never_publishes_to_kafka_itself(client, auth_headers, push_template, publisher, db):
    created = create_notification(client, auth_headers, push_template["id"]).json()
    set_status(db, created["id"], "DEAD", attempt_count=4)
    publisher.calls.clear()

    client.post(f"/notifications/{created['id']}/replay", headers=auth_headers)

    assert publisher.calls == []   # the scheduler publishes, not the endpoint


@pytest.mark.parametrize("status", ["QUEUED", "SENT", "RETRYING", "PENDING"])
def test_only_dead_notifications_can_be_replayed(client, auth_headers, push_template, db, reload, status):
    created = create_notification(client, auth_headers, push_template["id"]).json()
    set_status(db, created["id"], status, attempt_count=2)

    response = client.post(f"/notifications/{created['id']}/replay", headers=auth_headers)

    assert response.status_code == 409
    assert status in response.json()["detail"]
    assert reload(created["id"]).attempt_count == 2   # untouched


def test_replaying_twice_is_rejected_the_second_time(client, auth_headers, push_template, db):
    created = create_notification(client, auth_headers, push_template["id"]).json()
    set_status(db, created["id"], "DEAD", attempt_count=4)

    first = client.post(f"/notifications/{created['id']}/replay", headers=auth_headers)
    second = client.post(f"/notifications/{created['id']}/replay", headers=auth_headers)

    assert first.status_code == 202
    assert second.status_code == 409


def test_cannot_replay_another_users_notification(client, auth_headers, make_user, push_template, db, reload):
    created = create_notification(client, auth_headers, push_template["id"]).json()
    set_status(db, created["id"], "DEAD", attempt_count=4)
    other_user = make_user("other@example.com")

    response = client.post(f"/notifications/{created['id']}/replay", headers=other_user)

    assert response.status_code == 404
    assert reload(created["id"]).status == "DEAD"


def test_replay_unknown_notification_returns_404(client, auth_headers):
    assert client.post(f"/notifications/{uuid4()}/replay", headers=auth_headers).status_code == 404


def test_replay_requires_authentication(client):
    assert client.post(f"/notifications/{uuid4()}/replay").status_code == 401


# --- a known gap, written down as a test -------------------------------------------

@pytest.mark.xfail(reason="Idempotency-Key header is not implemented yet", strict=True)
def test_retrying_the_same_request_with_an_idempotency_key_returns_the_same_notification(
        client, auth_headers, push_template):
    headers = {**auth_headers, "Idempotency-Key": "order-123-confirmation"}

    first = create_notification(client, headers, push_template["id"])
    second = create_notification(client, headers, push_template["id"])

    assert first.json()["id"] == second.json()["id"]


def test_list_returns_newest_first(client, auth_headers, push_template):
    ids = [
        create_notification(client, auth_headers, push_template["id"]).json()["id"]
        for _ in range(3)
    ]

    listed = [n["id"] for n in client.get("/notifications", headers=auth_headers).json()]

    assert listed == list(reversed(ids))