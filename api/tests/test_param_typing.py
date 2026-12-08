from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


@pytest.fixture(scope="module")
def client():
    settings = Settings(
        allowed_origins=["*"],
        rate_limit="10000/minute",
        enable_fallback=False,
        enable_computed=False,
    )
    return TestClient(create_app(settings=settings))


@pytest.mark.parametrize(
    "path,params",
    [
        ("/api/v1/month", "year=1446&month=3"),
        ("/api/v1/year", "year=1446"),
        ("/api/v1/hilal/info", "year=1448&month=6"),
        ("/api/v1/hilal/viz", "year=1448&month=6"),
        ("/api/v1/hilal/map", "year=1448&month=6"),
    ],
)
def test_missing_int_param_keeps_envelope(client, path, params):
    r = client.get(path)
    assert r.status_code == 400
    body = r.json()
    assert body["error"]["code"] == "missing_parameter"
    assert "query parameter" in body["error"]["message"]

    ok = client.get(f"{path}?{params}")
    assert ok.status_code == 200


@pytest.mark.parametrize(
    "path,name",
    [
        ("/api/v1/month?year=abc&month=3", "year"),
        ("/api/v1/month?year=1446&month=abc", "month"),
        ("/api/v1/year?year=abc", "year"),
        ("/api/v1/hilal/info?year=abc&month=6", "year"),
        ("/api/v1/hilal/viz?year=1448&month=abc", "month"),
        ("/api/v1/hilal/map?year=1448&month=abc", "month"),
    ],
)
def test_non_integer_param_keeps_code_and_message(client, path, name):
    r = client.get(path)
    assert r.status_code == 400
    body = r.json()
    assert body["error"]["code"] == f"invalid_{name}"
    assert "must be an integer" in body["error"]["message"]


def _query_params(schema, path):
    """Resolve parameters for a path, following $ref into components."""
    components = schema.get("components", {}).get("parameters", {})
    resolved = []
    for param in schema["paths"][path]["get"]["parameters"]:
        if "$ref" in param:
            resolved.append(components[param["$ref"].split("/")[-1]])
        else:
            resolved.append(param)
    return {param["name"]: param for param in resolved}


def test_params_are_documented_as_integers(client):
    schema = client.get("/openapi.json").json()
    checked = 0
    for path in ("/api/v1/month", "/api/v1/year", "/api/v1/hilal/info"):
        for name, param in _query_params(schema, path).items():
            if name in {"year", "month"}:
                assert param["schema"]["type"] == "integer", (path, param)
                assert param["required"] is True, (path, param)
                checked += 1
    assert checked >= 4


def _schema_types(param):
    """Types a parameter accepts, unwrapping the anyOf Pydantic emits for Optional."""
    schema = param["schema"]
    if "type" in schema:
        return {schema["type"]}
    return {option.get("type") for option in schema.get("anyOf", [])}


def test_events_year_param_is_optional_integer(client):
    schema = client.get("/openapi.json").json()
    params = _query_params(schema, "/api/v1/events")
    assert _schema_types(params["year"]) == {"integer", "null"}
    assert params["year"]["required"] is False
    assert params["date"]["required"] is False
