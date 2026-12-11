"""PyJHora headless API + MCP server.

One service core (app.service) exposed two ways:
- REST at /api/v1/* (public, OpenAPI at /docs when run standalone)
- MCP tools at /mcp (FastMCP streamable HTTP) for agent runtimes / skills

Calculation is PyJHora (AGPL-3.0, see LICENSE). No AI/report endpoints here:
this service computes and serializes; interpretation belongs to the caller.
"""
from __future__ import annotations

import asyncio
import contextlib
import hmac
import io
import json
import logging
import os
import time
from pathlib import Path
from collections import defaultdict, deque
from contextlib import asynccontextmanager

# Privacy: keep deployment logs minimal (warnings/errors only by default).
# Request bodies are never logged; uvicorn access log is disabled in the
# Dockerfile so URLs (e.g. /search_city?q=...) are not recorded either.
logging.basicConfig(level=os.environ.get("LOG_LEVEL", "WARNING").upper(),
                    format="%(levelname)s %(name)s %(message)s")

import anyio
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, Field

_DEBUG_IMPORT = os.environ.get("LOG_LEVEL", "").upper() == "DEBUG"
_jhora_cm = contextlib.nullcontext() if _DEBUG_IMPORT else contextlib.redirect_stdout(io.StringIO())
with _jhora_cm:
    from app import photon, service
    # Pre-import lazily-loaded PyJHora submodules here so their import-time
    # stdout prints (if any) are also suppressed in production logs.
    import jhora.horoscope.chart.arudhas  # noqa: F401
    import jhora.horoscope.chart.ashtakavarga  # noqa: F401
    import jhora.horoscope.chart.charts  # noqa: F401
    import jhora.horoscope.chart.dosha  # noqa: F401
    import jhora.horoscope.chart.house  # noqa: F401
    import jhora.horoscope.chart.sphuta  # noqa: F401
    import jhora.horoscope.chart.strength  # noqa: F401
    import jhora.horoscope.dhasa.graha.vimsottari  # noqa: F401
    import jhora.horoscope.main  # noqa: F401
    import jhora.horoscope.match.compatibility  # noqa: F401
    import jhora.horoscope.transit.saham  # noqa: F401
    import jhora.horoscope.transit.tajaka  # noqa: F401
    import jhora.horoscope.transit.tajaka_yoga  # noqa: F401
    import jhora.panchanga.eclipse  # noqa: F401
from app import serializers as S

VERSION = "0.1.0"

# Free-tier protection: at most 2 concurrent PyJHora computations (the engine
# lock serializes computation anyway); excess callers wait up to 30s, then 429.
COMPUTE_SEM = asyncio.Semaphore(2)


async def _dispatch(func, *args):
    """Run a sync service function in a thread under the compute semaphore."""
    try:
        async with asyncio.timeout(30):
            async with COMPUTE_SEM:
                return await anyio.to_thread.run_sync(_run_sync, func, *args)
    except TimeoutError:
        raise HTTPException(status_code=429, detail="Server busy (free-tier compute queue full); retry shortly") from None


def _run_sync(func, *args):
    try:
        return func(*args)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except RuntimeError as e:
        raise HTTPException(status_code=501, detail=str(e)) from e
    except Exception as e:  # defensive: never leak a bare 500 traceback or message to clients
        raise HTTPException(status_code=500, detail=f"Internal error ({type(e).__name__})") from e

mcp = FastMCP(
    "PyJHora",
    instructions=(
        "Vedic astrology calculations powered by PyJHora (Jagannatha Hora logic, "
        "Swiss Ephemeris). Always pass an explicit profile {ayanamsa, node_type, "
        "house_system, dasha_year}; defaults are Lahiri/Mean/WholeSign. "
        "Birth dates are DD/MM/YYYY, times HH:MM (24h local), latitude/longitude "
        "are decimal degrees, timezone is a numeric UTC offset in hours. "
        "For match_compatibility, the caller must confirm which person is boy/male "
        "and which is girl/female before calling; never infer it from names or order."
    ),
    stateless_http=True,
    streamable_http_path="/",
    # Public MCP endpoint by design (calculation only, rate-limited at the edge app).
    # DNS-rebinding protection is disabled because the public host varies
    # (HF subdomain / custom domain); abuse control is via rate limits below.
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


# --------------------------------------------------------------------------
# MCP tools (thin wrappers over the shared service core)
# --------------------------------------------------------------------------
@mcp.tool()
async def calculate_full_chart(birth_data: dict, profile: dict | None = None) -> dict:
    """Full natal chart: longitudes, vargas D1-D60, karakas, arudhas, Ashtakavarga, Vimshottari timeline.

    birth_data: {date:"DD/MM/YYYY", time:"HH:MM", city?, lat, lon, timezone_offset_hours}
    profile: {ayanamsa:"Lahiri"|"Raman"|"KP"|"TrueChitra"|"Yukteshwar"|"PushyaPaksha"|"Tropical",
              node_type:"Mean"|"True", house_system:"WholeSign", dasha_year:"Sidereal365.256363004"}
    """
    return await _dispatch(service.chart_full, birth_data, profile or {})


@mcp.tool()
async def get_dasha_periods(birth_data: dict, system: str = "Vimshottari", level: int = 3,
                            profile: dict | None = None) -> dict:
    """Dasha timeline for a system (Vimshottari depth 1-3; other graha systems best-effort). level: 1=mahadasha, 2=+antardasha, 3=+pratyantardasha."""
    return await _dispatch(service.dasha_periods, birth_data, profile or {}, system, level)


@mcp.tool()
async def calculate_transits(birth_data: dict, transit_date: str, transit_time: str = "12:00",
                             transit_tz_offset_hours: float | None = None, profile: dict | None = None) -> dict:
    """Current/at-moment transits: signs, degrees, houses from natal Lagna and Moon, Sade Sati phase.
    transit_date is DD/MM/YYYY (local at transit location)."""
    tz = transit_tz_offset_hours if transit_tz_offset_hours is not None else birth_data.get("timezone_offset_hours", birth_data.get("timezone", 0))
    return await _dispatch(service.transits_at, birth_data, profile or {}, transit_date, transit_time, float(tz))


@mcp.tool()
async def get_tajaka_annual_chart(birth_data: dict, target_year: int, profile: dict | None = None) -> dict:
    """Tajaka Varshaphal annual chart for target_year: annual Lagna, planets, lord of year, Sahams."""
    return await _dispatch(service.tajaka_annual, birth_data, profile or {}, int(target_year))


@mcp.tool()
async def get_next_eclipse(kind: str, date: str, time: str, latitude: float, longitude: float,
                           timezone_offset_hours: float, place_name: str = "Custom",
                           backward: bool = False) -> dict:
    """Next (or previous, if backward) solar/lunar eclipse visible from the given place. kind: "solar"|"lunar"."""
    return await _dispatch(service.next_eclipse, kind, date, time, latitude, longitude,
                                          timezone_offset_hours, place_name, backward)


@mcp.tool()
async def match_compatibility(boy: dict, girl: dict, method: str = "North") -> dict:
    """Ashtakoota compatibility. Each side: {nakshatra_index (1-27), pada} OR {birth_data, profile?}.
    Confirm boy/girl mapping with the user first; never guess it from names/order."""
    return await _dispatch(_compat_resolve, boy, girl, method)


@mcp.tool()
async def get_panchanga(date: str, time: str, latitude: float, longitude: float,
                        timezone_offset_hours: float, place_name: str = "Custom") -> dict:
    """Panchanga at a local date/time: tithi, nakshatra, yoga, karana (raw), sunrise/sunset, Abhijit."""
    return await _dispatch(service.panchanga_at, date, time, latitude, longitude,
                                          timezone_offset_hours, place_name)


@mcp.tool()
async def get_strengths(birth_data: dict, profile: dict | None = None) -> dict:
    """Shadbala components, Bhava bala, and Vimshopaka (Shad/Sapta/Dasa varga) for a birth moment."""
    return await _dispatch(service.strength_block, birth_data, profile or {})


@mcp.tool()
async def get_sphutas(birth_data: dict, profile: dict | None = None) -> dict:
    """Sphuta points (Beeja, Kshetra, Prana, Tri, Yogi, etc.) computed by the engine for a birth moment."""
    return await _dispatch(service.sphutas_block, birth_data, profile or {})


@mcp.tool()
async def get_doshas(birth_data: dict, profile: dict | None = None) -> dict:
    """Engine dosha flags: Kala Sarpa, Manglik, Pitru, Guru Chandala, Kalathra, Ghata, Shrapit, Ganda Moola."""
    return await _dispatch(service.doshas_block, birth_data, profile or {})


@mcp.tool()
async def get_argala(birth_data: dict, profile: dict | None = None) -> dict:
    """Jaimini argala/virodhargala house lists from the engine."""
    return await _dispatch(service.argala_block, birth_data, profile or {})


@mcp.tool()
async def get_yogas(birth_data: dict, profile: dict | None = None) -> dict:
    """Engine yoga identifications for the chart (PyJHora yoga catalogue). Verify against placements before interpreting."""
    return await _dispatch(service.yogas_block, birth_data, profile or {})


@mcp.tool()
async def get_annual_dasha(birth_data: dict, system: str, years_completed: int = 1,
                           profile: dict | None = None) -> dict:
    """Annual dasha periods (Mudda / Patyayini / Varsha Narayana / Varsha Vimsottari) for a completed-years count."""
    return await _dispatch(service.annual_dasha, birth_data, profile or {}, system, int(years_completed))


@mcp.tool()
async def get_bhava_chalit_chart(birth_data: dict, profile: dict | None = None) -> dict:
    """Bhava-chalit chart: 12 bhava-madhya spans (begin/madhya/end longitudes) with planets per bhava."""
    return await _dispatch(service.bhava_chalit_chart, birth_data, profile or {})


@mcp.tool()
async def get_longevity_classification(birth_data: dict, profile: dict | None = None) -> dict:
    """Engine longevity classification (Alpayu/Madhyayu/Poornayu + Balarishta/Alpayu/Madhyayu checks).
    Calculation data only — not a lifespan or death-timing prediction."""
    return await _dispatch(service.longevity_block, birth_data, profile or {})


@mcp.tool()
async def list_eclipses(year: int, latitude: float, longitude: float,
                        timezone_offset_hours: float, place_name: str = "Custom") -> dict:
    """All solar and lunar eclipses whose maximum falls in the given year at the place."""
    return await _dispatch(service.eclipses_in_year, int(year), float(latitude), float(longitude),
                           float(timezone_offset_hours), place_name)


@mcp.tool()
async def search_city(query: str, limit: int = 5) -> list:
    """Place search via Photon (OpenStreetMap): returns name, lat, lon, timezone offset hours."""
    return await photon.search_city(query, limit)


def _compat_resolve(boy: dict, girl: dict, method: str) -> dict:
    # chart_core requires COMPUTE_LOCK (PyJHora ayanamsa/node settings are
    # module globals); without it, a concurrent request could switch the
    # profile mid-computation and corrupt this result.
    with service.COMPUTE_LOCK:
        def resolve(side: dict):
            if "birth_data" in side:
                result, _ctx, _longs, by_name = service.chart_core(
                    side["birth_data"], side.get("profile") or {}, varga_factors=())
                moon = by_name["Moon"]
                return S.NAKSHATRAS.index(moon["nakshatra"]) + 1, int(moon["nakshatra_pada"])
            return int(side["nakshatra_index"]), int(side["pada"])

        b_nak, b_pada = resolve(boy)
        g_nak, g_pada = resolve(girl)
        return service.compatibility(b_nak, b_pada, g_nak, g_pada, method)


# --------------------------------------------------------------------------
# REST models
# --------------------------------------------------------------------------
class BirthIn(BaseModel):
    date: str = Field(description="DD/MM/YYYY")
    time: str = Field(description="HH:MM 24h local (seconds optional)")
    city: str | None = None
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    timezone_offset_hours: float | None = Field(default=None, ge=-12, le=14)
    timezone: float | None = Field(default=None, ge=-12, le=14, description="Alias for timezone_offset_hours (Rust API compatibility)")

    def as_dict(self) -> dict:
        tz = self.timezone_offset_hours if self.timezone_offset_hours is not None else self.timezone
        if tz is None:
            raise ValueError("timezone_offset_hours (or timezone) is required")
        return {"date": self.date, "time": self.time, "city": self.city,
                "lat": self.lat, "lon": self.lon, "timezone_offset_hours": tz}


class ProfileIn(BaseModel):
    ayanamsa: str = "Lahiri"
    node_type: str = "Mean"
    house_system: str = "WholeSign"
    dasha_year: str = "Sidereal365.256363004"

    def as_dict(self) -> dict:
        return self.model_dump()


class ChartFullReq(BaseModel):
    birth_data: BirthIn
    profile: ProfileIn = ProfileIn()
    modules: list[str] = Field(default_factory=lambda: ["core", "vargas", "dasha", "ashtakavarga", "transits"],
                               description="Include 'transits' for a live current-transits block (fresh per call, never cached); omit it for a cacheable chart-only response.")


class DashaReq(BaseModel):
    birth_data: BirthIn
    profile: ProfileIn = ProfileIn()
    system: str = "Vimshottari"
    level: int = Field(default=3, ge=1, le=3)
    years_completed: int = Field(default=1, ge=1, description="For annual dasha systems (Mudda/Patyayini/Varsha*): completed years at the annual chart.")


class TransitsReq(BaseModel):
    birth_data: BirthIn
    profile: ProfileIn = ProfileIn()
    transit_date: str
    transit_time: str = "12:00"
    transit_tz_offset_hours: float | None = None


class TajakaReq(BaseModel):
    birth_data: BirthIn
    profile: ProfileIn = ProfileIn()
    target_year: int


class EclipseReq(BaseModel):
    kind: str = "solar"
    date: str
    time: str = "12:00"
    lat: float
    lon: float
    timezone_offset_hours: float
    place_name: str = "Custom"
    backward: bool = False


class PanchangaReq(BaseModel):
    date: str
    time: str = "12:00"
    lat: float
    lon: float
    timezone_offset_hours: float
    place_name: str = "Custom"
    task: str | None = None


class MatchSide(BaseModel):
    nakshatra_index: int | None = None
    pada: int | None = None
    birth_data: BirthIn | None = None
    profile: ProfileIn | None = None


class MatchReq(BaseModel):
    boy: MatchSide
    girl: MatchSide
    method: str = "North"


# --------------------------------------------------------------------------
# App assembly
# --------------------------------------------------------------------------
@asynccontextmanager
async def lifespan(app: FastAPI):
    async with mcp.session_manager.run():
        yield


app = FastAPI(title="PyJHora API + MCP", version=VERSION, lifespan=lifespan,
              description="Headless PyJHora (Jagannatha Hora logic) calculation service. "
                          "REST at /api/v1/*, MCP tools at /mcp. Calculation only — no AI interpretation endpoints.")
app.mount("/mcp", mcp.streamable_http_app())

_cors_origins = [o.strip() for o in os.environ.get("FRONTEND_URL", "*").split(",") if o.strip()] or ["*"]
app.add_middleware(CORSMiddleware, allow_origins=_cors_origins, allow_methods=["GET", "POST"], allow_headers=["*"])
app.add_middleware(GZipMiddleware, minimum_size=1024)

_RATE_LIMIT = int(os.environ.get("RATE_LIMIT_PER_MIN", "120"))
_hits: dict[str, deque] = defaultdict(deque)
_strikes: dict[str, deque] = defaultdict(deque)
_bans: dict[str, float] = {}
_EXEMPT_PATHS = {"/", "/api/v1/capabilities", "/docs", "/openapi.json", "/redoc"}
# Tiered per-minute limits: expensive chart computations are capped tighter
# than lightweight lookups. Free HF CPU-basic capacity is the constraint.
_TIER_RULES = [
    ("/search_city", 60),
    ("/api/v1/chart/full", 20),
    ("/api/v1/chart/rasi", 20),
    ("/api/v1/chart/varga", 20),
    ("/api/v1/chart/tajaka", 20),
    ("/api/v1/chart/dasha", 30),
    ("/api/v1/match", 30),
    ("/calculate_transits", 60),
    ("/api/v1/chart/eclipse", 60),
    ("/api/v1/chart/panchanga", 60),
    ("/api/v1/chart/muhurta", 60),
    ("/mcp", 60),
]


def _limit_for(path: str) -> int:
    for prefix, limit in _TIER_RULES:
        if path.startswith(prefix):
            return limit
    return _RATE_LIMIT


@app.middleware("http")
async def abuse_control(request: Request, call_next):
    path = request.url.path
    length = request.headers.get("content-length")
    if length and int(length) > 1_000_000:
        return JSONResponse(status_code=413, content={"detail": "Request body capped at 1MB"})
    if any(path == p or path.startswith(p + "/") for p in _EXEMPT_PATHS):
        return await call_next(request)
    ip = request.client.host if request.client else "unknown"
    if len(_hits) > 5000:  # prune emptied per-IP buckets so the stores stay bounded
        for _stale in [k for k, v in _hits.items() if not v]:
            del _hits[_stale]
        for _stale in [k for k, v in _strikes.items() if not v]:
            del _strikes[_stale]
    now = time.time()
    banned_until = _bans.get(ip, 0)
    if banned_until > now:
        return JSONResponse(status_code=403, headers={"Retry-After": str(int(banned_until - now))},
                            content={"detail": "Temporarily blocked due to abusive traffic; retry later"})
    # Optional API-key gate (off by default for the public skill path; the
    # operator can set REQUIRE_API_KEY=true + API_SECRET_KEY in Space secrets).
    if os.environ.get("REQUIRE_API_KEY", "").lower() == "true":
        expected = os.environ.get("API_SECRET_KEY", "")
        supplied = request.headers.get("x-api-key", "")
        if not expected or not hmac.compare_digest(supplied, expected):
            return JSONResponse(status_code=401, content={"detail": "Missing or invalid X-API-Key"})
    bucket = _hits[ip]
    while bucket and bucket[0] < now - 60:
        bucket.popleft()
    if len(bucket) >= _limit_for(path):
        strikes = _strikes[ip]
        while strikes and strikes[0] < now - 600:
            strikes.popleft()
        strikes.append(now)
        if len(strikes) >= 5:
            _bans[ip] = now + 600
            strikes.clear()
            return JSONResponse(status_code=403, headers={"Retry-After": "600"},
                                content={"detail": "Temporarily blocked due to abusive traffic; retry later"})
        retry_after = int(bucket[0] + 60 - now) + 1 if bucket else 60
        return JSONResponse(status_code=429, headers={"Retry-After": str(retry_after)},
                            content={"detail": "Rate limit exceeded (free-tier fair use); retry shortly"})
    bucket.append(now)
    return await call_next(request)


@app.get("/")
async def root():
    return {"status": "online", "engine": "pyjhora-headless", "version": VERSION,
            "documentation": "https://huggingface.co/spaces/Dhruvil8/PyJHora",
            "rest": "/api/v1/capabilities", "mcp": "/mcp", "openapi": "/openapi.json"}


@app.get("/api/v1/capabilities")
async def capabilities():
    return {
        "engine": "pyjhora-headless", "version": VERSION,
        "security": [
            "Chart endpoints are public (no API key required by default; operator may enable REQUIRE_API_KEY).",
            "CORS allows any origin when FRONTEND_URL is unset or '*'; set FRONTEND_URL to restrict.",
            "Request body capped at 1MB; tiered per-IP rate limits apply (expensive chart endpoints are capped tighter).",
            "Fair use: free public calculation service for personal/educational use. Commercial, bulk or abusive use is not permitted and may be throttled or temporarily blocked by IP. Identical requests are cached - please reuse results.",
            "This service computes only; it contains no AI interpretation endpoints.",
        ],
        "implemented": [
            {"key": "birth_chart_core", "status": "implemented", "api": "/api/v1/chart/full, /api/v1/chart/rasi, /api/v1/chart/varga",
             "notes": "Sidereal longitudes via Swiss Ephemeris, whole-sign houses, D1-D60 with Lagna degrees per varga. Includes Maandi/Gulika upagrahas and extended special lagnas (Vighati, Varnada, Pranapada, Bhrigu Bindu)."},
            {"key": "vimshottari_dasha", "status": "implemented", "api": "/api/v1/chart/dasha",
             "notes": "Mahadasha/antardasha/pratyantardasha (depth 1-3). Other graha systems best-effort via module adapters."},
            {"key": "tajaka", "status": "implemented", "api": "/api/v1/chart/tajaka",
             "notes": "Annual chart, lord of the year (engine raw), numeric Sahams."},
            {"key": "eclipse", "status": "implemented", "api": "/api/v1/chart/eclipse",
             "notes": "Next/previous solar/lunar eclipse circumstances from the search moment/place."},
            {"key": "panchanga", "status": "implemented", "api": "/api/v1/chart/panchanga",
             "notes": "Tithi, nakshatra, yoga, karana (raw), sunrise/sunset, Abhijit, Gauri Choghadiya (engine) + North Indian Choghadiya windows."},
            {"key": "transits", "status": "implemented", "api": "/calculate_transits",
             "notes": "Transit signs/degrees with houses from natal Lagna and Moon; Sade Sati phase label."},
            {"key": "compatibility", "status": "implemented", "api": "/api/v1/match/compatibility",
             "notes": "North (Ashtakoota scores) and South (porutham match flags). Confirm boy/girl mapping with the user first."},
            {"key": "place_search", "status": "implemented", "api": "/search_city",
             "notes": "Photon/OSM lookup + timezonefinder offset. Coordinates + offset in requests remain the precise path."},
            {"key": "mcp", "status": "implemented", "api": "/mcp",
             "notes": "Streamable-HTTP MCP tools mirroring the REST service functions (stateless)."},
            {"key": "strengths", "status": "implemented", "api": "/api/v1/chart/strength",
             "notes": "Shadbala components/totals, Bhava bala, Vimshopaka (Shad/Sapta/Dasa varga)."},
            {"key": "sphutas_doshas_argala", "status": "implemented", "api": "/api/v1/chart/sphutas, /api/v1/chart/doshas, /api/v1/chart/argala",
             "notes": "Sphuta points (Beeja/Kshetra/Prana/Tri/Yogi/...), dosha flags, Jaimini argala/virodhargala."},
            {"key": "yogas", "status": "implemented", "api": "/api/v1/chart/yogas",
             "notes": "Engine yoga identifications from the PyJHora catalogue (verify against placements before interpreting)."},
            {"key": "advanced_dashas", "status": "implemented", "api": "/api/v1/chart/dasha, /api/v1/chart/annual-dasha",
             "notes": "Graha dashas (Ashtottari, Yogini, conditional systems, Moola, Kaala, Karaka, Aayu, Panchasvara, Karana Chathuraseethi, Ashtakavarga dasha, Yoga Vimsottari, ...) and rasi dashas (Narayana, Sudasa, Drig, Shoola, Kalachakra, Chara, Kendradi, Nirayana, Navamsa, Karaka Kendradi, Chakra, ...) via generic module adapters; annual Mudda/Patyayini/Varsha dashas via Horoscope wrappers. Per-system depth/serializer support varies - see endpoint errors."},
            {"key": "bhava_chalit", "status": "implemented", "api": "/api/v1/chart/bhava-chalit",
             "notes": "Bhava-madhya spans (begin/madhya/end) with planets per bhava via PyJHora charts._bhaava_madhya_new (D1). Natal chart/full remain whole-sign."},
            {"key": "eclipse_list", "status": "implemented", "api": "/api/v1/chart/eclipses",
             "notes": "Solar/lunar eclipses visible at the place whose maximum falls in the requested year (local circumstances)."},
            {"key": "longevity_classification", "status": "implemented", "api": "/api/v1/chart/longevity",
             "notes": "PyJHora longevity classification (Alpayu/Madhyayu/Poornayu + Balarishta/Alpayu/Madhyayu checks) as calculation data only — not a lifespan/death-timing prediction. Jaimini corrections are not computed (upstream marks them DO NOT USE)."},
            {"key": "samples", "status": "implemented", "api": "/api/v1/samples",
             "notes": "Ready-to-POST sample request JSON for every endpoint family."},
        ],
        "planned": [],
        "profiles": {"ayanamsa": sorted(set(service.AYANAMSA_MAP.values())) + ["Tropical"],
                     "node_type": ["Mean", "True"], "house_system": ["WholeSign"],
                     "dasha_year": ["Sidereal365.256363004"]},
    }


@app.get("/search_city")
async def search_city(q: str = Query(min_length=2), limit: int = 5):
    try:
        return await photon.search_city(q, limit)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Photon lookup failed: {type(e).__name__}: {e}") from e


@app.post("/api/v1/chart/full")
async def chart_full(req: ChartFullReq):
    return await _dispatch(lambda: service.chart_full(req.birth_data.as_dict(), req.profile.as_dict(), tuple(req.modules)))


@app.post("/api/v1/chart/rasi")
async def chart_rasi(req: ChartFullReq):
    return await _dispatch(lambda: service.chart_rasi(req.birth_data.as_dict(), req.profile.as_dict()))


@app.post("/api/v1/chart/varga")
async def chart_varga(req: ChartFullReq, division: str = Query(default="D10")):
    return await _dispatch(lambda: service.chart_varga(req.birth_data.as_dict(), req.profile.as_dict(), division))


@app.post("/api/v1/chart/dasha")
async def chart_dasha(req: DashaReq):
    return await _dispatch(lambda: service.dasha_periods(req.birth_data.as_dict(), req.profile.as_dict(), req.system, req.level, req.years_completed))


@app.post("/calculate_transits")
async def calculate_transits(req: TransitsReq):
    birth = req.birth_data.as_dict()
    tz = req.transit_tz_offset_hours if req.transit_tz_offset_hours is not None else birth["timezone_offset_hours"]
    return await _dispatch(lambda: service.transits_at(birth, req.profile.as_dict(), req.transit_date, req.transit_time, float(tz)))


@app.post("/api/v1/chart/tajaka")
async def chart_tajaka(req: TajakaReq):
    return await _dispatch(lambda: service.tajaka_annual(req.birth_data.as_dict(), req.profile.as_dict(), req.target_year))


@app.post("/api/v1/chart/eclipse")
async def chart_eclipse(req: EclipseReq):
    return await _dispatch(lambda: service.next_eclipse(req.kind, req.date, req.time, req.lat, req.lon,
                                             req.timezone_offset_hours, req.place_name, req.backward))


@app.post("/api/v1/chart/panchanga")
async def chart_panchanga(req: PanchangaReq):
    return await _dispatch(lambda: service.panchanga_at(req.date, req.time, req.lat, req.lon,
                                             req.timezone_offset_hours, req.place_name))


@app.post("/api/v1/chart/muhurta")
async def chart_muhurta(req: PanchangaReq):
    return await _dispatch(lambda: service.muhurta_at(req.date, req.time, req.lat, req.lon,
                                                      req.timezone_offset_hours, req.place_name, req.task))


@app.post("/api/v1/chart/strength")
async def chart_strength(req: ChartFullReq):
    return await _dispatch(lambda: service.strength_block(req.birth_data.as_dict(), req.profile.as_dict()))


@app.post("/api/v1/chart/sphutas")
async def chart_sphutas(req: ChartFullReq):
    return await _dispatch(lambda: service.sphutas_block(req.birth_data.as_dict(), req.profile.as_dict()))


@app.post("/api/v1/chart/doshas")
async def chart_doshas(req: ChartFullReq):
    return await _dispatch(lambda: service.doshas_block(req.birth_data.as_dict(), req.profile.as_dict()))


@app.post("/api/v1/chart/argala")
async def chart_argala(req: ChartFullReq):
    return await _dispatch(lambda: service.argala_block(req.birth_data.as_dict(), req.profile.as_dict()))


@app.post("/api/v1/chart/yogas")
async def chart_yogas(req: ChartFullReq):
    return await _dispatch(lambda: service.yogas_block(req.birth_data.as_dict(), req.profile.as_dict()))


@app.post("/api/v1/chart/annual-dasha")
async def chart_annual_dasha(req: DashaReq):
    return await _dispatch(lambda: service.annual_dasha(req.birth_data.as_dict(), req.profile.as_dict(),
                                                        req.system, req.years_completed))


@app.post("/api/v1/chart/bhava-chalit")
async def chart_bhava_chalit(req: ChartFullReq):
    return await _dispatch(lambda: service.bhava_chalit_chart(req.birth_data.as_dict(), req.profile.as_dict()))


@app.post("/api/v1/chart/longevity")
async def chart_longevity(req: ChartFullReq):
    return await _dispatch(lambda: service.longevity_block(req.birth_data.as_dict(), req.profile.as_dict()))


@app.get("/api/v1/chart/eclipses")
async def chart_eclipses(year: int = Query(ge=1800, le=2600), lat: float = Query(ge=-90, le=90),
                         lon: float = Query(ge=-180, le=180),
                         timezone_offset_hours: float = Query(ge=-12, le=14),
                         place_name: str = "Custom"):
    return await _dispatch(service.eclipses_in_year, year, lat, lon, timezone_offset_hours, place_name)


_SAMPLES_DIR = Path(__file__).resolve().parent.parent / "samples"


def _load_samples() -> dict:
    out = {}
    if _SAMPLES_DIR.is_dir():
        for path in sorted(_SAMPLES_DIR.glob("*.json")):
            try:
                out[path.stem] = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
    return out


@app.get("/api/v1/samples")
async def list_samples():
    return {"samples": _load_samples(),
            "usage": "POST any sample body to its endpoint (see endpoint paths in capabilities). Names are file stems under samples/."}


@app.get("/api/v1/samples/{name}")
async def get_sample(name: str):
    samples = _load_samples()
    if name not in samples:
        raise HTTPException(status_code=404, detail=f"Unknown sample: {name}. Available: {sorted(samples)}")
    return samples[name]


def _side_dict(side: MatchSide) -> dict:
    out = {}
    if side.birth_data:
        out["birth_data"] = side.birth_data.as_dict()
    if side.profile:
        out["profile"] = side.profile.as_dict()
    if side.nakshatra_index is not None:
        out["nakshatra_index"] = side.nakshatra_index
    if side.pada is not None:
        out["pada"] = side.pada
    return out


@app.post("/api/v1/match/compatibility")
async def match_compatibility(req: MatchReq):
    return await _dispatch(lambda: _compat_resolve(_side_dict(req.boy), _side_dict(req.girl), req.method))
