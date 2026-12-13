import pytest
from fastapi.testclient import TestClient
from app.main import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "test.db"))
    monkeypatch.delenv("API_KEY", raising=False)
    return TestClient(app)


def ev(start="10:00", end="11:00", cal="room-a", **extra):
    return {"calendar_id": cal, "title": "Meet", "start": f"2027-01-10T{start}:00+05:30",
            "end": f"2027-01-10T{end}:00+05:30", **extra}


def test_create_and_read(client):
    r = client.post("/events", json=ev())
    assert r.status_code == 201
    assert r.json()["start"].startswith("2027-01-10T04:30")
    assert client.get(f"/events/{r.json()['id']}").status_code == 200


@pytest.mark.parametrize("start,end", [("10:30", "11:30"), ("09:30", "10:30"),
                                       ("10:15", "10:45"), ("09:00", "12:00"), ("10:00", "11:00")])
def test_overlaps_rejected(client, start, end):
    client.post("/events", json=ev())
    r = client.post("/events", json=ev(start, end))
    assert r.status_code == 409 and r.json()["error"]["code"] == "time_conflict"


def test_back_to_back_and_other_calendar_allowed(client):
    for body in (ev(), ev("11:00", "12:00"), ev("09:00", "10:00"), ev(cal="room-b")):
        assert client.post("/events", json=body).status_code == 201


def test_conflict_across_timezones(client):
    client.post("/events", json=ev())
    body = ev(start="10:00") | {"start": "2027-01-10T04:45:00Z", "end": "2027-01-10T05:00:00Z"}
    assert client.post("/events", json=body).status_code == 409


@pytest.mark.parametrize("body", [
    ev("11:00", "10:00"), ev("10:00", "10:00"), ev(cal="  "), ev(oops=1),
    ev() | {"start": "2027-01-10T10:00:00"}, ev() | {"end": "2027-02-10T10:00:00Z"},
    ev() | {"start": "not-a-date"}])
def test_invalid_requests(client, body):
    r = client.post("/events", json=body)
    assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error"


def test_check_does_not_save(client):
    assert client.post("/events/check", json=ev()).json()["available"] is True
    assert client.get("/events").json() == []


def test_update_and_delete(client):
    a = client.post("/events", json=ev()).json()["id"]
    client.post("/events", json=ev("12:00", "13:00"))
    assert client.put(f"/events/{a}", json=ev("10:30", "11:30")).status_code == 200
    assert client.put(f"/events/{a}", json=ev("12:30", "13:30")).status_code == 409
    assert client.delete(f"/events/{a}").status_code == 204
    assert client.delete(f"/events/{a}").status_code == 404


def test_api_key(client, monkeypatch):
    monkeypatch.setenv("API_KEY", "test-only")
    assert client.post("/events", json=ev()).status_code == 401
    assert client.post("/events", json=ev(), headers={"X-API-Key": "test-only"}).status_code == 201


def test_suggest_skips_busy_times(client):
    client.post("/events", json=ev())
    client.post("/events", json=ev("11:30", "12:00"))
    r = client.post("/events/suggest", json=ev("10:00", "11:00"))
    assert r.json()["start"].startswith("2027-01-10T06:30")  # 12:00 IST
