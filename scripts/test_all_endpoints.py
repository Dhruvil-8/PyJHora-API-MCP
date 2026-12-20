#!/usr/bin/env python3
"""Test every REST endpoint and every MCP tool of the Python service.

Default mode runs in-process against the FastAPI app (local, no uvicorn
needed; only Photon place search needs network):

    py -3.11 scripts/test_all_endpoints.py

Pass --url http://localhost:7860 to run the same checks against a live
server over HTTP instead.

Exit code 0 = every point passed, 1 = at least one failure.

Ordering note: the app's abuse-control middleware keeps ONE per-IP bucket
shared across paths and checks it against the current path's tier limit
(chart/full|rashi|varga|tajaka 20/min, dasha|match 30/min, transits/
eclipse/panchanga/muhurta/search/mcp 60/min, everything else 120/min).
Points are therefore exercised lowest-tier first so a fast in-process run
never trips its own rate limit.
"""
import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

BIRTH = {"date": "01/01/1990", "time": "12:34", "city": "New Delhi",
         "lat": 28.6139, "lon": 77.209, "timezone_offset_hours": 5.5}
PROFILE = {"ayanamsa": "Lahiri", "node_type": "Mean", "house_system": "WholeSign",
           "dasha_year": "Sidereal365.256363004"}
LAT, LON = 28.6139, 77.209
BIRTH_PAYLOAD = {"birth_data": BIRTH, "profile": PROFILE}
FLAT = {"date": "01/01/1990", "time": "12:34", "lat": LAT, "lon": LON,
        "timezone_offset_hours": 5.5, "place_name": "New Delhi"}
FLAT26 = {"date": "10/12/2026", "time": "12:00", "lat": LAT, "lon": LON,
          "timezone_offset_hours": 5.5, "place_name": "New Delhi"}
ECLIPSE_PAYLOAD = {**FLAT26, "kind": "solar", "backward": False}
TRANSITS_PAYLOAD = {**BIRTH_PAYLOAD, "transit_date": "10/12/2026", "transit_time": "12:00"}


def birth_payload(**kw):
    return {**BIRTH_PAYLOAD, **kw}


results = []


def record(kind, name, ok, detail):
    results.append((kind, name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'} [{kind}] {name} {detail}", flush=True)


class LocalTransport:
    """FastAPI TestClient transport (in-process)."""

    def __init__(self):
        from fastapi.testclient import TestClient
        from app.main import app
        self._client = TestClient(app, raise_server_exceptions=False)
        self._client.__enter__()

    def request(self, method, path, json_body=None, params=None, headers=None):
        fn = self._client.get if method == "GET" else self._client.post
        kw = {"params": params, "headers": headers}
        if method == "POST":
            kw["json"] = json_body
        r = fn(path, **kw)
        return r.status_code, r.text, dict(r.headers)

    def close(self):
        self._client.__exit__(None, None, None)


class HttpTransport:
    """Live-server transport (--url)."""

    def __init__(self, base_url):
        import httpx
        self._client = httpx.Client(base_url=base_url.rstrip("/"), timeout=120.0,
                                    follow_redirects=True)

    def request(self, method, path, json_body=None, params=None, headers=None):
        r = self._client.request(method, path, json=json_body, params=params, headers=headers)
        return r.status_code, r.text, dict(r.headers)

    def close(self):
        self._client.close()


def parse_body(text):
    try:
        return json.loads(text)
    except Exception:
        return None


def rest_call(t, name, method, path, json_body=None, params=None):
    t0 = time.time()
    status, text, _headers = t.request(method, path, json_body, params)
    parsed = parse_body(text)
    ok = status == 200 and parsed is not None and not (isinstance(parsed, dict) and "detail" in parsed)
    detail = f"-> {status} {time.time() - t0:.1f}s {len(text)}B"
    if not ok:
        detail += " " + text[:220].replace("\n", " ")
    record("REST", name, ok, detail)
    return status, parsed


MCP_HEADERS = {"Accept": "application/json, text/event-stream"}


def parse_mcp_body(text):
    """FastMCP may answer with plain JSON or an SSE stream of data: lines."""
    text = text.strip()
    if not text:
        return {}
    try:
        return json.loads(text)
    except Exception:
        pass
    found = {}
    for line in text.splitlines():
        if line.startswith("data:"):
            try:
                obj = json.loads(line[5:].strip())
            except Exception:
                continue
            if isinstance(obj, dict) and ("result" in obj or "error" in obj):
                found = obj
    return found


def mcp_call(t, name, payload, expect_reply=True):
    t0 = time.time()
    status, text, _headers = t.request("POST", "/mcp/", payload, headers=MCP_HEADERS)
    parsed = parse_mcp_body(text)
    return status, parsed, time.time() - t0


def test_mcp(t):
    # initialize (stateless_http=True on the server, so no session id needed)
    status, parsed, secs = mcp_call(t, "initialize", {
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-03-18", "capabilities": {},
                   "clientInfo": {"name": "test_all_endpoints", "version": "1.0"}}})
    ok = status == 200 and isinstance(parsed.get("result"), dict)
    record("MCP", "initialize", ok, f"-> {status} {secs:.1f}s")

    # notifications/initialized (no reply expected)
    t.request("POST", "/mcp/", {"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=MCP_HEADERS)

    status, parsed, secs = mcp_call(t, "tools/list", {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    tools = []
    try:
        tools = [x["name"] for x in parsed["result"]["tools"]]
    except Exception:
        pass
    record("MCP", "tools/list", status == 200 and bool(tools), f"-> {status} {secs:.1f}s count={len(tools)}")

    girl_birth = {"date": "15/06/1992", "time": "08:30", "city": "Mumbai",
                  "lat": 19.076, "lon": 72.8777, "timezone_offset_hours": 5.5}
    flat_mcp = {"date": "01/01/1990", "time": "12:34", "latitude": LAT, "longitude": LON,
                "timezone_offset_hours": 5.5, "place_name": "New Delhi"}
    flat26_mcp = {**flat_mcp, "date": "10/12/2026", "time": "12:00"}
    args_by_tool = {
        "calculate_full_chart": birth_payload(),
        "get_dasha_periods": birth_payload(system="Vimshottari", level=2),
        "calculate_transits": birth_payload(transit_date="10/12/2026", transit_time="12:00"),
        "get_tajaka_annual_chart": birth_payload(target_year=2026),
        "get_next_eclipse": {**flat26_mcp, "kind": "solar", "backward": False},
        "match_compatibility": {"boy": {"birth_data": BIRTH}, "girl": {"birth_data": girl_birth}, "method": "North"},
        "get_panchanga": flat_mcp,
        "get_strengths": birth_payload(),
        "get_sphutas": birth_payload(),
        "get_doshas": birth_payload(),
        "get_argala": birth_payload(),
        "get_yogas": birth_payload(),
        "get_annual_dasha": birth_payload(system="Mudda", years_completed=10),
        "get_bhava_chalit_chart": birth_payload(),
        "get_longevity_classification": birth_payload(),
        "list_eclipses": {"year": 2026, "latitude": LAT, "longitude": LON,
                          "timezone_offset_hours": 5.5, "place_name": "New Delhi"},
        "search_city": {"query": "New Delhi", "limit": 2},
    }
    for name in tools:
        label = f"tools/call {name}"
        args = args_by_tool.get(name)
        if args is None:
            record("MCP", label, False, "no test payload defined for advertised tool")
            continue
        status, parsed, secs = mcp_call(t, name, {
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": name, "arguments": args}})
        result = parsed.get("result") if isinstance(parsed, dict) else None
        is_error = bool(result.get("isError")) if isinstance(result, dict) else True
        ok = status == 200 and result is not None and not is_error and "error" not in parsed
        detail = f"-> {status} {secs:.1f}s"
        if not ok:
            detail += " " + json.dumps(parsed)[:220]
        record("MCP", label, ok, detail)
    # advertised tools with no payload, and payloads never advertised
    for name in args_by_tool:
        if name not in tools:
            record("MCP", f"tools/call {name}", False, "payload defined but tool not advertised by tools/list")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", default=None,
                        help="test a live server at this base URL instead of in-process")
    cli = parser.parse_args()

    t = HttpTransport(cli.url) if cli.url else LocalTransport()
    try:
        # --- exempt paths ---
        rest_call(t, "GET /", "GET", "/")
        rest_call(t, "GET /api/v1/capabilities", "GET", "/api/v1/capabilities")

        # --- tier 20/min: expensive chart endpoints first ---
        rest_call(t, "POST /api/v1/chart/full", "POST", "/api/v1/chart/full",
                  birth_payload(modules=["core", "vargas", "dasha", "ashtakavarga"]))
        rest_call(t, "POST /api/v1/chart/rasi", "POST", "/api/v1/chart/rasi", birth_payload())
        rest_call(t, "POST /api/v1/chart/varga?division=D9", "POST", "/api/v1/chart/varga",
                  birth_payload(), params={"division": "D9"})
        rest_call(t, "POST /api/v1/chart/tajaka", "POST", "/api/v1/chart/tajaka",
                  birth_payload(target_year=2026))

        # --- tier 30/min ---
        rest_call(t, "POST /api/v1/chart/dasha", "POST", "/api/v1/chart/dasha",
                  birth_payload(system="Vimshottari", level=2))
        rest_call(t, "POST /api/v1/match/compatibility", "POST", "/api/v1/match/compatibility",
                  {"boy": {"nakshatra_index": 24, "pada": 1},
                   "girl": {"nakshatra_index": 10, "pada": 2}, "method": "North"})

        # --- tier 60/min ---
        rest_call(t, "POST /calculate_transits", "POST", "/calculate_transits", TRANSITS_PAYLOAD)
        rest_call(t, "POST /api/v1/chart/eclipse", "POST", "/api/v1/chart/eclipse", ECLIPSE_PAYLOAD)
        rest_call(t, "POST /api/v1/chart/panchanga", "POST", "/api/v1/chart/panchanga", FLAT)
        rest_call(t, "POST /api/v1/chart/muhurta", "POST", "/api/v1/chart/muhurta",
                  {**FLAT26, "task": "travel"})
        rest_call(t, "GET /search_city", "GET", "/search_city", params={"q": "New Delhi", "limit": 2})
        rest_call(t, "GET /api/v1/chart/eclipses", "GET", "/api/v1/chart/eclipses",
                  params={"year": 2026, "lat": LAT, "lon": LON, "timezone_offset_hours": 5.5})

        # --- MCP: initialize + notifications/initialized + tools/list + every tools/call ---
        test_mcp(t)

        # --- default tier (120/min) ---
        rest_call(t, "POST /api/v1/chart/strength", "POST", "/api/v1/chart/strength", birth_payload())
        rest_call(t, "POST /api/v1/chart/sphutas", "POST", "/api/v1/chart/sphutas", birth_payload())
        rest_call(t, "POST /api/v1/chart/doshas", "POST", "/api/v1/chart/doshas", birth_payload())
        rest_call(t, "POST /api/v1/chart/argala", "POST", "/api/v1/chart/argala", birth_payload())
        rest_call(t, "POST /api/v1/chart/yogas", "POST", "/api/v1/chart/yogas", birth_payload())
        rest_call(t, "POST /api/v1/chart/annual-dasha", "POST", "/api/v1/chart/annual-dasha",
                  birth_payload(system="Mudda", years_completed=10))
        rest_call(t, "POST /api/v1/chart/bhava-chalit", "POST", "/api/v1/chart/bhava-chalit", birth_payload())
        rest_call(t, "POST /api/v1/chart/longevity", "POST", "/api/v1/chart/longevity", birth_payload())
        _status, samples = rest_call(t, "GET /api/v1/samples", "GET", "/api/v1/samples")
        first = None
        if isinstance(samples, dict) and isinstance(samples.get("samples"), dict) and samples["samples"]:
            first = sorted(samples["samples"])[0]
        if first:
            rest_call(t, f"GET /api/v1/samples/{first}", "GET", f"/api/v1/samples/{first}")
        else:
            record("REST", "GET /api/v1/samples/{name}", False, "samples list empty, nothing to fetch")
    finally:
        t.close()

    passed = sum(1 for _k, _n, ok, _d in results if ok)
    print(f"\n=== SUMMARY: {passed}/{len(results)} passed ===")
    for kind in ("REST", "MCP"):
        sub = [r for r in results if r[0] == kind]
        print(f"{kind}: {sum(1 for r in sub if r[2])}/{len(sub)} passed")
    failures = [(n, d) for _k, n, ok, d in results if not ok]
    if failures:
        print("FAILURES:")
        for name, detail in failures:
            print(f"  {name} {detail}")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
