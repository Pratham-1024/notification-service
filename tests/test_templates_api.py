from uuid import uuid4


def test_create_template_returns_201_with_details(client, auth_headers):
    response = client.post("/templates", headers=auth_headers, json={
        "name": "welcome", "channel": "email",
        "subject": "Welcome", "body": "Hello {{name}}",
    })

    assert response.status_code == 201
    body = response.json()
    assert body["id"]
    assert body["name"] == "welcome"
    assert body["channel"] == "email"
    assert body["body"] == "Hello {{name}}"


def test_create_template_requires_authentication(client):
    response = client.post("/templates", json={
        "name": "welcome", "channel": "email", "subject": "s", "body": "b",
    })

    assert response.status_code == 401


def test_create_template_with_a_duplicate_name_returns_400(client, auth_headers, make_template):
    make_template(name="welcome", channel="email")

    response = client.post("/templates", headers=auth_headers, json={
        "name": "welcome", "channel": "email", "subject": "s", "body": "b",
    })

    assert response.status_code == 400


def test_create_template_with_an_unknown_channel_returns_422(client, auth_headers):
    response = client.post("/templates", headers=auth_headers, json={
        "name": "x", "channel": "whatsapp", "subject": "s", "body": "b",
    })

    assert response.status_code == 422


def test_list_templates_returns_everything_created(client, auth_headers, make_template):
    make_template(name="one")
    make_template(name="two")

    response = client.get("/templates", headers=auth_headers)

    assert response.status_code == 200
    assert {t["name"] for t in response.json()} == {"one", "two"}


def test_list_templates_paginates(client, auth_headers, make_template):
    for name in ("a", "b", "c"):
        make_template(name=name)

    first_page = client.get("/templates?limit=2", headers=auth_headers).json()
    second_page = client.get("/templates?skip=2&limit=2", headers=auth_headers).json()
    past_the_end = client.get("/templates?skip=3", headers=auth_headers).json()

    assert len(first_page) == 2
    assert len(second_page) == 1
    assert past_the_end == []


def test_get_template_by_id(client, auth_headers, make_template):
    created = make_template(name="welcome", channel="email")

    response = client.get(f"/templates/{created['id']}", headers=auth_headers)

    assert response.status_code == 200
    assert response.json() == created


def test_get_unknown_template_returns_404(client, auth_headers):
    response = client.get(f"/templates/{uuid4()}", headers=auth_headers)

    assert response.status_code == 404


def test_get_template_with_a_malformed_id_returns_422(client, auth_headers):
    response = client.get("/templates/not-a-uuid", headers=auth_headers)

    assert response.status_code == 422


def test_list_order_is_stable_after_an_update(client, auth_headers, make_template, db):
    from app.models.models import Template
    for name in ("first", "second", "third"):
        make_template(name=name)

    db.query(Template).filter(Template.name == "first").update({"body": "edited"})
    db.commit()

    names = [t["name"] for t in client.get("/templates", headers=auth_headers).json()]

    assert names == ["first", "second", "third"]