def test_health_endpoint_responds(client):
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json()["status"] == "healthy"


def test_openapi_schema_declares_bearer_auth(client):
    response = client.get("/openapi.json")

    assert response.status_code == 200
    schema = response.json()
    assert "BearerAuth" in schema["components"]["securitySchemes"]
    assert "/notifications" in schema["paths"]


def test_openapi_schema_is_cached_between_requests(client):
    first = client.get("/openapi.json").json()
    second = client.get("/openapi.json").json()

    assert first == second