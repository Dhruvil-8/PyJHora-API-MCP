"""Photon (photon.komoot.io) place search proxy.

Server-side lookup only; results are cached briefly. Timezone offset is
resolved with timezonefinder when available, else returned as null so the
caller supplies the offset explicitly (the skill contract's preferred path).
"""
from __future__ import annotations

import time
from typing import Any

import httpx

PHOTON_URL = "https://photon.komoot.io/api/"
_TF = None
try:
    from timezonefinder import TimezoneFinder

    _TF = TimezoneFinder()
except Exception:  # pragma: no cover - optional dependency
    _TF = None

_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_TTL_SECONDS = 600
_USER_AGENT = "PyJHora-API/0.1 (https://github.com/Dhruvil-8/VedicJyotish; place search)"


def _offset_hours(lat: float, lon: float, when_year: int | None = None):
    """UTC offset in hours at (lat, lon) via timezonefinder, or None."""
    if _TF is None:
        return None
    try:
        import datetime as _dt

        when = _dt.datetime(when_year or 2024, 6, 1, tzinfo=_dt.timezone.utc)
        # timezonefinder >=6: timezone_at(lng=, lat=) keyword-only; older positional.
        tz_name = None
        for _fn_name in ("timezone_at", "get_timezone", "timezone"):
            _fn = getattr(_TF, _fn_name, None)
            if _fn is None:
                continue
            try:
                tz_name = _fn(lng=lon, lat=lat)
            except TypeError:
                tz_name = _fn(lon, lat)
            break
        if not tz_name:
            return None
        from zoneinfo import ZoneInfo

        delta = when.astimezone(ZoneInfo(tz_name)).utcoffset()
        return delta.total_seconds() / 3600 if delta else None
    except Exception:
        return None


def normalize_feature(feature: dict) -> dict | None:
    props = feature.get("properties") or {}
    geom = feature.get("geometry") or {}
    coords = geom.get("coordinates") or []
    if len(coords) < 2:
        return None
    lon, lat = float(coords[0]), float(coords[1])
    name = props.get("name") or props.get("city") or ""
    city = props.get("city") or props.get("town") or props.get("village") or ""
    label_parts = [p for p in [name, props.get("state"), props.get("country")] if p]
    return {
        "name": name,
        "city": city,
        "state": props.get("state"),
        "country": props.get("country"),
        "label": ", ".join(label_parts),
        "latitude": lat,
        "longitude": lon,
        "timezone_offset_hours": _offset_hours(lat, lon),
        "source": "photon.komoot.io (OpenStreetMap contributors)",
    }


async def search_city(query: str, limit: int = 5) -> list[dict[str, Any]]:
    query = (query or "").strip()
    if len(query) < 2:
        return []
    key = query.lower()
    hit = _cache.get(key)
    if hit and (time.time() - hit[0]) < _TTL_SECONDS:
        return hit[1][:limit]
    data = None
    last_exc = None
    for _attempt in range(2):
        try:
            async with httpx.AsyncClient(timeout=10.0, headers={"User-Agent": _USER_AGENT}) as client:
                resp = await client.get(PHOTON_URL, params={"q": query, "limit": max(1, min(limit, 10)), "lang": "en"})
                resp.raise_for_status()
                data = resp.json()
            break
        except Exception as e:  # transient network/DNS hiccups: one retry
            last_exc = e
    if data is None:
        raise RuntimeError(f"Photon lookup failed ({type(last_exc).__name__})") from last_exc
    results = [r for r in (normalize_feature(f) for f in data.get("features", [])) if r]
    _cache[key] = (time.time(), results)
    if len(_cache) > 512:  # bound memory
        _cache.pop(next(iter(_cache)))
    return results[:limit]
