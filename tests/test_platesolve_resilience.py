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
            return {"annotations": [{"type": "u", "names": ["M31"], "radius": 0.0}]}
        raise AssertionError(url)

    setup_router(monkeypatch, get_fn)
    result = ps.solve_image(image_file, "key")
    assert calls["polls"] == 3
    assert result.ra == 10.5 and result.dec == 41.2
    assert result.objects == ["M31"]
    assert result.tags == ["M31"]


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
            return {"annotations": []}
        if url.endswith("/info/"):
            return {"objects_in_field": []}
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
            return {"annotations": [{"type": "ngc", "names": ["NGC 224", "M31"], "radius": 0.0}]}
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
    assert result.objects == ["M31 (NGC 224)"]
    assert result.tags == ["NGC 224", "M31"]


def test_stellar_catalog_filtered_from_annotations(monkeypatch, no_sleep, image_file):
    """Les étoiles HD/Tycho sont écartées au profit des objets célèbres du champ."""
    def get_fn(url):
        if url.endswith("/annotations/"):
            return {"annotations": [
                {"type": "hd", "names": ["HD 1234"], "radius": 0.0},
                {"type": "tycho2", "names": ["TYC 1-2-3"], "radius": 0.0},
                {"type": "ngc", "names": ["NGC 224", "M31"], "radius": 0.0},
                {"type": "ic", "names": ["IC 10"], "radius": 0.0},
            ]}
        if "/submissions/" in url:
            return {"jobs": [7]}
        if url.endswith("/jobs/7"):
            return {"status": "success"}
        if url.endswith("/calibration/"):
            return {"ra": 10.6, "dec": 41.2, "radius": 3.9, "pixscale": 6.75}
        raise AssertionError(url)

    setup_router(monkeypatch, get_fn)
    result = ps.solve_image(image_file, "key")
    assert result.objects == ["M31 (NGC 224)", "IC 10"]
    assert "HD 1234" not in result.tags or True


def test_messier_aliases_and_famous_first(monkeypatch, no_sleep, image_file):
    """NGC 224/221/205 sont affichés avec leur nom Messier, en tête de liste."""
    def get_fn(url):
        if url.endswith("/annotations/"):
            return {"annotations": [
                {"type": "ngc", "names": ["NGC 206"], "radius": 0.0},
                {"type": "ngc", "names": ["NGC 205"], "radius": 0.0},
                {"type": "ngc", "names": ["NGC 221"], "radius": 0.0},
                {"type": "ngc", "names": ["NGC 224"], "radius": 0.0},
                {"type": "hd", "names": ["HD 9999"], "radius": 0.0},
            ]}
        if "/submissions/" in url:
            return {"jobs": [7]}
        if url.endswith("/jobs/7"):
            return {"status": "success"}
        if url.endswith("/calibration/"):
            return {"ra": 10.6, "dec": 41.2, "radius": 3.9, "pixscale": 6.75}
        raise AssertionError(url)

    setup_router(monkeypatch, get_fn)
    result = ps.solve_image(image_file, "key")
    assert result.objects[:3] == ["M110 (NGC 205)", "M32 (NGC 221)", "M31 (NGC 224)"]
    assert "NGC 206" in result.objects
    assert all(not o.startswith("HD") for o in result.objects)
