"""La consultation des résultats survit aux coupures réseau brèves."""
from __future__ import annotations

import pytest

import astrostack.platesolve as ps


class FakeResp:
    def __init__(self, payload=None, text=""):
        self._payload = payload
        self.text = text
        self.status_code = 200

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class FakeSession:
    def post(self, url, data=None, files=None, timeout=None):
        if url.endswith("/login"):
            return FakeResp({"status": "success", "session": "sess"})
        return FakeResp({"status": "success", "subid": 42})

    def get(self, url, timeout=None):
        raise AssertionError("remplacé par setup_router")


def setup_router(monkeypatch, get_fn):
    monkeypatch.setattr(ps.requests, "Session", FakeSession)
    monkeypatch.setattr(FakeSession, "get", lambda self, url, timeout=None: FakeResp(get_fn(url)))


@pytest.fixture
def image_file(tmp_path):
    p = tmp_path / "preview.jpg"
    p.write_bytes(b"jpeg")
    return str(p)


@pytest.fixture
def no_sleep(monkeypatch):
    monkeypatch.setattr(ps.time, "sleep", lambda s: None)


def test_polling_survives_transient_failures(monkeypatch, no_sleep, image_file):
    calls = {"polls": 0}

    def get_fn(url):
        if "/submissions/" in url:
            calls["polls"] += 1
            if calls["polls"] <= 2:
                raise ps.requests.ConnectionError("coupure simulée")
            return {"jobs": [7]}
        if url.endswith("/jobs/7"):
            return {"status": "success"}
        if url.endswith("/calibration/"):
            return {"ra": 10.5, "dec": 41.2, "radius": 1.0, "pixscale": 2.0}
        if url.endswith("/annotations/"):
            return {"objects": ["M31"], "tags": [{"name": "galaxie"}]}
        raise AssertionError(url)

    setup_router(monkeypatch, get_fn)
    result = ps.solve_image(image_file, "key")
    assert calls["polls"] == 3
    assert result.ra == 10.5 and result.dec == 41.2
    assert result.objects == ["M31"]
    assert result.tags == ["galaxie"]


def test_illisible_response_retried_then_success(monkeypatch, no_sleep, image_file):
    calls = {"n": 0}

    def get_fn(url):
        if "/submissions/" in url:
            calls["n"] += 1
            if calls["n"] == 1:
                return None  # réponse vide (réseau mobile capricieux)
            return {"jobs": [7]}
        if url.endswith("/jobs/7"):
            return {"status": "success"}
        if url.endswith("/calibration/"):
            return {"ra": 1.0, "dec": 2.0, "radius": 1.0, "pixscale": 2.0}
        if url.endswith("/annotations/"):
            return {"objects": [], "tags": []}
        raise AssertionError(url)

    setup_router(monkeypatch, get_fn)
    result = ps.solve_image(image_file, "key")
    assert calls["n"] == 2
    assert result.ra == 1.0


def test_deadline_message_mentions_submission(monkeypatch, no_sleep, image_file):
    now = {"t": 0.0}

    def fake_time():
        now["t"] += 10.0
        return now["t"]

    monkeypatch.setattr(ps.time, "time", fake_time)

    def get_fn(url):
        raise ps.requests.ConnectionError("réseau coupé")

    setup_router(monkeypatch, get_fn)
    with pytest.raises(ps.PlateSolveError, match="submission 42"):
        ps.solve_image(image_file, "key")


def test_annotations_arrive_late(monkeypatch, no_sleep, image_file):
    """Les annotations sont générées après le succès du job : on attend qu'elles arrivent."""
    calls = {"n": 0}

    def get_fn(url):
        if url.endswith("/annotations/"):
            calls["n"] += 1
            if calls["n"] <= 2:
                return {}
            return {"objects": {"M31": [100, 200]}, "tags": [{"name": "M31"}]}
        if "/submissions/" in url:
            return {"jobs": [7]}
        if url.endswith("/jobs/7"):
            return {"status": "success"}
        if url.endswith("/calibration/"):
            return {"ra": 9.75, "dec": 41.5, "radius": 3.9, "pixscale": 6.75}
        raise AssertionError(url)

    setup_router(monkeypatch, get_fn)
    result = ps.solve_image(image_file, "key")
    assert calls["n"] == 3
    assert "M31" in result.objects
    assert result.tags == ["M31"]
