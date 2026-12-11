---
title: PyJHora API + MCP
emoji: 🕉️
colorFrom: yellow
colorTo: red
sdk: docker
app_port: 7860
license: agpl-3.0
pinned: false
---

# PyJHora API + MCP (headless)

A headless calculation service built on **PyJHora** (Jagannatha Hora logic,
Swiss Ephemeris). It exposes the full PyJHora calculation surface as:

- **REST API** at `/api/v1/*` (OpenAPI docs at `/docs`) — anyone can call it.
- **MCP server** at `/mcp` (streamable HTTP) — for AI agent runtimes and the
  `vedic-jyotish` skill.

Calculation only. There are deliberately **no AI interpretation endpoints** in
this service: engines compute, agents interpret.

## Attribution & license

Original PyJHora project: **Sundar Sundaresan** (GitHub:
[`naturalstupid`](https://github.com/naturalstupid), formerly
github.com/naturalstupid/PyJHora), © Open Astro Technologies, USA, licensed
under the **GNU Affero General Public License v3** (see `LICENSE`); original
source files retain their copyright headers. PyJHora itself is based on
P.V.R. Narasimha Rao's book *Vedic Astrology: An Integrated Approach* and the
Jagannatha Hora software — all credit for that foundational work is his.

This Space is a modified, headless redistribution of PyJHora with an added
API/MCP wrapper (`app/`, by Dhruvil-8). Swiss Ephemeris data files are inside
`jhora/data/ephe/` under the Swiss Ephemeris license terms. Place search uses
Photon (© OpenStreetMap contributors).

## Endpoints

| Route | Purpose |
|---|---|
| `GET /` | Health + links |
| `GET /api/v1/capabilities` | Implemented/planned features, profiles, security notes |
| `GET /search_city?q=&limit=` | Photon place search → lat/lon + UTC offset |
| `POST /api/v1/chart/full` | D1 longitudes, vargas D1–D60 (with Lagna degrees), karakas, arudhas, Ashtakavarga (BAV/SAV + Sodhana pindas + Maandi/Gulika upagrahas), Vimshottari depth-3, **live current transits** (`transits` module, fresh per call — omit it for a cacheable chart-only response) |
| `POST /api/v1/chart/rasi` | D-1 with full longitudes and houses |
| `POST /api/v1/chart/varga?division=D9` | One divisional chart |
| `POST /api/v1/chart/bhava-chalit` | Bhava-madhya chart: 12 bhava spans (begin/madhya/end) with planets per bhava |
| `POST /api/v1/chart/longevity` | Engine longevity classification (Alpayu/Madhyayu/Poornayu + checks) — calculation data only, not a death-timing prediction |
| `POST /api/v1/chart/dasha` | Dasha timeline by system: Vimshottari (depth 1–3), other graha dashas (Ashtottari, Yogini, conditional systems, Moola, Kaala, Karaka, Aayu, Panchasvara, Karana Chathuraseethi, Ashtakavarga dasha, Yoga Vimsottari…), rāśi dashas (Narayana, Sudasa, Drig, Shoola, Kalachakra, Chara, Nirayana, Navamsa, Karaka Kendradi, Chakra…), Sudarsana |
| `POST /api/v1/chart/annual-dasha` | Annual dashas: Mudda, Patyayini, Varsha Narayana, Varsha Vimsottari (`years_completed` required) |
| `POST /api/v1/chart/strength` | Shadbala components/totals, Bhava bala, Bhava-drishti bala, Panchavargeeya/Dwadasavargeeya/Harsha bala, planet aspect-relationship matrix, Vimshopaka (Shad/Sapta/Dasa varga) |
| `POST /api/v1/chart/sphutas` | Sphuta points (Beeja, Kshetra, Prana, Tri, Yogi, …) |
| `POST /api/v1/chart/doshas` | Engine dosha flags (Kala Sarpa, Manglik, Pitru, Guru Chandala, Kalathra, Ghata, Shrapit, Ganda Moola) |
| `POST /api/v1/chart/argala` | Jaimini argala / virodhargala per house |
| `POST /api/v1/chart/yogas` | Engine yoga identifications from the PyJHora catalogue |
| `POST /calculate_transits` | Transits at a moment: signs, degrees, houses from Lagna/Moon, Sade Sati phase |
| `POST /api/v1/chart/tajaka` | Annual (Varshaphal) chart, lord-of-year, numeric Sahams, detected Tajaka yogas |
| `POST /api/v1/chart/eclipse` | Next/previous solar/lunar eclipse from a moment/place |
| `GET /api/v1/chart/eclipses?year=2026&lat=&lon=&timezone_offset_hours=` | All eclipses visible at the place with maximum in that year |
| `POST /api/v1/chart/panchanga` · `/muhurta` | Tithi/nakshatra/yoga/karana, sunrise/sunset/moonrise/moonset, lunar month, Samvatsara, Abhijit, Rāhu/Yama/Gulika windows, Durmuhurta + Shubha Hora windows, Gauri + North Choghadiya |
| `POST /api/v1/match/compatibility` | Ashtakoota (North scores) / South porutham flags — **confirm boy/girl mapping with the user first** |
| `GET /api/v1/samples` · `/api/v1/samples/{name}` | Ready-to-POST sample JSON payloads (see `samples/` in this repo) |

### Request profile (every chart call)
```json
{
  "birth_data": {"date": "01/01/1990", "time": "12:34", "city": "Delhi",
                 "lat": 28.6139, "lon": 77.209, "timezone_offset_hours": 5.5},
  "profile": {"ayanamsa": "Lahiri", "node_type": "Mean",
              "house_system": "WholeSign", "dash_year": "Sidereal365.256363004"}
}
```
Ayanamsas: Lahiri, Raman, KP, TrueChitra, Yukteshwar, PushyaPaksha,
SS_Citra, Fagan, SuryaSiddhanta, Tropical. Nodes: Mean or True (verified
against direct Swiss Ephemeris node calculations — PyJHora's internal node
flag is not relied upon). Houses: WholeSign for natal charts; bhava-madhya
spans via `/api/v1/chart/bhava-chalit`.

## What we used from PyJHora

This service's calculations are PyJHora's, used as an unmodified-as-possible engine core:

| PyJHora source (in `jhora/`) | Exposed as |
|---|---|
| `panchanga/drik.py` — longitudes, ascendant, ayanāṁśa modes, sunrise/sunset, tithi/nakshatra/yoga/karana, lunar month, Samvatsara, trikalam windows | chart core, panchanga, muhurta endpoints |
| `horoscope/chart/charts.py` — rāsi/varga charts, Vimshopaka | `/chart/full`, `/chart/rasi`, `/chart/varga`, `/chart/strength` |
| `horoscope/chart/house.py` — karakas, argala | jaimini block, `/chart/argala` |
| `horoscope/chart/arudhas.py`, `sphuta.py`, `dosha.py`, `ashtakavarga.py`, `strength.py`, `yoga.py` | arudhas, sphutas, doshas, Ashtakavarga, Shadbala/Bhava bala, yogas |
| `horoscope/dhasa/graha/*` — Vimshottari, Ashtottari, Yogini, conditional dashas, Moola, Kaala, Karaka, Aayu, … | `/chart/dasha` (graha systems) |
| `horoscope/dhasa/raasi/*` — Narayana, Sudasa, Drig, Shoola, Kalachakra, Chara, Kendradi, … | `/chart/dasha` (rāśi systems) |
| `horoscope/dhasa/annual/*` — Mudda, Patyayini (+ Varsha Vimsottari) | `/chart/annual-dasha` |
| `horoscope/dhasa/sudharsana_chakra.py` | `/chart/dasha` system=Sudarsana (engine structure) |
| `horoscope/transit/tajaka.py`, `tajaka_yoga.py`, `saham.py` | `/chart/tajaka` (annual chart, Sahams, detected yogas) |
| `panchanga/eclipse.py` | `/chart/eclipse` |
| `horoscope/match/compatibility.py` | `/api/v1/match/compatibility` (North + South) |
| `data/ephe/` — Swiss Ephemeris planetary/Moon data files | ephemeris (see Local modifications) |
| `lang/` resources | Horoscope-class calendar strings (internal) |

Not used: PyJHora's PyQt desktop UI (`jhora/ui/`), its bundled test suite
(kept upstream as the parity reference), offline GeoNames databases
(replaced by Photon search), and prediction/longevity texts (this service is
calculation-only by design).

## What we built (this wrapper project)

Everything outside `jhora/` is ours (`app/`):

- **`app/service.py`** — locked compute layer over PyJHora's global settings:
  profile setup (ayanāṁśa/node verified against direct Swiss calculations),
  chart/varga serializers, generic dasha normalizers for both PyJHora return
  shapes, Tajaka/eclipse/transit/compatibility adapters, 1-hour result cache.
- **`app/serializers.py`** — pure representation helpers (sign/longitude
  conversion, nakṣatra/pāda grids, classical dignity tables, combustion orbs).
- **`app/photon.py`** — Photon place search with caching and
  timezonefinder-derived UTC offsets.
- **`app/main.py`** — FastAPI REST (`/api/v1/*`, OpenAPI at `/docs`) **and**
  FastMCP tools at `/mcp` sharing the same service functions; CORS, gzip,
  tiered per-IP rate limits with strike-based temporary bans, compute
  semaphore with queue timeout, 1 MB body cap, optional API-key gate.
- **`samples/*.json`** — ready-to-POST request payloads for every endpoint
  family (also served at `GET /api/v1/samples`).
- **`Dockerfile`**, **`tests/`**, **`scripts/smoke_test.py`** — single-worker
  slim deployment (port 7860) and local verification.

### Local modifications to the bundled PyJHora copy
1. `horoscope/main.py`: `drik.vaara(jd)` → `drik.vaara(jd, place)` (upstream call crashes in this version).
2. `horoscope/main.py`: Samvatsara lookup guarded with try/except → arithmetic 60-year-cycle fallback (sankranti search can fail server-side without affecting dasha/chart results).
3. `horoscope/main.py`: yogi/avayogi sphuṭa calls simplified to the current `sphuta.*_sphuta(dob, tob, place)` signatures.
4. Data pruning: monthly ephemeris files (`semom*`/`seplm*`) and offline GeoNames databases excluded — verified locally that the century files (`semo_*`/`sepl_*`, tracked in Git LFS) suffice, including Horoscope init and sunrise/moonrise paths; asteroid (`seas*`) files excluded (unused).
5. `prediction/longevity.py`: `counter.keys()[0]` → `list(counter.keys())[0]` (dict_keys is not subscriptable on Python 3 when all three āyu groups agree).

## MCP usage
Point any MCP client at `https://dhruvil8-pyjhora.hf.space/mcp/`
(trailing slash is canonical; `/mcp` redirects there). Tools mirror the REST
surface: `calculate_full_chart`, `get_dasha_periods`, `calculate_transits`,
`get_tajaka_annual_chart`, `get_next_eclipse`, `match_compatibility`,
`get_panchanga`, `get_strengths`, `get_sphutas`, `get_doshas`, `get_argala`,
`get_yogas`, `get_annual_dasha`, `get_bhava_chalit_chart`, `list_eclipses`,
`get_longevity_classification`, `search_city`.

## Samples (start here)
Ready-to-POST request bodies live in [`samples/`](samples/) and are served at
`GET /api/v1/samples`:
`chart_full`, `dasha_vimshottari`, `dasha_yogini`, `dasha_narayana`,
`annual_dasha_mudda`, `tajaka_annual`, `eclipse_solar`, `transits`,
`panchanga`, `muhurta`, `compatibility_north`, `strength`, `bhava_chalit`,
`longevity`.
Example:
```bash
curl -X POST https://dhruvil8-pyjhora.hf.space/api/v1/chart/full \
  -H 'Content-Type: application/json' \
  -d @samples/chart_full.json
```

For the **vedic-jyotish skill**: connect this server as the calculation MCP,
or call the REST endpoints from an adapter script and map responses into
`chart-input.schema.json` (the skill prescribes exactly which fields it needs;
`metadata.engine` should record this engine + version).

## Operations notes
- Single uvicorn worker by design: PyJHora keeps ayanāṁśa/node settings in
  module globals, so computation is serialized with a lock (Photon I/O runs
  outside the lock). Identical chart requests are cached for 1 hour.
- Per-IP rate limit (default 120/min, search 60/min; `RATE_LIMIT_PER_MIN`),
  1 MB body cap, gzip on. Set `FRONTEND_URL` secret to restrict CORS origins.
- Birth data is never logged by this service. Deployment logs are kept
  minimal for privacy: uvicorn access logging is disabled (URLs such as
  `/search_city?q=…` are not recorded), Python logging defaults to
  `LOG_LEVEL=warning`, and PyJHora's import-time stdout diagnostics are
  suppressed unless `LOG_LEVEL=DEBUG`. Only warnings/errors reach the
  Space logs — set `LOG_LEVEL=DEBUG` in Space secrets when debugging.

## Privacy

- **What we receive:** only what you (or your agent, with your consent) send to
  compute a response — birth date/time, place name or latitude/longitude,
  timezone offset, and calculation profile. Place search (`search_city`)
  sends only the place-name query to Photon (`photon.komoot.io`, OpenStreetMap
  contributors) to resolve coordinates.
- **Storage:** none persistent. There is no database and nothing is written
  to disk. Identical requests are cached in memory only (max 512 entries,
  expiring after 1 hour, cleared on restart) to save compute.
- **Logs:** access logging is disabled, so request URLs (including
  `/search_city?q=…`) are not recorded; application logging is warning-level
  and birth data is never logged. Your IP address is held in memory only for
  rate limiting and temporary bans.
- **No accounts, cookies, or tracking.** The optional API-key gate is an
  operator abuse-control switch, not user tracking.
- **Platform note:** requests transit Hugging Face infrastructure; the
  platform's own logging/retention is outside this service's control. Please
  don't send data you wouldn't share with any public web service — self-host
  the open-source code for sensitive or production use.

## Fair use & abuse protection
This is a **free public calculation service** (Hugging Face CPU-basic tier),
for **personal and educational use**. Commercial, bulk-scraping or abusive
use is **not permitted**. Protections in place: tiered per-IP rate limits
(expensive chart endpoints capped tighter than lookups), a 2-request compute
semaphore with queue timeout, temporary IP bans after repeated limit strikes,
1 MB body cap, and an optional operator API-key gate (`REQUIRE_API_KEY=true`
+ `API_SECRET_KEY` Space secret). Please reuse cached/identical results
instead of recomputing, and do not route commercial production traffic
through this free endpoint — self-host the open-source code instead
(AGPL-3.0, see `LICENSE`).

## Development
```bash
pip install -r requirements.txt   # Python 3.11/3.12 (pyswisseph wheels)
uvicorn app.main:app --host 0.0.0.0 --port 7860
pytest tests/
```

