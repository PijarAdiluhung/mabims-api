from __future__ import annotations

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

YEAR = 2026


@pytest.fixture(scope="module")
def client():
    settings = Settings(
        allowed_origins=["*"],
        rate_limit="10000/minute",
        enable_fallback=False,
        enable_computed=False,
    )
    return TestClient(create_app(settings=settings))


@pytest.fixture(scope="module")
def year_events(client):
    r = client.get(f"/api/v1/events?year={YEAR}&calendar=gregorian&include=all")
    assert r.status_code == 200
    body = r.json()
    assert body["count"] > 0
    return body["events"]


def _on_date(client, d, **params):
    query = "&".join(f"{k}={v}" for k, v in params.items())
    suffix = f"&{query}" if query else ""
    return client.get(f"/api/v1/events?date={d}{suffix}")


def test_single_day_event_is_returned(client, year_events):
    single = next(e for e in year_events if e["date_range"] is None)
    r = _on_date(client, single["gregorian"], calendar="gregorian")
    assert r.status_code == 200
    body = r.json()
    assert body["input"]["date"] == single["gregorian"]
    assert body["input"]["year"] == int(single["gregorian"][:4])
    slugs = [e["event"] for e in body["events"]]
    assert single["event"] in slugs


def test_ranged_event_matches_a_middle_day(client, year_events):
    ranged = next(e for e in year_events if e["date_range"] is not None)
    start = date.fromisoformat(ranged["date_range"]["gregorian_start"])
    end = date.fromisoformat(ranged["date_range"]["gregorian_end"])
    assert (end - start).days >= 1
    middle = (start + timedelta(days=1)).isoformat()

    r = _on_date(client, middle, calendar="gregorian")
    assert r.status_code == 200
    hits = {e["event"]: e for e in r.json()["events"]}
    assert ranged["event"] in hits
    echoed = hits[ranged["event"]]["date_range"]
    assert echoed["gregorian_start"] == ranged["date_range"]["gregorian_start"]
    assert echoed["gregorian_end"] == ranged["date_range"]["gregorian_end"]


def test_quiet_day_returns_empty_but_200(client, year_events):
    covered = set()
    for event in year_events:
        span = event["date_range"]
        if span is None:
            covered.add(event["gregorian"])
            continue
        start = date.fromisoformat(span["gregorian_start"])
        end = date.fromisoformat(span["gregorian_end"])
        while start <= end:
            covered.add(start.isoformat())
            start += timedelta(days=1)

    cursor = date(YEAR, 1, 2)
    for _ in range(366):
        if cursor.isoformat() not in covered:
            break
        cursor += timedelta(days=1)
    assert cursor.isoformat() not in covered

    r = _on_date(client, cursor.isoformat(), calendar="gregorian")
    assert r.status_code == 200
    assert r.json()["count"] == 0
    assert r.json()["events"] == []


def test_include_defaults_to_all_on_a_date(client, year_events):
    single = next(e for e in year_events if e["date_range"] is None)
    body = _on_date(client, single["gregorian"]).json()
    assert body["input"]["include"] == ["all"]


def test_include_can_be_trimmed_back_to_base(client, year_events):
    single = next(e for e in year_events if e["date_range"] is None)
    body = _on_date(client, single["gregorian"], include="").json()
    assert body["input"]["include"] is None


def test_hijri_date_input(client, year_events):
    single = next(e for e in year_events if e["date_range"] is None)
    r = _on_date(client, single["hijri"], calendar="hijri")
    assert r.status_code == 200
    body = r.json()
    assert body["input"]["date"] == single["hijri"]
    assert body["input"]["calendar"] == "hijri"
    assert single["event"] in [e["event"] for e in body["events"]]


def test_year_and_date_together_is_rejected(client):
    r = client.get("/api/v1/events?year=2026&date=2026-12-07")
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "invalid_parameter"


def test_neither_year_nor_date_is_rejected(client):
    r = client.get("/api/v1/events")
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "missing_parameter"


@pytest.mark.parametrize("value", ["07-12-2026", "2026-12-7", "20261207", "2026/12/07"])
def test_non_iso_date_is_rejected(client, value):
    r = client.get(f"/api/v1/events?date={value}")
    assert r.status_code == 400
    body = r.json()
    assert body["error"]["code"] == "invalid_date"
    assert "YYYY-MM-DD" in body["error"]["message"]


def test_impossible_gregorian_date_is_rejected(client):
    r = client.get("/api/v1/events?date=2026-02-30")
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "invalid_date"


def test_date_outside_coverage_is_empty(client):
    r = client.get("/api/v1/events?date=2099-01-01")
    assert r.status_code == 200
    assert r.json()["count"] == 0


def test_date_response_is_etagged(client, year_events):
    single = next(e for e in year_events if e["date_range"] is None)
    first = _on_date(client, single["gregorian"])
    etag = first.headers.get("etag")
    assert etag
    again = client.get(
        f"/api/v1/events?date={single['gregorian']}",
        headers={"If-None-Match": etag},
    )
    assert again.status_code == 304
    assert again.content == b""


def test_date_head_has_no_body(client, year_events):
    single = next(e for e in year_events if e["date_range"] is None)
    r = client.head(f"/api/v1/events?date={single['gregorian']}")
    assert r.status_code == 200
    assert r.content == b""


def test_date_default_calendar_is_gregorian(client):
    r = client.get("/api/v1/events?date=2026-12-07")
    assert r.status_code == 200
    assert r.json()["input"]["calendar"] == "gregorian"


def test_year_query_still_defaults_to_hijri(client):
    r = client.get("/api/v1/events?year=1448")
    assert r.status_code == 200
    assert r.json()["input"]["calendar"] == "hijri"
    assert r.json()["input"]["date"] is None
