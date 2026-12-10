#!/usr/bin/env python3
"""Local smoke test for every REST endpoint (no network except Photon search).

Run:  py -3.11 scripts/smoke_test.py
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

BIRTH = {"date": "01/01/1990", "time": "12:34", "city": "Delhi",
         "lat": 28.6139, "lon": 77.209, "timezone_offset_hours": 5.5}
PROFILE = {"ayanamsa": "Lahiri", "node_type": "Mean", "house_system": "WholeSign",
           "dasha_year": "Sidereal365.256363004"}
CASES = [
    ("dasha vimshottari L3", "/api/v1/chart/dasha", {"birth_data": BIRTH, "profile": PROFILE, "system": "Vimshottari", "level": 3}),
    ("dasha yogini L2", "/api/v1/chart/dasha", {"birth_data": BIRTH, "profile": PROFILE, "system": "Yogini", "level": 2}),
    ("dasha ashtottari L2", "/api/v1/chart/dasha", {"birth_data": BIRTH, "profile": PROFILE, "system": "Ashtottari", "level": 2}),
    ("dasha moola L2", "/api/v1/chart/dasha", {"birth_data": BIRTH, "profile": PROFILE, "system": "Moola", "level": 2}),
    ("dasha kaala L2", "/api/v1/chart/dasha", {"birth_data": BIRTH, "profile": PROFILE, "system": "Kaala", "level": 2}),
    ("tajaka 2026", "/api/v1/chart/tajaka", {"birth_data": BIRTH, "profile": PROFILE, "target_year": 2026}),
    ("eclipse solar", "/api/v1/chart/eclipse", {"kind": "solar", "date": "10/12/2026", "time": "12:00", "lat": 28.6139, "lon": 77.209, "timezone_offset_hours": 5.5, "place_name": "Delhi"}),
    ("eclipse lunar", "/api/v1/chart/eclipse", {"kind": "lunar", "date": "10/12/2026", "time": "12:00", "lat": 28.6139, "lon": 77.209, "timezone_offset_hours": 5.5, "place_name": "Delhi"}),
    ("transits", "/calculate_transits", {"birth_data": BIRTH, "profile": PROFILE, "transit_date": "10/12/2026", "transit_time": "12:00"}),
    ("panchanga", "/api/v1/chart/panchanga", {"date": "01/01/1990", "time": "12:34", "lat": 28.6139, "lon": 77.209, "timezone_offset_hours": 5.5}),
    ("match north (births)", "/api/v1/match/compatibility", {"boy": {"birth_data": BIRTH}, "girl": {"birth_data": {"date": "15/06/1992", "time": "08:30", "lat": 19.076, "lon": 72.8777, "timezone_offset_hours": 5.5}}, "method": "North"}),
    ("match north (nakshatra)", "/api/v1/match/compatibility", {"boy": {"nakshatra_index": 24, "pada": 1}, "girl": {"nakshatra_index": 18, "pada": 4}, "method": "North"}),
    ("match south", "/api/v1/match/compatibility", {"boy": {"nakshatra_index": 24, "pada": 1}, "girl": {"nakshatra_index": 18, "pada": 4}, "method": "South"}),
    ("strength", "/api/v1/chart/strength", {"birth_data": BIRTH, "profile": PROFILE}),
    ("sphutas", "/api/v1/chart/sphutas", {"birth_data": BIRTH, "profile": PROFILE}),
    ("doshas", "/api/v1/chart/doshas", {"birth_data": BIRTH, "profile": PROFILE}),
    ("argala", "/api/v1/chart/argala", {"birth_data": BIRTH, "profile": PROFILE}),
    ("yogas", "/api/v1/chart/yogas", {"birth_data": BIRTH, "profile": PROFILE}),
    ("dasha narayana", "/api/v1/chart/dasha", {"birth_data": BIRTH, "profile": PROFILE, "system": "Narayana", "level": 2}),
    ("dasha sudasa", "/api/v1/chart/dasha", {"birth_data": BIRTH, "profile": PROFILE, "system": "Sudasa", "level": 2}),
    ("dasha kalachakra", "/api/v1/chart/dasha", {"birth_data": BIRTH, "profile": PROFILE, "system": "Kalachakra", "level": 2}),
    ("dasha aayu", "/api/v1/chart/dasha", {"birth_data": BIRTH, "profile": PROFILE, "system": "Aayu", "level": 2}),
    ("dasha sudarsana", "/api/v1/chart/dasha", {"birth_data": BIRTH, "profile": PROFILE, "system": "Sudarsana", "level": 2}),
    ("annual mudda", "/api/v1/chart/annual-dasha", {"birth_data": BIRTH, "profile": PROFILE, "system": "Mudda", "level": 2, "years_completed": 37}),
    ("muhurta", "/api/v1/chart/muhurta", {"date": "10/12/2026", "time": "12:00", "lat": 28.6139, "lon": 77.209, "timezone_offset_hours": 5.5, "place_name": "Delhi", "task": "travel"}),
]

with TestClient(app, raise_server_exceptions=False) as client:
    print("root", client.get("/").status_code)
    print("capabilities", client.get("/api/v1/capabilities").status_code)
    for label, url, body in CASES:
        r = client.post(url, json=body)
        try:
            preview = json.dumps(r.json())[:230].replace("\n", " ")
        except Exception:
            preview = r.text[:230]
        print(f"{label}: {r.status_code} {preview}")
    s = client.get("/search_city", params={"q": "New Delhi", "limit": 2})
    print("search_city", s.status_code, s.text[:300])
    smp = client.get("/api/v1/samples")
    print("samples", smp.status_code, list(smp.json().get("samples", {}).keys()) if smp.status_code == 200 else smp.text[:200])
    # MCP handshake smoke (initialize only; tools/list via JSON-RPC over HTTP)
    mcp_resp = client.post("/mcp", json={
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-03-18", "capabilities": {},
                   "clientInfo": {"name": "smoke", "version": "0.1"}}},
        headers={"Accept": "application/json, text/event-stream"})
    print("mcp initialize", mcp_resp.status_code, mcp_resp.text[:240].replace("\n", " "))
