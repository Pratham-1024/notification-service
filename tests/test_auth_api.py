import pytest

from app.models.models import User
from app.core.security import create_access_token


def test_register_returns_201_without_password_fields(client):
    response = client.post(
        "/auth/register", json={"email": "a@example.com", "password": "secret123"}
    )

    assert response.status_code == 201
    body = response.json()
    assert body["email"] == "a@example.com"
    assert body["is_active"] is True
    assert "password" not in body
    assert "hashed_password" not in body


def test_register_stores_a_hash_not_the_password(client, db):
    client.post("/auth/register", json={"email": "a@example.com", "password": "secret123"})

    user = db.query(User).filter(User.email == "a@example.com").first()

    assert user is not None
    assert user.hashed_password != "secret123"
    assert user.hashed_password.startswith("$2")   # bcrypt


def test_register_duplicate_email_returns_400(client):
    payload = {"email": "a@example.com", "password": "secret123"}

    assert client.post("/auth/register", json=payload).status_code == 201
    assert client.post("/auth/register", json=payload).status_code == 400


@pytest.mark.parametrize("payload", [
    {"email": "a@example.com"},
    {"password": "secret123"},
    {},
], ids=["no-password", "no-email", "empty"])
def test_register_rejects_incomplete_payloads(client, payload):
    assert client.post("/auth/register", json=payload).status_code == 422


def test_login_returns_a_bearer_token(client):
    creds = {"email": "a@example.com", "password": "secret123"}
    client.post("/auth/register", json=creds)

    response = client.post("/auth/login", json=creds)

    assert response.status_code == 200
    assert response.json()["token_type"] == "bearer"
    assert response.json()["access_token"]


def test_login_with_wrong_password_returns_401(client, make_user):
    make_user("a@example.com")

    response = client.post(
        "/auth/login", json={"email": "a@example.com", "password": "wrong"}
    )

    assert response.status_code == 401


def test_login_errors_do_not_reveal_whether_the_email_exists(client, make_user):
    make_user("real@example.com")

    wrong_password = client.post(
        "/auth/login", json={"email": "real@example.com", "password": "nope"}
    )
    unknown_email = client.post(
        "/auth/login", json={"email": "ghost@example.com", "password": "secret123"}
    )

    assert wrong_password.status_code == unknown_email.status_code == 401
    assert wrong_password.json() == unknown_email.json()


def test_me_returns_the_current_user(client, auth_headers):
    response = client.get("/auth/me", headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["email"] == "user@example.com"


def test_me_without_a_token_returns_401(client):
    assert client.get("/auth/me").status_code == 401


def test_me_with_a_garbage_token_returns_401(client):
    response = client.get("/auth/me", headers={"Authorization": "Bearer not.a.token"})

    assert response.status_code == 401


def test_me_rejects_a_valid_token_for_a_deleted_user(client, db, auth_headers):
    db.query(User).filter(User.email == "user@example.com").delete()
    db.commit()

    response = client.get("/auth/me", headers=auth_headers)

    assert response.status_code == 401

@pytest.mark.parametrize("email", ["banana", "no-at-sign.com", "a@", "@example.com", ""])
def test_register_rejects_invalid_email_addresses(client, email):
    response = client.post("/auth/register", json={"email": email, "password": "secret123"})

    assert response.status_code == 422


@pytest.mark.parametrize("claims", [
    {},                      # validly signed, but no subject
    {"sub": "not-a-uuid"},   # subject is not a UUID
    {"sub": 12345},          # subject has the wrong type
], ids=["no-sub", "sub-not-a-uuid", "sub-wrong-type"])
def test_me_rejects_validly_signed_tokens_with_a_bad_subject(client, claims):
    token = create_access_token(claims)

    response = client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401