from __future__ import annotations

import io
import sqlite3
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.hilal import astrocache
from app.main import create_app

OLD_SCHEMA = """
CREATE TABLE astro (
  evening TEXT NOT NULL,
  kind    TEXT NOT NULL,
  ephem   TEXT NOT NULL,
  dtype   TEXT NOT NULL,
  shape   TEXT,
  data    BLOB NOT NULL,
  PRIMARY KEY (evening, kind, ephem)
)
"""

NEW_SCHEMA = """
CREATE TABLE astro (
  evening TEXT NOT NULL,
  kind    TEXT NOT NULL,
  ephem   TEXT NOT NULL,
  dtype   TEXT NOT NULL,
  shape   TEXT NOT NULL,
  data    BLOB NOT NULL,
  PRIMARY KEY (evening, kind, ephem)
)
"""


def _build_db(path, schema, *, null_row=False):
    conn = sqlite3.connect(str(path))
    conn.execute(schema)
    if null_row:
        conn.execute(
            "INSERT INTO astro (evening, kind, ephem, dtype, shape, data) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("2026-12-09", "sites25:alt", "de440s", "float64", None, b"\x00" * 8),
        )
    conn.commit()
    conn.close()


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    """Point the cache at a temp file and keep every network path out of the way."""
    monkeypatch.setenv("MABIMS_ASTROCACHE", str(tmp_path / "astro.sqlite"))
    monkeypatch.delenv("MABIMS_ASTROCACHE_REFRESH", raising=False)
    monkeypatch.setenv("MABIMS_ASTROCACHE_URL", "http://127.0.0.1:9/unreachable.sqlite")
    monkeypatch.setenv("MABIMS_DISABLE_IMAGEPACK", "1")
    monkeypatch.setattr(astrocache, "_schema_checked", False, raising=False)
    monkeypatch.setattr(astrocache, "_last_refresh_at", None, raising=False)
    monkeypatch.setattr(astrocache, "_fp_refetch_exhausted", False, raising=False)
    monkeypatch.setattr(astrocache, "_size_refetch_exhausted", False, raising=False)
    astrocache._read_conn.cache_clear()
    astrocache._write_conn_cache.clear()
    yield
    astrocache._read_conn.cache_clear()
    astrocache._write_conn_cache.clear()


def test_schema_check_distinguishes_old_and_current(isolated, tmp_path):
    old = tmp_path / "old.sqlite"
    new = tmp_path / "new.sqlite"
    _build_db(old, OLD_SCHEMA)
    _build_db(new, NEW_SCHEMA)
    assert astrocache._schema_is_current(old) is False
    assert astrocache._schema_is_current(new) is True


def test_load_treats_a_null_shape_as_a_miss(isolated, tmp_path):
    astrocache.cache_path().parent.mkdir(parents=True, exist_ok=True)
    _build_db(astrocache.cache_path(), OLD_SCHEMA, null_row=True)
    astrocache._read_conn.cache_clear()

    assert astrocache.load(date(2026, 12, 9), "sites25:alt") is None


def test_ensure_file_refetches_a_stale_schema(isolated, tmp_path, monkeypatch):
    calls = []

    def fake_download():
        calls.append(1)
        return False

    monkeypatch.setattr(astrocache, "_download_once", fake_download)
    astrocache.cache_path().parent.mkdir(parents=True, exist_ok=True)
    _build_db(astrocache.cache_path(), OLD_SCHEMA)

    astrocache._ensure_file()

    assert calls == [1]
    # Once per process, so a permanent failure cannot hammer the artifact.
    astrocache._ensure_file()
    assert calls == [1]


def test_ensure_file_accepts_a_current_schema(isolated, tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(astrocache, "_download_once", lambda: calls.append(1) or False)
    astrocache.cache_path().parent.mkdir(parents=True, exist_ok=True)
    _build_db(astrocache.cache_path(), NEW_SCHEMA)

    astrocache._ensure_file()

    assert calls == []


def test_hilal_map_serves_the_pack_without_computing(isolated, tmp_path, monkeypatch):
    """A broken astro cache must not matter when the PNG is already rendered."""
    from PIL import Image

    import app.main as main_module

    images = tmp_path / "images"
    (images / "map").mkdir(parents=True)
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), (12, 34, 56)).save(buf, format="PNG")
    png = buf.getvalue()
    (images / "map" / "1448-02.png").write_bytes(png)
    monkeypatch.setenv("MABIMS_IMAGES_DIR", str(images))

    astrocache.cache_path().parent.mkdir(parents=True, exist_ok=True)
    _build_db(astrocache.cache_path(), OLD_SCHEMA, null_row=True)
    astrocache._read_conn.cache_clear()

    def explode(*_args, **_kwargs):
        raise AssertionError("astronomy should not run when the pack has the image")

    monkeypatch.setattr(main_module, "sighting_on_date", explode)

    client = TestClient(
        create_app(
            settings=Settings(
                allowed_origins=["*"],
                rate_limit="10000/minute",
                enable_fallback=False,
                enable_computed=False,
            )
        )
    )
    r = client.get("/api/v1/hilal/map?month=2&year=1448")

    assert r.status_code == 200
    assert r.headers["content-type"] == "image/png"
    assert r.content == png


def test_hilal_viz_falls_through_when_no_pack_image(isolated, tmp_path, monkeypatch):
    """Without a cached image the endpoint still works, it just computes."""
    import app.main as main_module

    images = tmp_path / "images"
    images.mkdir()
    monkeypatch.setenv("MABIMS_IMAGES_DIR", str(images))

    astrocache.cache_path().parent.mkdir(parents=True, exist_ok=True)
    _build_db(astrocache.cache_path(), OLD_SCHEMA, null_row=True)
    astrocache._read_conn.cache_clear()

    called = []

    def fake_sighting(evening_date):
        called.append(evening_date)
        raise RuntimeError("live compute reached")

    monkeypatch.setattr(main_module, "sighting_on_date", fake_sighting)

    client = TestClient(
        create_app(
            settings=Settings(
                allowed_origins=["*"],
                rate_limit="10000/minute",
                enable_fallback=False,
                enable_computed=False,
            )
        )
    )
    r = client.get("/api/v1/hilal/viz?month=2&year=1448")

    assert called, "expected the request to reach the ephemeris"
    assert r.status_code == 503
    assert r.json()["error"]["code"] == "computation_unavailable"
