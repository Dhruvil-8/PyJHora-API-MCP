import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

pytest.importorskip("swisseph")
pytest.importorskip("mcp")

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


@pytest.fixture(scope="module")
def client():
    # MCP session manager may run once per process -> one client for the module.
    with TestClient(app) as c:
        yield c


def test_health_and_capabilities(client):
    root = client.get("/")
    assert root.status_code == 200
    assert root.json()["engine"] == "pyjhora-headless"
    cap = client.get("/api/v1/capabilities")
    assert cap.status_code == 200
    body = cap.json()
    assert isinstance(body["implemented"], list) and body["implemented"]


def test_full_chart_lahiri_longitudes(client):
    payload = {
        "birth_data": {"date": "01/01/1990", "time": "12:34", "city": "Delhi",
                       "lat": 28.6139, "lon": 77.209, "timezone_offset_hours": 5.5},
        "profile": {"ayanamsa": "Lahiri", "node_type": "Mean", "house_system": "WholeSign",
                    "dasha_year": "Sidereal365.256363004"},
    }
    resp = client.post("/api/v1/chart/full", json=payload)
    assert resp.status_code == 200, resp.text[:500]
    body = resp.json()
    planets = {p["name"]: p for p in body["planetary_table"]}
    assert planets["Moon"]["sign"] == "Aq"
    assert abs(planets["Moon"]["full_degree"] - 306.7823) < 0.02  # Lahiri/Mean, Swiss Eph
    assert body["divisional_charts"]["D10"]["lagna"]["longitude_deg"] is not None
    # Live transits block is included by default and carries all 9 grahas.
    assert body["transits"]["live"] is True
    assert len(body["transits"]["transit_planets"]) == 9
