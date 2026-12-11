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
    # Sodhana (trikona + ekaadhipatya) pindas ride along with Ashtakavarga.
    sod = body["ashtakavarga"]["sodhana_pindas"]["Sun"]
    assert sod["sodhya_pinda"] == sod["rasi_pinda"] + sod["graha_pinda"]
    assert "sodhita_bav" in body["ashtakavarga"]
    # Upagrahas + extended special lagnas (Vighati/Pranapada/Bhrigu/Varnada).
    assert body["upagrahas"]["Maandi"]["sign"] == "Ar"
    for _k in ("VL", "PP", "BBL", "VaL"):
        assert _k in body["jaimini"]["special_lagnas"], _k
    assert len(body["jaimini"]["varnada_lagnas"]) == 12


_BIRTH = {"date": "01/01/1990", "time": "12:34", "city": "Delhi",
          "lat": 28.6139, "lon": 77.209, "timezone_offset_hours": 5.5}
_PROFILE = {"ayanamsa": "Lahiri", "node_type": "Mean", "house_system": "WholeSign",
            "dasha_year": "Sidereal365.256363004"}


def test_extended_dasha_systems(client):
    for system in ["Panchasvara", "Karana Chathuraseethi", "Ashtakavarga Dasha",
                   "Yoga Vimsottari", "Nirayana", "Navamsa", "Karaka Kendraadhi", "Chakra"]:
        resp = client.post("/api/v1/chart/dasha", json={
            "birth_data": _BIRTH, "profile": _PROFILE, "system": system, "level": 1})
        assert resp.status_code == 200, (system, resp.text[:300])
        assert len(resp.json()["periods"]) > 0, system


def test_bhava_chalit_and_eclipse_list(client):
    resp = client.post("/api/v1/chart/bhava-chalit",
                       json={"birth_data": _BIRTH, "profile": _PROFILE})
    assert resp.status_code == 200, resp.text[:300]
    houses = resp.json()["houses"]
    assert len(houses) == 12
    assert sum(h["planets"].count("Ascendant") for h in houses) == 1
    resp = client.get("/api/v1/chart/eclipses", params={
        "year": 2026, "lat": 28.6139, "lon": 77.209, "timezone_offset_hours": 5.5})
    assert resp.status_code == 200, resp.text[:300]
    body = resp.json()
    # Delhi 2026: two lunar eclipses visible, no solar (next visible solar is 2027).
    assert body["count"] == 2
    assert {e["kind"] for e in body["eclipses"]} == {"lunar"}


def test_strength_and_panchanga_extensions(client):
    resp = client.post("/api/v1/chart/strength",
                       json={"birth_data": _BIRTH, "profile": _PROFILE})
    assert resp.status_code == 200, resp.text[:300]
    body = resp.json()
    for key in ("panchavargeeya_bala", "dwadasavargeeya_bala", "harsha_bala",
                "bhava_drishti_bala", "aspect_relationship"):
        assert key in body, key
    resp = client.post("/api/v1/chart/panchanga", json={
        "date": "01/01/2026", "time": "12:00", "lat": 28.6139, "lon": 77.209,
        "timezone_offset_hours": 5.5})
    assert resp.status_code == 200, resp.text[:300]
    body = resp.json()
    assert body["durmuhurtam"] and body["shubha_hora"]
    assert len(body["choghadiya"]["day"]) == 8 and len(body["choghadiya"]["night"]) == 8
    assert body["choghadiya"]["current"] is not None
    assert len(body["gauri_choghadiya"]["day"]) == 8 and len(body["gauri_choghadiya"]["night"]) == 8


def test_longevity_classification(client):
    resp = client.post("/api/v1/chart/longevity",
                       json={"birth_data": _BIRTH, "profile": _PROFILE})
    assert resp.status_code == 200, resp.text[:300]
    body = resp.json()
    assert body["life_span_classification"]["name"] in ("Alpayu", "Madhyayu", "Poornayu")
    for key in ("baladrishta_checks", "alpayu_checks", "madhyayu_checks"):
        assert body[key] and all(isinstance(v, bool) for v in body[key])
