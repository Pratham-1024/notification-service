import os

# These must be set BEFORE anything from `app` is imported, because the app
# creates its settings and database engine at import time.
TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql://postgres:password@localhost:5433/notification_test",
)
assert TEST_DATABASE_URL.rsplit("/", 1)[-1].endswith("_test"), (
    "Refusing to run: the test database name must end in _test"
)

os.environ.update({
    "DATABASE_URL": TEST_DATABASE_URL,
    "REDIS_URL": "redis://localhost:6379/15",
    "SECRET_KEY": "test-secret-key",
    "ALGORITHM": "HS256",
    "ACCESS_TOKEN_EXPIRE_MINUTES": "30",
    "KAFKA_BOOTSTRAP_SERVERS": "localhost:1",   # unreachable on purpose
    "APP_NAME": "Notification Service (test)",
    "DEBUG": "false",
    "SENDGRID_API_KEY": "SG.test",
    "SENDGRID_FROM_EMAIL": "test@example.com",
    "TWILIO_ACCOUNT_SID": "ACtest",
    "TWILIO_AUTH_TOKEN": "test",
    "TWILIO_FROM_NUMBER": "+10000000000",
})

from datetime import datetime
from uuid import UUID, uuid4

import fakeredis
import pytest
import redis
from fastapi.testclient import TestClient

from app.core.database import Base, SessionLocal, engine
from app.main import app
from app.models.models import DeliveryLog, Notification, Template, User


# --- database -----------------------------------------------------------

@pytest.fixture(scope="session", autouse=True)
def create_schema():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield
    Base.metadata.drop_all(bind=engine)


@pytest.fixture(autouse=True)
def clean_tables():
    """Every test ends with empty tables, so tests cannot affect each other."""
    yield
    with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())


@pytest.fixture
def db():
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def reload(db):
    """Fresh read of a notification, ignoring anything this session cached."""
    def _reload(notification_id):
        if isinstance(notification_id, str):
            notification_id = UUID(notification_id)
        db.expire_all()
        return db.get(Notification, notification_id)
    return _reload


@pytest.fixture
def delivery_logs(db):
    def _logs(notification_id):
        if isinstance(notification_id, str):
            notification_id = UUID(notification_id)
        db.expire_all()
        return (
            db.query(DeliveryLog)
            .filter(DeliveryLog.notification_id == notification_id)
            .order_by(DeliveryLog.attempted_at)
            .all()
        )
    return _logs


# --- fakes for Redis and Kafka -------------------------------------------

@pytest.fixture(autouse=True)
def fake_redis(monkeypatch):
    fake = fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)
    monkeypatch.setattr("app.services.rate_limiter.redis_client", fake)
    monkeypatch.setattr("app.services.cache.redis_client", fake)
    return fake


class BrokenRedis:
    """Every command raises RedisError, like a Redis server that is down."""
    def __getattr__(self, name):
        def fail(*args, **kwargs):
            raise redis.RedisError("redis is down")
        return fail


@pytest.fixture
def broken_redis(monkeypatch):
    broken = BrokenRedis()
    monkeypatch.setattr("app.services.rate_limiter.redis_client", broken)
    monkeypatch.setattr("app.services.cache.redis_client", broken)
    return broken


class FakePublisher:
    """Records calls. Set .succeed = False to simulate Kafka being down."""
    def __init__(self):
        self.calls = []
        self.succeed = True

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        return self.succeed


@pytest.fixture(autouse=True)
def publisher(monkeypatch):
    fake = FakePublisher()
    monkeypatch.setattr("app.api.routes.notifications.publish_notification", fake)
    return fake


@pytest.fixture(autouse=True)
def dlq(monkeypatch):
    fake = FakePublisher()
    monkeypatch.setattr("app.workers.base_worker.publish_to_dlq", fake)
    return fake


@pytest.fixture(autouse=True)
def scheduler_publisher(monkeypatch):
    fake = FakePublisher()
    monkeypatch.setattr("app.workers.retry_scheduler.publish_notification", fake)
    return fake


# --- API helpers ---------------------------------------------------------

@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def make_user(client):
    """Registers a user and returns auth headers. Call it twice for two users."""
    def _make(email="user@example.com", password="secret123"):
        client.post("/auth/register", json={"email": email, "password": password})
        r = client.post("/auth/login", json={"email": email, "password": password})
        return {"Authorization": f"Bearer {r.json()['access_token']}"}
    return _make


@pytest.fixture
def auth_headers(make_user):
    return make_user()


@pytest.fixture
def make_template(client, auth_headers):
    def _make(name="order_push", channel="push", subject="Order update",
              body="Hi {{name}}, order {{order_id}} shipped"):
        response = client.post("/templates", headers=auth_headers, json={
            "name": name, "channel": channel, "subject": subject, "body": body,
        })
        assert response.status_code == 201, response.text
        return response.json()
    return _make


@pytest.fixture
def push_template(make_template):
    return make_template()


# --- direct database rows, for worker and scheduler tests ------------------

@pytest.fixture
def make_notification(db):
    """Inserts one user and template, then notifications on demand.
    Returns (notification_id, kafka_message_data)."""
    user = User(email="worker@example.com", hashed_password="not-a-real-hash")
    template = Template(name="worker_template", channel="push",
                        subject="Update", body="Hi {{name}}")
    db.add_all([user, template])
    db.commit()

    def _make(status="QUEUED", attempt_count=0, recipient="device-abc",
              created_at=None, next_retry_at=None):
        notification = Notification(
            user_id=user.id,
            template_id=template.id,
            channel="push",
            recipient=recipient,
            variables={"name": "Pratham"},
            status=status,
            attempt_count=attempt_count,
            next_retry_at=next_retry_at,
            idempotency_key=str(uuid4()),
            created_at=created_at or datetime.utcnow(),
        )
        db.add(notification)
        db.commit()
        data = {
            "notification_id": str(notification.id),
            "template_id": str(template.id),
            "channel": "push",
            "recipient": recipient,
            "variables": {"name": "Pratham"},
        }
        return notification.id, data
    return _make