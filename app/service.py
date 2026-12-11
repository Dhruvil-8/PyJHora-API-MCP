"""Headless PyJHora compute layer.

Every public function acquires COMPUTE_LOCK before touching PyJHora global
settings (ayanamsa mode, node flags, planet lists), then releases it. All
computation is the PyJHora/JHora engine's; this module only adapts its
return values into the stable API contract shared with the Rust backend.
"""
from __future__ import annotations

import contextlib
import copy
import inspect
import io
import json
import os
import threading
import time
from datetime import datetime, timedelta
from functools import lru_cache

# PyJHora modules print path diagnostics to stdout at import time. Keep the
# deployed service logs clean (warnings/errors only) unless LOG_LEVEL=DEBUG.
_DEBUG_IMPORT = os.environ.get("LOG_LEVEL", "").upper() == "DEBUG"
_jhora_cm = contextlib.nullcontext() if _DEBUG_IMPORT else contextlib.redirect_stdout(io.StringIO())
with _jhora_cm:
    from jhora import const, utils
    from jhora.panchanga import drik

from app import serializers as S

COMPUTE_LOCK = threading.RLock()

PLANETS = ["Sun", "Moon", "Mars", "Mercury", "Jupiter", "Venus", "Saturn", "Rahu", "Ketu"]
_CONST_BY_NAME = {
    "Sun": const._SUN, "Moon": const._MOON, "Mars": const._MARS, "Mercury": const._MERCURY,
    "Jupiter": const._JUPITER, "Venus": const._VENUS, "Saturn": const._SATURN,
    "Rahu": const._RAHU, "Ketu": const._KETU,
}
AYANAMSA_MAP = {
    "lahiri": "LAHIRI", "raman": "RAMAN", "kp": "KP", "krishnamurti": "KP",
    "truechitra": "TRUE_CITRA", "true_chitra": "TRUE_CITRA",
    "yukteshwar": "YUKTESHWAR", "pushyapaksha": "TRUE_PUSHYA", "pushya-paksha": "TRUE_PUSHYA",
    "truepushya": "TRUE_PUSHYA", "fagan": "FAGAN", "suryasiddhanta": "SURYASIDDHANTA",
    "sscitra": "SS_CITRA", "true_lahiri": "TRUE_LAHIRI",
}
# Standard 27 nitya-yoga names (index 16 = Siddhi, matching PyJHora/Rust panchanga).
YOGA_NAMES = ["Vishkumbha", "Priti", "Ayushman", "Saubhagya", "Shobhana", "Atiganda",
              "Sukarma", "Dhriti", "Shoola", "Ganda", "Vriddhi", "Dhruva", "Vyaghata",
              "Harshana", "Vajra", "Siddhi", "Vyatipata", "Variyan", "Parigha", "Shiva",
              "Siddha", "Sadhya", "Shubha", "Shukla", "Brahma", "Mahendra", "Vaidhriti"]
TITHI_NAMES = ["Pratipada", "Dwitiya", "Tritiya", "Chaturthi", "Panchami", "Shashthi",
               "Saptami", "Ashtami", "Navami", "Dashami", "Ekadashi", "Dwadashi",
               "Trayodashi", "Chaturdashi", "Purnima"]

_cache: dict[str, tuple[float, object]] = {}
_CACHE_TTL = 3600
_CACHE_MAX = 512


def _cache_get(key: str):
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < _CACHE_TTL:
        return copy.deepcopy(hit[1])
    return None


def _cache_put(key: str, value):
    if len(_cache) >= _CACHE_MAX:
        _cache.pop(next(iter(_cache)))
    _cache[key] = (time.time(), copy.deepcopy(value))


def parse_offset_hours(value) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip()
    sign = -1 if s.startswith("-") else 1
    s = s.lstrip("+-")
    parts = s.split(":")
    hours = int(parts[0]) if parts else 0
    minutes = int(parts[1]) if len(parts) > 1 else 0
    seconds = int(parts[2]) if len(parts) > 2 else 0
    return sign * (hours + minutes / 60 + seconds / 3600)


def setup_profile(profile: dict) -> dict:
    """Must be called under COMPUTE_LOCK. Returns the echoed profile dict."""
    ayan_in = str(profile.get("ayanamsa", "Lahiri"))
    node_in = str(profile.get("node_type", "Mean"))
    house_in = str(profile.get("house_system", "WholeSign"))
    year_in = str(profile.get("dasha_year", "Sidereal365.256363004"))
    key = ayan_in.lower().replace(" ", "")
    if key != "tropical":
        mode = AYANAMSA_MAP.get(key)
        if mode is None:
            raise ValueError(f"Unsupported ayanamsa: {ayan_in}. Supported: {sorted(set(AYANAMSA_MAP.values())) + ['Tropical']}")
        drik.set_ayanamsa_mode(mode)
    else:
        try:
            drik.set_tropical_planets()
        except Exception:
            const._TROPICAL_MODE = True  # type: ignore[attr-defined]
    use_true = node_in.lower() == "true"
    const._use_true_nodes_for_rahu_ketu = use_true
    try:
        drik.set_planet_list(set_rahu_ketu_as_true_nodes=use_true)
    except Exception:
        pass
    return {"ayanamsa": ayan_in, "node_type": "True" if use_true else "Mean",
            "house_system": house_in, "dasha_year": year_in,
            "_node_true": use_true, "_tropical": key == "tropical"}


def _birth_context(birth: dict):
    dd, mm, yyyy = [int(x) for x in birth["date"].split("/")]
    parts = [int(x) for x in str(birth["time"]).split(":")]
    hh, mi = parts[0], parts[1] if len(parts) > 1 else 0
    ss = parts[2] if len(parts) > 2 else 0
    tz = parse_offset_hours(birth.get("timezone_offset_hours", birth.get("timezone", 0)))
    place = drik.Place(birth.get("city") or "Custom", float(birth["lat"]), float(birth["lon"]), tz)
    dob = drik.Date(yyyy, mm, dd)
    tob = (hh, mi, ss)
    jd_local = utils.julian_day_number(dob, tob)
    return dob, tob, place, jd_local, jd_local - tz / 24.0, tz


def _node_longitude(jd_utc: float, use_true: bool, tropical: bool) -> float:
    """Rahu longitude computed directly via Swiss Ephemeris with the profile's
    node type. (Verified against PyJHora parity runs: its internal node-flag
    plumbing does not always honour the requested mean/true setting.)"""
    import swisseph as swe

    node_id = swe.TRUE_NODE if use_true else swe.MEAN_NODE
    flags = swe.FLG_SWIEPH | swe.FLG_SPEED
    if not tropical:
        flags |= swe.FLG_SIDEREAL
    result, _ = swe.calc_ut(jd_utc, node_id, flags)
    return float(result[0]) % 360


def _speed(jd_utc: float, swe_id: int, tropical: bool):
    try:
        import swisseph as swe

        flags = swe.FLG_SWIEPH | swe.FLG_SPEED
        if not tropical:
            flags |= swe.FLG_SIDEREAL
        result, _ = swe.calc_ut(jd_utc, swe_id, flags)
        return float(result[3])
    except Exception:
        return None


def _planet_record(name, longitude, ctx, sun_longitude, lagna_sign):
    sign = S.SIGN_CODES[int(longitude // 30) % 12]
    deg = longitude % 30
    nak, pada = S.nakshatra_pada(longitude)
    rec = {
        "name": name,
        "sign": sign,
        "sign_degree": round(deg, 6),
        "full_degree": round(longitude % 360, 6),
        "house": S.house_from(sign, lagna_sign),
        "nakshatra": nak,
        "nakshatra_pada": pada,
    }
    dig = S.dignity(name, sign, deg)
    if dig:
        rec["dignity"] = dig
    if name in ("Rahu", "Ketu"):
        rec["retrograde"] = True  # nodes are always retrograde in mean/true motion convention used here
    else:
        spd = _speed(ctx["jd_utc"], _CONST_BY_NAME[name], ctx["tropical"])
        if spd is not None:
            rec["speed"] = spd
            rec["retrograde"] = spd < 0
    if name == "Sun":
        rec["combust"] = False  # the Sun itself is never "combust"
    elif name not in ("Rahu", "Ketu") and sun_longitude is not None:
        rec["combust"] = S.is_combust(name, longitude, sun_longitude)
    return rec


ALL_VARGAS = (2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 16, 20, 24, 27, 30, 40, 45, 60)


def chart_core(birth: dict, profile: dict, varga_factors=ALL_VARGAS):
    """Locked compute: returns (result_dict, ctx). Caller must hold lock via wrapper."""
    ctx_profile = setup_profile(profile)
    dob, tob, place, jd_local, jd_utc, tz = _birth_context(birth)
    ctx = {"jd_local": jd_local, "jd_utc": jd_utc, "place": place, "dob": dob, "tob": tob,
           "tz": tz, "tropical": ctx_profile["_tropical"], "node_true": ctx_profile["_node_true"]}
    asc = drik.ascendant(jd_local, place)
    lagna_idx, lagna_deg = int(asc[0]), float(asc[1])
    lagna_sign = S.SIGN_CODES[lagna_idx]
    lagna_long = lagna_idx * 30 + lagna_deg

    longs = {}
    for name in ["Sun", "Moon", "Mars", "Mercury", "Jupiter", "Venus", "Saturn"]:
        longs[name] = float(drik.sidereal_longitude(jd_utc, _CONST_BY_NAME[name])) % 360
    rahu = _node_longitude(jd_utc, ctx["node_true"], ctx["tropical"])
    longs["Rahu"] = rahu
    longs["Ketu"] = (rahu + 180) % 360

    planets = []
    for name in PLANETS:
        rec = _planet_record(name, longs[name], ctx, longs.get("Sun"), lagna_sign)
        planets.append(rec)
    by_name = {p["name"]: p for p in planets}

    vargas = {}
    for factor in varga_factors:
        if factor == 1:
            continue
        # PVR Ch.6 per-varga starting-sign rules (serializers.varga_sign);
        # PyJHora's generic dasavarga_from_long does not implement the
        # special D2/D3/D4/D5/D10/D12/D30 rules.
        l_sign, l_deg = S.varga_sign(lagna_long, factor)
        vplanets = []
        for name in PLANETS:
            sc, deg_in = S.varga_sign(longs[name], factor)
            vplanets.append({
                "name": name, "sign": sc, "sign_degree": round(float(deg_in), 6),
                "full_degree": round(S.longitude_of(sc, float(deg_in)), 6),
                "deg_in_sign": round(float(deg_in), 6),
                "house": S.house_from(sc, l_sign),
            })
        vargas[f"D{factor}"] = {
            "lagna": {"sign": l_sign, "sign_degree": round(float(l_deg), 6),
                      "longitude_deg": round(S.longitude_of(l_sign, float(l_deg)), 6)},
            "planets": vplanets,
        }

    houses = []
    for i in range(12):
        sc = S.SIGN_CODES[(lagna_idx + i) % 12]
        houses.append({"number": i + 1, "sign": sc, "lord": S.SIGN_LORD[sc],
                       "occupants": [p["name"] for p in planets if p["sign"] == sc]})

    # Upagraha longitudes (Maandi/Gulika) via engine drik functions.
    upagrahas = {}
    for _up_name, _up_fn in [("Maandi", "maandi_longitude"), ("Gulika", "gulika_longitude")]:
        try:
            _v = getattr(drik, _up_fn)(dob, tob, place)
            _sc = S.SIGN_CODES[int(_v[0]) % 12]
            _lon = S.longitude_of(_sc, float(_v[1]) % 30)
            _nak, _pada = S.nakshatra_pada(_lon)
            upagrahas[_up_name] = {"sign": _sc, "sign_degree": round(float(_v[1]) % 30, 6),
                                   "longitude_deg": round(_lon, 6), "nakshatra": _nak,
                                   "nakshatra_pada": _pada, "house": S.house_from(_sc, lagna_sign)}
        except Exception:
            pass

    result = {
        "profile": {k: v for k, v in ctx_profile.items() if not k.startswith("_")},
        "birth_date": birth["date"], "birth_time": birth["time"],
        "location": {"city": birth.get("city"), "lat": birth["lat"], "lon": birth["lon"], "tz": tz},
        "ascendant": {"sign": lagna_sign, "degree": round(lagna_long, 6),
                      "sign_degree": round(lagna_deg, 6),
                      "nakshatra": S.NAKSHATRAS[(int(asc[2]) - 1) % 27] if len(asc) > 2 else None},
        "planetary_table": planets,
        "upagrahas": upagrahas,
        "houses": houses,
        "divisional_charts": vargas,
    }
    return result, ctx, longs, by_name


def _positions_list(ctx):
    """PyJHora rasi_chart format: [[planet_idx,(rasi,deg)], ...] with 'L' first."""
    from jhora.horoscope.chart import charts

    return charts.rasi_chart(ctx["jd_local"], ctx["place"])


def _arudhas_block(positions, lagna_sign):
    try:
        from jhora.horoscope.chart import arudhas as arudha_mod

        vals = arudha_mod.bhava_arudhas_from_planet_positions(positions)
        out = {}
        for i, rasi_idx in enumerate(vals):
            sc = S.SIGN_CODES[int(rasi_idx) % 12]
            out[f"A{i + 1}"] = {"sign": sc, "lord": S.SIGN_LORD[sc], "source_house": i + 1,
                                "house_from_lagna": S.house_from(sc, lagna_sign)}
        return out
    except Exception as e:  # pragma: no cover - defensive
        return {"error": f"{type(e).__name__}: {e}"}


def _karakas_block(positions, by_name):
    try:
        from jhora.horoscope.chart import house as house_mod

        raw = house_mod.chara_karakas(positions)
        labels = {}
        if isinstance(raw, dict):
            for planet, label in raw.items():
                labels[str(label)] = str(planet)
        elif isinstance(raw, (list, tuple)):
            for item in raw:
                if isinstance(item, (list, tuple)) and len(item) >= 2:
                    labels[str(item[1])] = str(item[0])
        order = [("atma", "AK"), ("amatya", "AmK"), ("bhratri", "BK"), ("maitri", "MK"),
                 ("pitri", "PiK"), ("putra", "PK"), ("jnaati", "GK"), ("data", "DK")]
        out = []
        for key_part, label in order:
            planet = None
            for k, v in labels.items():
                if key_part in k.lower():
                    planet = v
                    break
            if planet:
                rec = {"rank": label, "karaka": label, "planet": planet}
                src = by_name.get(planet)
                if src:
                    rec["longitude_deg"] = src["full_degree"]
                    rec["sign"] = src["sign"]
                out.append(rec)
        # assign numeric ranks in canonical order
        for i, rec in enumerate(out, start=1):
            rec["rank"] = i
        # full names -> short planet names if PyJHora returned indices
        fixed = []
        for rec in out:
            p = rec["planet"]
            if p.isdigit() and int(p) < len(PLANETS):
                rec["planet"] = PLANETS[int(p)]
            fixed.append(rec)
        return fixed
    except Exception as e:  # pragma: no cover - defensive
        return {"error": f"{type(e).__name__}: {e}"}


def _ashtakavarga_block(positions, lagna_sign):
    try:
        from jhora.horoscope.chart import ashtakavarga as ash_mod

        lagna_rasi = S.SIGN_CODES.index(lagna_sign)
        per_sign: list[list[str]] = [[] for _ in range(12)]
        for entry in positions:
            if entry[0] == "L":
                continue
            p_idx, (rasi_i, _deg) = int(entry[0]), entry[1]
            per_sign[int(rasi_i)].append(str(p_idx))
        per_sign[lagna_rasi].append("L")
        house_list = ["".join(sorted(toks, key=lambda x: (x == "L", x))) if toks else "" for toks in per_sign]
        result = ash_mod.get_ashtaka_varga(house_list)
        bav, sav = {}, None
        if isinstance(result, (list, tuple)) and len(result) >= 2:
            binna, samudhaya = result[0], result[1]
            for i, planet in enumerate(["Sun", "Moon", "Mars", "Mercury", "Jupiter", "Venus", "Saturn"]):
                if i < len(binna):
                    bav[planet] = dict(zip(S.SIGN_CODES, [int(x) for x in binna[i]]))
            sav = dict(zip(S.SIGN_CODES, [int(x) for x in samudhaya])) if samudhaya else None
        out = {}
        if bav:
            out["bav"] = bav
        if sav:
            out["sav"] = sav
            out["sav_total"] = sum(sav.values())
        if bav:  # Sodhana (trikona + ekaadhipatya) pindas via engine module
            try:
                rp, gp, sp_ = ash_mod.sodhaya_pindas(binna, house_list)
                planets7 = ["Sun", "Moon", "Mars", "Mercury", "Jupiter", "Venus", "Saturn"]
                out["sodhana_pindas"] = {
                    planet: {"rasi_pinda": int(rp[i]), "graha_pinda": int(gp[i]),
                             "sodhya_pinda": int(sp_[i])}
                    for i, planet in enumerate(planets7)
                    if i < len(rp) and i < len(gp) and i < len(sp_)}
                try:
                    sodhita = ash_mod._ekadhipatya_sodhana(
                        ash_mod._trikona_sodhana(binna), house_list)
                    out["sodhita_bav"] = {
                        planet: dict(zip(S.SIGN_CODES, [int(x) for x in sodhita[i]]))
                        for i, planet in enumerate(planets7) if i < len(sodhita)}
                except Exception:
                    pass
            except Exception:
                pass
        return out
    except Exception as e:  # pragma: no cover - defensive
        return {"error": f"{type(e).__name__}: {e}"}


def _special_lagnas(jd, place, lagna_sign, arudhas, karakamsha_sign):
    out = {}
    for key, fn_name in [("HL", "hora_lagna"), ("GL", "ghati_lagna"), ("SL", "sree_lagna"),
                         ("IL", "indu_lagna"), ("BL", "bhava_lagna"),
                         ("VL", "vighati_lagna"), ("PP", "pranapada_lagna"),
                         ("BBL", "bhrigu_bindhu_lagna")]:
        fn = getattr(drik, fn_name, None)
        if fn is None:
            continue
        try:
            v = fn(jd, place)
            if isinstance(v, (list, tuple)) and len(v) >= 2:
                sc = S.SIGN_CODES[int(v[0]) % 12]
                out[key] = {"sign": sc, "sign_degree": round(float(v[1]) % 30, 6),
                            "longitude_deg": round(S.longitude_of(sc, float(v[1]) % 30), 6)}
            elif isinstance(v, (int, float)):
                sc = S.SIGN_CODES[int(float(v) // 30) % 12]
                out[key] = {"sign": sc, "longitude_deg": round(float(v) % 360, 6)}
        except Exception:
            continue
    if arudhas and isinstance(arudhas, dict):
        if "A1" in arudhas:
            out["AL"] = {"sign": arudhas["A1"]["sign"], "house_from_lagna": arudhas["A1"].get("house_from_lagna")}
        if "A12" in arudhas:
            out["UL"] = {"sign": arudhas["A12"]["sign"], "house_from_lagna": arudhas["A12"].get("house_from_lagna")}
    if karakamsha_sign:
        out["Karakamsa"] = {"sign": karakamsha_sign}
    return out


def _pivot_periods(rows, depth):
    """Pivot flat [lords_tuple, start_tuple, duration] rows into nested periods."""
    child_key = {1: "antardashas", 2: "pratyantardashas"}

    def node_from(prefix, items, level):
        children = {}
        order = []
        for lords, start, dur in items:
            if len(lords) == len(prefix):
                continue
            key = lords[len(prefix)]
            if key not in children:
                children[key] = []
                order.append(key)
            children[key].append((lords, start, dur))
        out = []
        for idx, key in enumerate(order):
            group = children[key]
            start = group[0][1]
            nxt = children[order[idx + 1]][0][1] if idx + 1 < len(order) else None
            node = {"lord": key, "start": S.tuple_to_iso_date(start)}
            if nxt is not None:
                node["end"] = S.tuple_to_iso_date(nxt)
            subs = node_from(prefix + [key], group, level + 1)
            if subs:
                node[child_key.get(level, f"level{level}s")] = subs
            out.append(node)
        return out

    return node_from([], rows, 1)


def vimshottari_dasha(birth, profile, depth=3, tribhagi=False):
    with COMPUTE_LOCK:
        setup_profile(profile)
        dob, tob, place, jd_local, jd_utc, tz = _birth_context(birth)
        from jhora.horoscope.dhasa.graha import vimsottari

        balance, rows = vimsottari.get_dhasa_bhukthi(
            jd_local, place, dhasa_level_index=depth, use_tribhagi_variation=tribhagi)
        norm = []
        for r in rows:
            lords = tuple(PLANETS[int(x)] if isinstance(x, (int, float)) and 0 <= int(x) < 9 else str(x) for x in r[0])
            norm.append((lords, r[1], r[2] if len(r) > 2 else None))
        periods = _pivot_periods(norm, depth)
        return {"system": "Vimshottari", "depth": depth,
                "engine_balance_raw": list(balance) if isinstance(balance, (list, tuple)) else balance,
                "periods": periods, "profile": {k: v for k, v in profile.items()}}


def _map_lord_token(x, lord_kind):
    if lord_kind == "sign":
        if isinstance(x, (int, float)) and 0 <= int(x) <= 11:
            return S.SIGN_CODES[int(x)]
        return str(x)
    if lord_kind == "karaka":
        return str(x)
    return PLANETS[int(x)] if isinstance(x, (int, float)) and 0 <= int(x) < 9 else str(x)


def _normalize_rows(rows_raw, lord_kind, place):
    norm = []
    for r in rows_raw or []:
        if not isinstance(r, (list, tuple)) or len(r) < 2:
            continue
        # 4-element rows: [lord1, lord2, start, extra] (narayana/kendradi style)
        if len(r) >= 4 and isinstance(r[2], (list, tuple, str)) and not isinstance(r[0], (list, tuple)):
            lords = (_map_lord_token(r[0], lord_kind), _map_lord_token(r[1], lord_kind))
            start = r[2]
        elif isinstance(r[0], (list, tuple)):
            lords = tuple(_map_lord_token(x, lord_kind) for x in r[0])
            start = r[1]
        else:
            lords = (_map_lord_token(r[0], lord_kind),)
            start = r[1]
        if isinstance(start, (int, float)) and float(start) > 2400000:  # Julian day
            y, m, d, fh = utils.jd_to_local(float(start), place)
            start = (y, m, d, fh)
        elif isinstance(start, str):  # some modules return formatted date strings
            parsed = None
            for fmt in ("%Y-%m-%d %I:%M:%S %p", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
                try:
                    dt = datetime.strptime(start.strip(), fmt)
                    parsed = (dt.year, dt.month, dt.day,
                              dt.hour + dt.minute / 60 + dt.second / 3600)
                    break
                except ValueError:
                    continue
            if parsed is None:
                continue
            start = parsed
        elif not (isinstance(start, (list, tuple)) and len(start) >= 3):
            continue
        dur = (r[2] if len(r) > 2 and isinstance(r[2], (int, float))
               else (r[-1] if len(r) >= 4 and isinstance(r[-1], (int, float)) else None))
        norm.append((lords, start, dur))
    return norm


def _generic_graha_dasha(module_path, birth, profile, depth, lord_kind="planet", fn_candidates=None):
    """Try the cloned graha-dasha module pattern; raise RuntimeError if unsupported."""
    import importlib

    with COMPUTE_LOCK:
        setup_profile(profile)
        dob, tob, place, jd_local, jd_utc, tz = _birth_context(birth)
        mod = importlib.import_module(module_path)
        fn = None
        for cand in (fn_candidates or ("get_dhasa_bhukthi", "get_rashmi_dhasa_bhukthi",
                                      "get_ashtaka_varga_dhasa_bhukthi", "get_dhasa_antardhasa")):
            if hasattr(mod, cand):
                fn = getattr(mod, cand)
                break
        if fn is None:
            raise RuntimeError(f"{module_path} exposes no dasha entry point")
        params = list(inspect.signature(fn).parameters)
        level_kw = next((p for p in params if "level" in p), None)
        kwargs = {level_kw: depth} if level_kw else {}
        attempts = [(jd_local, place)] if params and params[0] == "jd" else [(dob, tob, place), (jd_local, place)]
        result = None
        last_exc = None
        for args in attempts:
            try:
                result = fn(*args, **kwargs)
                break
            except TypeError as e:
                last_exc = e
                continue
        if result is None:
            raise RuntimeError(f"{module_path} call failed: {type(last_exc).__name__}: {last_exc}") from last_exc
        # Return shapes vary by module age:
        #   Lists of rows directly: Yogini/Ashtottari/Moola/Kaala [[lords,start,dur],...]
        #   Vimshottari: (balance, rows)
        #   Some newer modules: (balance, start, rows)
        balance_raw = None
        if (isinstance(result, list) and result and isinstance(result[0], (list, tuple))
                and result[0] and isinstance(result[0][0], (list, tuple))):
            rows_raw = result
        elif isinstance(result, (list, tuple)) and len(result) >= 3 and isinstance(result[2], list):
            balance_raw, rows_raw = result[0], result[2]
        elif isinstance(result, (list, tuple)) and len(result) >= 2 and isinstance(result[1], list):
            balance_raw, rows_raw = result[0], result[1]
        else:
            rows_raw = result
        norm = _normalize_rows(rows_raw, lord_kind, place)
        try:
            periods = _pivot_periods(norm, depth) if norm else []
        except Exception as e:
            raise RuntimeError(f"{module_path} output could not be normalized: {type(e).__name__}: {e}") from e
        return {"system": module_path.rsplit(".", 1)[-1], "depth": depth,
                "engine_balance_raw": list(balance_raw) if isinstance(balance_raw, (list, tuple)) else balance_raw,
                "periods": periods,
                "note": "Generic graha-dasha adapter over PyJHora module output."}


GRAHA_DASHAS = {
    "ashtottari": "jhora.horoscope.dhasa.graha.ashtottari",
    "yogini": "jhora.horoscope.dhasa.graha.yogini",
    "shodasottari": "jhora.horoscope.dhasa.graha.shodasottari",
    "dwadasottari": "jhora.horoscope.dhasa.graha.dwadasottari",
    "panchottari": "jhora.horoscope.dhasa.graha.panchottari",
    "satabdika": "jhora.horoscope.dhasa.graha.sataatbika",
    "tara": "jhora.horoscope.dhasa.graha.tara",
    "moola": "jhora.horoscope.dhasa.graha.moola",
    "kaala": "jhora.horoscope.dhasa.graha.kaala",
    "karaka": "jhora.horoscope.dhasa.graha.karaka",
    "aayu": "jhora.horoscope.dhasa.graha.aayu",
    "buddhigathi": "jhora.horoscope.dhasa.graha.buddhi_gathi",
    "naisargika": "jhora.horoscope.dhasa.graha.naisargika",
    "tithiashtottari": "jhora.horoscope.dhasa.graha.tithi_ashtottari",
    "tithiyogini": "jhora.horoscope.dhasa.graha.tithi_yogini",
    "chaturaseeti": "jhora.horoscope.dhasa.graha.chathuraaseethi_sama",
    "dwisaptati": "jhora.horoscope.dhasa.graha.dwisatpathi",
    "shashtisama": "jhora.horoscope.dhasa.graha.shastihayani",
    "shattrimsa": "jhora.horoscope.dhasa.graha.shattrimsa_sama",
    "saptharishi": "jhora.horoscope.dhasa.graha.saptharishi_nakshathra",
    "rashmi": "jhora.horoscope.dhasa.graha.rashmi",
    "panchasvara": "jhora.horoscope.dhasa.panchasvara",
    "karana_chathuraaseethi": "jhora.horoscope.dhasa.graha.karana_chathuraaseethi_sama",
    "karana_chathuraseethi": "jhora.horoscope.dhasa.graha.karana_chathuraaseethi_sama",
    "ashtakavarga_dasha": "jhora.horoscope.dhasa.graha.ashtaka_varga",
    "yoga_vimsottari": "jhora.horoscope.dhasa.graha.yoga_vimsottari",
}

# Rasi dashas: system -> (module, [entry-point candidates]); lords are SIGNS.
RASI_DASHAS = {
    "narayana": ("jhora.horoscope.dhasa.raasi.narayana", ["narayana_dhasa_for_rasi_chart"]),
    "sudasa": ("jhora.horoscope.dhasa.raasi.sudasa", ["get_dhasa_bhukthi"]),
    "drig": ("jhora.horoscope.dhasa.raasi.drig", ["get_dhasa_antardhasa", "drig_dhasa"]),
    "shoola": ("jhora.horoscope.dhasa.raasi.shoola", ["get_dhasa_bhukthi", "get_dhasa_antardhasa"]),
    "niryaana": ("jhora.horoscope.dhasa.raasi.niryaana", ["get_dhasa_bhukthi", "get_dhasa_antardhasa"]),
    "kalachakra": ("jhora.horoscope.dhasa.raasi.kalachakra", ["get_dhasa_bhukthi", "get_dhasa_antardhasa"]),
    "chara": ("jhora.horoscope.dhasa.raasi.chara", ["get_dhasa_antardhasa", "get_dhasa_bhukthi"]),
    "lagna_kendradi": ("jhora.horoscope.dhasa.raasi.lagna_kendraadhi",
                       ["get_lagna_kendradhi_rasi_bhukthi", "kendradhi_rasi_dhasa", "lagna_kendradhi_rasi_dhasa"]),
    "kendradi_rasi": ("jhora.horoscope.dhasa.raasi.kendradhi_rasi", ["kendradhi_rasi_dhasa", "karaka_kendradhi_rasi_dhasa"]),
    "brahma": ("jhora.horoscope.dhasa.raasi.brahma", ["get_dhasa_antardhasa", "get_dhasa_bhukthi"]),
    "mandooka": ("jhora.horoscope.dhasa.raasi.mandooka", ["get_dhasa_antardhasa", "get_dhasa_bhukthi"]),
    "padhanadhamsa": ("jhora.horoscope.dhasa.raasi.padhanadhamsa", ["get_dhasa_antardhasa", "get_dhasa_bhukthi"]),
    "sthira": ("jhora.horoscope.dhasa.raasi.sthira", ["get_dhasa_antardhasa", "get_dhasa_bhukthi"]),
    "trikona": ("jhora.horoscope.dhasa.raasi.trikona", ["get_dhasa_bhukthi", "get_dhasa_antardhasa", "trikona_dhasa"]),
    "varnada": ("jhora.horoscope.dhasa.raasi.varnada", ["get_dhasa_bhukthi", "get_dhasa_antardhasa", "varnada_dhasa"]),
    "yogardha": ("jhora.horoscope.dhasa.raasi.yogardha", ["get_dhasa_bhukthi", "get_dhasa_antardhasa", "yogardha_dhasa"]),
    "lagnamsaka": ("jhora.horoscope.dhasa.raasi.lagnamsaka", ["get_dhasa_bhukthi", "get_dhasa_antardhasa", "lagnamsaka_dhasa"]),
    "paryaaya": ("jhora.horoscope.dhasa.raasi.paryaaya", ["get_dhasa_bhukthi", "get_dhasa_antardhasa", "paryaaya_dhasa"]),
    "tara_lagna": ("jhora.horoscope.dhasa.raasi.tara_lagna", ["get_dhasa_bhukthi", "get_dhasa_antardhasa", "tara_lagna_dhasa"]),
    "sandhya": ("jhora.horoscope.dhasa.raasi.sandhya", ["get_dhasa_bhukthi", "get_dhasa_antardhasa", "sandhya_dhasa"]),
    "raashiyanka": ("jhora.horoscope.dhasa.raasi.raashiyanka", ["get_dhasa_bhukthi", "get_dhasa_antardhasa", "raashiyanka_dhasa"]),
    "chathurvidha_utthara": ("jhora.horoscope.dhasa.raasi.chathurvidha_utthara",
                             ["get_dhasa_bhukthi", "get_dhasa_antardhasa", "chathurvidha_utthara_dhasa"]),
    "moola_rasi": ("jhora.horoscope.dhasa.raasi.moola", ["get_dhasa_bhukthi", "get_dhasa_antardhasa", "moola_dhasa"]),
    "nirayana": ("jhora.horoscope.dhasa.raasi.nirayana", ["nirayana_shoola_dhasa_bhukthi", "nirayana_shoola_dhasa"]),
    "navamsa": ("jhora.horoscope.dhasa.raasi.navamsa", ["get_dhasa_antardhasa"]),
    "karaka_kendraadhi": ("jhora.horoscope.dhasa.raasi.karaka_kendraadhi",
                          ["karaka_kendradhi_rasi_dhasa", "get_karaka_kendradhi_rasi_bhukthi"]),
    "chakra": ("jhora.horoscope.dhasa.raasi.chakra", ["get_dhasa_antardhasa"]),
}

ANNUAL_DASHAS = {
    "mudda": "_get_annual_dhasa_bhukthi",
    "patyayini": "_get_patyatini_dhasa_bhukthi",
    "varsha_narayana": "_get_varsha_narayana_dhasa",
    "varsha_vimsottari": "_get_varsha_vimsottari_dhasa",
}


def _live_transits(birth: dict, profile: dict):
    """Current-moment transits (fresh on every call; never cached)."""
    from datetime import datetime, timezone

    import swisseph as swe

    now = datetime.now(timezone.utc)
    jd_now_utc = swe.julday(now.year, now.month, now.day,
                            now.hour + now.minute / 60 + now.second / 3600)
    with COMPUTE_LOCK:
        setup_profile(profile)
        core = _transits_core(birth, profile, jd_now_utc)
    return {**core, "live": True, "as_of_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ")}


def chart_full(birth: dict, profile: dict, modules=("core", "vargas", "dasha", "ashtakavarga", "transits")):
    # Live transits are computed fresh per call and never cached with the chart.
    want_transits = "transits" in modules
    cache_modules = tuple(m for m in modules if m != "transits") or ("core",)
    # Unambiguous composite key: JSON with sorted keys (dict-repr concatenation
    # could collide across different payloads with crafted separator content).
    key = "full:" + json.dumps([birth, profile, list(cache_modules)], sort_keys=True, default=str)
    hit = _cache_get(key)
    if hit is not None:
        if want_transits:
            hit["transits"] = _live_transits(birth, profile)
        return hit
    with COMPUTE_LOCK:
        result, ctx, longs, by_name = chart_core(birth, profile)
        lagna_sign = result["ascendant"]["sign"]
        positions = _positions_list(ctx)
        if "ashtakavarga" in modules:
            result["ashtakavarga"] = _ashtakavarga_block(positions, lagna_sign)
        if "jaimini" in modules or "core" in modules:
            arudhas = _arudhas_block(positions, lagna_sign)
            d9 = result["divisional_charts"].get("D9", {})
            ak_planet = None
            karakas = _karakas_block(positions, by_name)
            if isinstance(karakas, list):
                for rec in karakas:
                    if rec.get("karaka") == "AK":
                        ak_planet = rec.get("planet")
            karakamsa_sign = None
            if ak_planet and d9.get("planets"):
                for p in d9["planets"]:
                    if p["name"] == ak_planet:
                        karakamsa_sign = p["sign"]
            result["jaimini"] = {
                "arudhas": arudhas,
                "chara_karakas": karakas,
                "special_lagnas": _special_lagnas(ctx["jd_local"], ctx["place"], lagna_sign, arudhas, karakamsa_sign),
            }
            try:  # Varnada lagnas per house (V1 = single Varnada Lagna, keyed VaL)
                from jhora.horoscope.chart import charts as _charts_mod

                _vdmap = {}
                for _vn, _vv in _charts_mod.varnada_lagna_longitudes(ctx["dob"], ctx["tob"], ctx["place"]):
                    _sc = S.SIGN_CODES[int(_vv[0]) % 12]
                    _vdmap[_vn] = {"sign": _sc, "sign_degree": round(float(_vv[1]) % 30, 6),
                                   "longitude_deg": round(S.longitude_of(_sc, float(_vv[1]) % 30), 6)}
                result["jaimini"]["varnada_lagnas"] = _vdmap
                if "V1" in _vdmap:
                    result["jaimini"]["special_lagnas"]["VaL"] = _vdmap["V1"]
            except Exception:
                pass
        if "dasha" in modules:
            result["vimshottari_timeline"] = vimshottari_dasha(birth, profile, depth=3)["periods"]
        # panchanga essentials (engine values)
        try:
            tithi_v = drik.tithi(ctx["jd_local"], ctx["place"])
            nak_v = drik.nakshatra(ctx["jd_local"], ctx["place"])
            result["panchanga"] = {
                "tithi_index": int(tithi_v[0]) if tithi_v else None,
                "nakshatra_index": int(nak_v[0]) if nak_v else None,
                "nakshatra": S.NAKSHATRAS[(int(nak_v[0]) - 1) % 27] if nak_v else None,
                "ayanamsha_degrees": round(float(drik.get_ayanamsa_value(ctx["jd_utc"])), 6),
            }
        except Exception:
            pass
    _cache_put(key, result)
    out = copy.deepcopy(result)
    if want_transits:
        out["transits"] = _live_transits(birth, profile)
    return out


def chart_rasi(birth: dict, profile: dict):
    with COMPUTE_LOCK:
        result, ctx, longs, by_name = chart_core(birth, profile, varga_factors=())
        positions = _positions_list(ctx)
        result["jaimini"] = {"arudhas": _arudhas_block(positions, result["ascendant"]["sign"])}
        return result


def chart_varga(birth: dict, profile: dict, division: str):
    factor = int(str(division).lstrip("D"))
    with COMPUTE_LOCK:
        result, ctx, longs, by_name = chart_core(birth, profile, varga_factors=(factor,))
        return {"division": f"D{factor}", "chart": result["divisional_charts"][f"D{factor}"],
                "profile": result["profile"]}


def _norm_system(system: str) -> str:
    return str(system).lower().replace(" ", "").replace("_", "").replace("-", "")


def dasha_periods(birth: dict, profile: dict, system: str, depth: int = 2, years_completed: int = 1):
    return _dasha_dispatch(birth, profile, system, depth, years_completed)


def _dasha_dispatch(birth, profile, system, depth=2, years_completed=1):
    system_key = _norm_system(system)
    if system_key in ("vimshottari", "vimshottarijanma"):
        return vimshottari_dasha(birth, profile, depth=depth)
    if system_key in ("tribhagivimshottari", "tribhagi"):
        return vimshottari_dasha(birth, profile, depth=depth, tribhagi=True)
    graha_norm = {_norm_system(k): v for k, v in GRAHA_DASHAS.items()}
    if system_key in graha_norm:
        return _generic_graha_dasha(graha_norm[system_key], birth, profile, depth)
    rasi_norm = {_norm_system(k): v for k, v in RASI_DASHAS.items()}
    if system_key in rasi_norm:
        module_path, candidates = rasi_norm[system_key]
        return _generic_graha_dasha(module_path, birth, profile, depth,
                                    lord_kind="sign", fn_candidates=candidates)
    if system_key == "sudarsana":
        return sudarsana_dasha(birth, profile)
    annual_norm = {_norm_system(k): v for k, v in ANNUAL_DASHAS.items()}
    if system_key in annual_norm:
        return annual_dasha(birth, profile, system_key, years_completed)
    supported = (["vimshottari", "tribhagi"] + sorted(GRAHA_DASHAS) + sorted(RASI_DASHAS)
                 + ["sudarsana"] + sorted(ANNUAL_DASHAS))
    raise ValueError(f"Unsupported dasha system in this build: {system}. Supported: {', '.join(supported)}")


def _transits_core(birth: dict, profile: dict, jd_t_utc: float):
    """Transit planets at a UTC Julian day. Caller holds COMPUTE_LOCK and has
    already run setup_profile(profile) (chart_core / transits_at do)."""
    _dob, _tob, place, jd_birth, _jd_utc, tz_birth = _birth_context(birth)
    asc = drik.ascendant(jd_birth, place)
    lagna_sign = S.SIGN_CODES[int(asc[0])]
    tropical = str(profile.get("ayanamsa", "")).lower() == "tropical"
    node_true = str(profile.get("node_type", "Mean")).lower() == "true"
    longs = {}
    for name in ["Sun", "Moon", "Mars", "Mercury", "Jupiter", "Venus", "Saturn"]:
        longs[name] = float(drik.sidereal_longitude(jd_t_utc, _CONST_BY_NAME[name])) % 360
    rahu = _node_longitude(jd_t_utc, node_true, tropical)
    longs["Rahu"], longs["Ketu"] = rahu, (rahu + 180) % 360
    # Natal Moon sign comes from the BIRTH moment, not the transit moment.
    natal_moon_long = float(drik.sidereal_longitude(jd_birth - tz_birth / 24.0, const._MOON)) % 360
    moon_sign = S.SIGN_CODES[int(natal_moon_long // 30) % 12]
    planets = []
    for name in PLANETS:
        sc = S.SIGN_CODES[int(longs[name] // 30)]
        rec = {"name": name, "sign": sc, "sign_degree": round(longs[name] % 30, 6),
               "full_degree": round(longs[name], 6),
               "house_from_lagna": S.house_from(sc, lagna_sign),
               "house_from_moon": S.house_from(sc, moon_sign)}
        if name not in ("Rahu", "Ketu"):
            spd = _speed(jd_t_utc, _CONST_BY_NAME[name], tropical)
            if spd is not None:
                rec["retrograde"] = spd < 0
        planets.append(rec)
    sat_diff = (S.SIGN_CODES.index(S.SIGN_CODES[int(longs["Saturn"] // 30)]) - S.SIGN_CODES.index(moon_sign)) % 12
    sade = None
    if sat_diff in (11, 0, 1):
        phase = {11: "Phase 1: Rising", 0: "Phase 2: Peak", 1: "Phase 3: Setting"}[sat_diff]
        sade = {"is_active": True, "phase": phase, "saturn_sign": S.SIGN_CODES[int(longs["Saturn"] // 30)],
                "moon_sign": moon_sign}
    return {"natal_lagna_sign": lagna_sign, "natal_moon_sign": moon_sign,
            "transit_planets": planets, "sade_sati": sade}


def transits_at(birth: dict, profile: dict, at_date: str, at_time: str, at_tz_hours: float):
    with COMPUTE_LOCK:
        setup_profile(profile)
        dd, mm, yyyy = [int(x) for x in at_date.split("/")]
        hh, mi = [int(x) for x in at_time.split(":")][:2]
        jd_t_local = utils.julian_day_number(drik.Date(yyyy, mm, dd), (hh, mi, 0))
        core = _transits_core(birth, profile, jd_t_local - at_tz_hours / 24.0)
        return {"transit_date": at_date, "transit_time": at_time, **core}


def tajaka_annual(birth: dict, profile: dict, target_year: int):
    with COMPUTE_LOCK:
        ctx_profile = setup_profile(profile)
        dob, tob, place, jd_local, jd_utc, tz = _birth_context(birth)
        from jhora.horoscope.transit import tajaka

        birth_year = int(birth["date"].split("/")[2])
        # PyJHora annual_chart counts inclusively: years=1 is the first return
        # after birth, so target 2026 for a 1990 birth needs years=37
        # (verified: years=37 -> pravesh in 2026; years=36 -> 2025).
        years = target_year - birth_year + 1
        if years < 1:
            raise ValueError("target_year must be after birth year")
        positions, pravesh = tajaka.annual_chart(jd_local, place, years=years)
        lagna_entry = next(p for p in positions if p[0] == "L")
        lagna_sign = S.SIGN_CODES[int(lagna_entry[1][0])]
        # Retrograde at the varsha-pravesh moment (speed sign via Swiss Eph).
        jd_pravesh_utc = None
        try:
            (py_, pm_, pd_), ptime = pravesh
            ph, pmi, ps = [int(x) for x in str(ptime).split(":")][:3]
            jd_pravesh_utc = utils.julian_day_number(drik.Date(int(py_), int(pm_), int(pd_)), (ph, pmi, ps)) - tz / 24.0
        except Exception:
            jd_pravesh_utc = None
        planets = []
        for entry in positions:
            if entry[0] == "L":
                continue
            rasi_i, deg = entry[1]
            sc = S.SIGN_CODES[int(rasi_i)]
            rec = {"name": PLANETS[int(entry[0])], "sign": sc,
                   "sign_degree": round(float(deg), 6),
                   "full_degree": round(S.longitude_of(sc, float(deg)), 6),
                   "house_from_annual_lagna": S.house_from(sc, lagna_sign)}
            pname = PLANETS[int(entry[0])]
            if pname in ("Rahu", "Ketu"):
                rec["retrograde"] = True
            elif jd_pravesh_utc is not None:
                spd = _speed(jd_pravesh_utc, _CONST_BY_NAME[pname], ctx_profile["_tropical"])
                if spd is not None:
                    rec["retrograde"] = spd < 0
            planets.append(rec)
        out = {"target_year": target_year, "varsha_pravesh_local": list(pravesh) if pravesh else None,
               "annual_lagna": {"sign": lagna_sign, "sign_degree": round(float(lagna_entry[1][1]), 6),
                                "longitude_deg": round(S.longitude_of(lagna_sign, float(lagna_entry[1][1])), 6)},
               "planets": planets}
        try:
            lord = tajaka.lord_of_the_year(jd_local, place, years)
            out["lord_of_the_year_raw"] = str(lord)[:300]
        except Exception as e:
            out["lord_of_the_year_error"] = f"{type(e).__name__}: {e}"
        try:
            from jhora.horoscope.transit import saham as saham_mod

            sahams = {}
            for sah in getattr(const, "_saham_list", []) or []:
                fn = getattr(saham_mod, f"{sah}_saham", None)
                if fn:
                    try:
                        val = float(fn(positions))
                        sc = S.SIGN_CODES[int(val // 30) % 12]
                        sahams[sah] = {"longitude_deg": round(val % 360, 6), "sign": sc,
                                       "sign_degree": round(val % 30, 6)}
                    except Exception:
                        continue
            out["sahams"] = sahams
        except Exception as e:
            out["sahams_error"] = f"{type(e).__name__}: {e}"
        # Tajaka yoga detection (engine pair/triple getters over annual positions)
        try:
            from jhora.horoscope.transit import tajaka_yoga as ty

            def _pn(x):
                return PLANETS[int(x)] if isinstance(x, (int, float)) and 0 <= int(x) < 9 else str(x)

            detected = {}
            for gname in ["get_ithasala_yoga_planet_pairs", "get_eesarpha_yoga_planet_pairs",
                          "get_manahoo_yoga_planet_pairs", "get_kamboola_yoga_planet_pairs",
                          "get_gairi_kamboola_yoga_planet_pairs", "get_khallasara_yoga_planet_pairs",
                          "get_radda_yoga_planet_pairs", "get_duhphali_kutta_yoga_planet_pairs",
                          "get_nakta_yoga_planet_triples", "get_yamaya_yoga_planet_triples"]:
                fn = getattr(ty, gname, None)
                if fn is None:
                    continue
                try:
                    # PyJHora triple-checkers print debug lines to stdout; keep logs clean.
                    with contextlib.redirect_stdout(io.StringIO()):
                        pairs = fn(positions)
                except Exception:
                    continue
                if pairs:
                    detected[gname] = [[_pn(x) for x in pair] if isinstance(pair, (list, tuple)) else str(pair)
                                       for pair in pairs]
            p_to_h = {}
            for entry in positions:
                if entry[0] == "L":
                    continue
                sc = S.SIGN_CODES[int(entry[1][0])]
                p_to_h[int(entry[0])] = S.house_from(sc, lagna_sign)
            for yname in ["ishkavala_yoga", "induvara_yoga"]:
                fn = getattr(ty, yname, None)
                if fn:
                    try:
                        if fn(p_to_h):
                            detected[yname] = True
                    except Exception:
                        pass
            out["yogas_detected"] = detected
        except Exception as e:
            out["yogas_error"] = f"{type(e).__name__}: {e}"
        return out


def next_eclipse(kind: str, at_date: str, at_time: str, lat: float, lon: float,
                 tz_hours: float, place_name: str = "Custom", backward: bool = False):
    with COMPUTE_LOCK:
        from jhora.panchanga import eclipse as ecl_mod

        dd, mm, yyyy = [int(x) for x in at_date.split("/")]
        hh, mi = [int(x) for x in at_time.split(":")][:2]
        jd_local = utils.julian_day_number(drik.Date(yyyy, mm, dd), (hh, mi, 0))
        # ecl_mod expects a drik.Place (it reads .elevation), not a plain tuple.
        place_obj = drik.Place(place_name, float(lat), float(lon), float(tz_hours))
        fn = ecl_mod.next_solar_eclipse if kind == "solar" else ecl_mod.next_lunar_eclipse
        res = fn(jd_local, place_obj, search_backward=backward)
        if not res:
            return {"found": False, "kind": kind}

        def conv_jd(jd):
            y, m, d, fh = utils.jd_to_local(float(jd), place_obj)
            return S.tuple_to_iso_date((y, m, d, fh))

        # Actual PyJHora returns: solar (type_str, [start, max, end] tuples);
        # lunar (type_str, [t0, bogus_max, t2, bogus, t4]) with an invalid
        # maximum tuple (year -4713) - filter implausible years, sort valid.
        if isinstance(res, (list, tuple)) and len(res) == 2 and isinstance(res[0], str):
            etype, times = res[0], list(res[1])
            valid = [t for t in times if isinstance(t, (list, tuple)) and len(t) >= 3
                     and isinstance(t[0], (int, float)) and 1800 <= int(t[0]) <= 2600]
            valid.sort(key=lambda t: (int(t[0]), int(t[1]), int(t[2]), float(t[3]) if len(t) > 3 else 0.0))
            convs = [S.tuple_to_iso_date(t) for t in valid]
            start_s = convs[0] if convs else None
            end_s = convs[-1] if convs else None

            def _is_max_valid(idx):
                return len(valid) == 3 and idx == 1

            max_s = convs[1] if len(valid) == 3 else None
            return {"found": True, "kind": kind, "eclipse_type": etype,
                    "start_local": start_s, "maximum_local": max_s, "end_local": end_s,
                    "raw_valid_times_local": convs,
                    "search_from_local": f"{at_date} {at_time}", "direction": "previous" if backward else "next"}
        convs = [conv_jd(x) for x in list(res)[:3]]
        return {"found": True, "kind": kind, "eclipse_type": None,
                "start_local": convs[0] if len(convs) > 0 else None,
                "maximum_local": convs[1] if len(convs) > 1 else None,
                "end_local": convs[2] if len(convs) > 2 else None,
                "search_from_local": f"{at_date} {at_time}", "direction": "previous" if backward else "next"}


def longevity_block(birth: dict, profile: dict):
    """Engine longevity classification (PyJHora prediction.longevity): lifespan
    category + Balarishta/Alpayu/Madhyayu check booleans. Calculation data
    only — not a lifespan or death-timing prediction."""
    with COMPUTE_LOCK:
        ctx_profile = setup_profile(profile)
        _dob, _tob, place, jd_local, _jd_utc, _tz = _birth_context(birth)
        from jhora.horoscope.prediction import longevity as lg

        names = {0: "Alpayu", 1: "Madhyayu", 2: "Poornayu"}
        out: dict = {}
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                code = lg.life_span_range(jd_local, place)
            out["life_span_classification"] = {"code": int(code),
                                                "name": names.get(int(code))}
        except Exception as e:
            out["life_span_classification_error"] = f"{type(e).__name__}: {e}"
        for key, fn_name in [("baladrishta_checks", "_baladrishta_checks"),
                             ("alpayu_checks", "_alpayu_checks"),
                             ("madhyayu_checks", "_madhyayu_checks")]:
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    vals = getattr(lg, fn_name)(jd_local, place)
                out[key] = [bool(v) for v in vals]
            except Exception as e:
                out[f"{key}_error"] = f"{type(e).__name__}: {e}"
        out["profile"] = {k: v for k, v in ctx_profile.items() if not k.startswith("_")}
        out["note"] = ("PyJHora longevity classification supplied as calculation data only. "
                       "Traditional systems differ (Pindayus, Nisargika, Ashtakavarga-Ayu, "
                       "Jaimini corrections are not computed here); never present as a "
                       "lifespan or death-timing prediction.")
        return out


def bhava_chalit_chart(birth: dict, profile: dict):
    """Bhava-chalit (bhava-madhya) chart: 12 bhava spans with begin/madhya/end
    longitudes and the planets falling in each bhava (PyJHora
    charts._bhaava_madhya_new). Houses are numbered from the Lagna."""
    with COMPUTE_LOCK:
        ctx_profile = setup_profile(profile)
        _dob, _tob, place, jd_local, _jd_utc, _tz = _birth_context(birth)
        from jhora.horoscope.chart import charts

        def _point(lon):
            lon = float(lon) % 360
            sc = S.SIGN_CODES[int(lon // 30) % 12]
            return {"sign": sc, "sign_degree": round(lon % 30, 6),
                    "longitude_deg": round(lon, 6)}

        houses = []
        for i, row in enumerate(charts._bhaava_madhya_new(jd_local, place)):
            _br, (bs, bm, be), pls = row[0], row[1], row[2]
            planets = []
            for tok in pls:
                if tok == "L":
                    planets.append("Ascendant")
                elif str(tok).isdigit() and int(tok) < 9:
                    planets.append(PLANETS[int(tok)])
                else:
                    planets.append(str(tok))
            houses.append({"house": i + 1, "begin": _point(bs), "madhya": _point(bm),
                           "end": _point(be), "planets": planets})
        return {"houses": houses,
                "profile": {k: v for k, v in ctx_profile.items() if not k.startswith("_")},
                "note": "Bhava-madhya spans from PyJHora; planet tokens mapped to names, 'L' = Ascendant."}


def eclipses_in_year(year: int, lat: float, lon: float, tz_hours: float,
                     place_name: str = "Custom"):
    """All solar and lunar eclipses whose maximum falls in the given year,
    found by iterating next_eclipse() from 1 January."""
    found = []
    for kind in ("solar", "lunar"):
        at = datetime(int(year), 1, 1)
        for _ in range(10):
            res = next_eclipse(kind, at.strftime("%d/%m/%Y"), at.strftime("%H:%M"),
                               lat, lon, tz_hours, place_name)
            if not res.get("found"):
                break
            stamp = res.get("maximum_local") or res.get("start_local")
            end_stamp = res.get("end_local") or stamp
            try:
                stamp_dt = datetime.fromisoformat(str(stamp)[:19])
                end_dt = datetime.fromisoformat(str(end_stamp)[:19])
            except Exception:
                break
            if stamp_dt.year == int(year):
                found.append(res)
            nxt = end_dt + timedelta(days=1)
            if nxt.year > int(year):
                break
            at = nxt
    found.sort(key=lambda r: r.get("maximum_local") or r.get("start_local") or "")
    return {"year": int(year), "count": len(found), "eclipses": found}


def compatibility(boy_nak: int, boy_pada: int, girl_nak: int, girl_pada: int, method: str = "North"):
    with COMPUTE_LOCK:
        from jhora.horoscope.match import compatibility as compat_mod

        obj = compat_mod.Ashtakoota(int(boy_nak), int(boy_pada), int(girl_nak), int(girl_pada), method=method)
        if str(method).lower().startswith("south"):
            names = ["varna", "vashya", "gana", "tara", "yoni", "graha_maitri", "bhakoot", "nadi"]
            methods = ["varna_porutham", "vasiya_porutham_south", "gana_porutham_south", "dina_porutham_south",
                       "yoni_porutham_south", "raasi_adhipathi_porutham_south", "raasi_porutham_south", "naadi_porutham"]
            poruthams = {}
            for nm, mn in zip(names, methods):
                fn = getattr(obj, mn, None)
                poruthams[nm] = {"matched": bool(fn())} if fn else {"matched": None}
            flags = {}
            for nm, mn in [("mahendra", "mahendra_porutham_south"), ("vedha", "vedha_porutham_south"),
                           ("rajju", "rajju_porutham_south"), ("sthree_dheerga", "sthree_dheerga_porutham_south")]:
                fn = getattr(obj, mn, None)
                flags[nm] = bool(fn()) if fn else None
            return {"method": "South", "poruthams": poruthams, "flags": flags,
                    "matched_count": sum(1 for v in poruthams.values() if v.get("matched"))}
        scores = obj.compatibility_score()
        keys = ["varna", "vashya", "gana", "tara", "yoni", "graha_maitri", "bhakoot", "nadi"]
        maxs = [1, 2, 6, 3, 4, 5, 7, 8]
        kootas = {k: {"score": float(scores[i]), "max": float(maxs[i])} for i, k in enumerate(keys)}
        return {"method": "North", "kootas": kootas, "total_score": float(scores[8]),
                "max_score": 36.0, "flags": {"mahendra": bool(scores[9]), "vedha": bool(scores[10]),
                                             "rajju": bool(scores[11]), "sthree_dheerga": bool(scores[12])}}


def _north_choghadiya(jd, place):
    """North Indian Choghadiya: daytime (sunrise->sunset) and nighttime
    (sunset->next sunrise) each divided into 8 segments cycling
    Amrit-Kaal-Shubh-Rog-Char-Udveg-Labh, with weekday start tables.
    Caller must hold COMPUTE_LOCK (setup_profile already applied)."""
    seq = ["Amrit", "Kaal", "Shubh", "Rog", "Char", "Udveg", "Labh"]
    day_start = {0: 4, 1: 0, 2: 1, 3: 2, 4: 3, 5: 4, 6: 5}    # Sun..Sat
    night_start = {0: 0, 1: 1, 2: 2, 3: 3, 4: 4, 5: 5, 6: 6}  # Sun..Sat

    def _fmt(jd_val):
        _y, _m, _d, fh = utils.jd_to_gregorian(jd_val)
        return utils.to_dms(fh)

    def _windows(t0, t1, start_idx):
        step = (t1 - t0) / 8
        wins = [{"name": seq[(start_idx + i) % 7], "start": _fmt(t0 + i * step),
                 "end": _fmt(t0 + (i + 1) * step)} for i in range(8)]
        return wins, step

    srise = drik.sunrise(jd, place)
    sset = drik.sunset(jd, place)
    vaara = int(drik.vaara(jd, place))
    day, day_step = _windows(srise[2], sset[2], day_start[vaara])
    nsrise = drik.sunrise(jd + 1, place)
    night, night_step = _windows(sset[2], nsrise[2], night_start[vaara])
    current = None
    if srise[2] <= jd < sset[2]:
        idx = min(7, int((jd - srise[2]) / day_step)) if day_step > 0 else 0
        current = {"period": "day", **day[idx]}
    elif jd >= sset[2]:
        idx = min(7, int((jd - sset[2]) / night_step)) if night_step > 0 else 0
        current = {"period": "night", **night[idx]}
    else:  # before today's sunrise: previous night's segment
        pset = drik.sunset(jd - 1, place)
        p_step = (srise[2] - pset[2]) / 8
        idx = min(7, int((jd - pset[2]) / p_step)) if p_step > 0 else 7
        p_vaara = int(drik.vaara(jd - 1, place))
        current = {"period": "night",
                   "name": seq[(night_start[p_vaara] + idx) % 7]}
    return {"convention": "North Indian Choghadiya (8 segments per day/night; Amrit-Kaal-Shubh-Rog-Char-Udveg-Labh cycle)",
            "day": day, "night": night, "current": current}


def panchanga_at(date_str: str, time_str: str, lat: float, lon: float, tz_hours: float, place_name: str = "Custom"):
    with COMPUTE_LOCK:
        setup_profile({"ayanamsa": "Lahiri", "node_type": "Mean"})
        dd, mm, yyyy = [int(x) for x in date_str.split("/")]
        hh, mi = [int(x) for x in time_str.split(":")][:2]
        place = drik.Place(place_name, float(lat), float(lon), float(tz_hours))
        jd = utils.julian_day_number(drik.Date(yyyy, mm, dd), (hh, mi, 0))
        out: dict = {}
        try:
            sr = drik.sunrise(jd, place)
            out["sunrise"] = sr[1] if isinstance(sr, (list, tuple)) and len(sr) > 1 else str(sr)
        except Exception as e:
            out["sunrise_error"] = f"{type(e).__name__}: {e}"
        try:
            ss = drik.sunset(jd, place)
            out["sunset"] = ss[1] if isinstance(ss, (list, tuple)) and len(ss) > 1 else str(ss)
        except Exception as e:
            out["sunset_error"] = f"{type(e).__name__}: {e}"
        try:
            t = drik.tithi(jd, place)
            idx = int(t[0])
            paksha = "Shukla" if idx <= 15 else "Krishna"
            out["tithi"] = {"index": idx, "paksha": paksha,
                            "name": TITHI_NAMES[(idx - 1) % 15]}
        except Exception as e:
            out["tithi_error"] = f"{type(e).__name__}: {e}"
        try:
            n = drik.nakshatra(jd, place)
            out["nakshatra"] = {"index": int(n[0]), "name": S.NAKSHATRAS[(int(n[0]) - 1) % 27],
                                "pada": int(n[1]) if len(n) > 1 else None}
        except Exception as e:
            out["nakshatra_error"] = f"{type(e).__name__}: {e}"
        try:
            y = drik.yogam(jd, place)
            y_idx = int(y[0])  # PyJHora yoga indices are 1-based (16 = Siddhi)
            out["yoga"] = {"index": y_idx,
                           "name": YOGA_NAMES[y_idx - 1] if 1 <= y_idx <= 27 else None}
        except Exception as e:
            out["yoga_error"] = f"{type(e).__name__}: {e}"
        try:
            k = drik.karana(jd, place)
            out["karana_raw"] = list(k) if isinstance(k, (list, tuple)) else k
        except Exception as e:
            out["karana_error"] = f"{type(e).__name__}: {e}"
        try:
            out["abhijit_muhurta"] = list(drik.abhijit_muhurta(jd, place))
        except Exception as e:
            out["abhijit_error"] = f"{type(e).__name__}: {e}"
        import datetime as _dt

        out["vara"] = _dt.date(yyyy, mm, dd).strftime("%A")
        out["date"] = date_str
        out["time"] = time_str
        # Extended panchanga limbs (engine values, best-effort per limb)
        try:
            mr = drik.moonrise(jd, place)
            out["moonrise"] = mr[1] if isinstance(mr, (list, tuple)) and len(mr) > 1 else str(mr)
        except Exception as e:
            out["moonrise_error"] = f"{type(e).__name__}: {e}"
        try:
            ms = drik.moonset(jd, place)
            out["moonset"] = ms[1] if isinstance(ms, (list, tuple)) and len(ms) > 1 else str(ms)
        except Exception as e:
            out["moonset_error"] = f"{type(e).__name__}: {e}"
        try:
            lm = drik.lunar_month(jd, place)
            out["lunar_month"] = {"index": int(lm[0]), "adhika_maasa": bool(lm[1]) if len(lm) > 1 else None,
                                 "nija_maasa": bool(lm[2]) if len(lm) > 2 else None}
        except Exception as e:
            out["lunar_month_error"] = f"{type(e).__name__}: {e}"
        try:
            out["samvatsara"] = str(drik.samvatsara(jd, place))
        except Exception as e:
            out["samvatsara_error"] = f"{type(e).__name__}: {e}"
        try:
            out["kaala_windows"] = {
                "rahu_kaalam": list(drik.raahu_kaalam(jd, place)),
                "yamagandam": list(drik.yamaganda_kaalam(jd, place)),
                "gulikai": list(drik.gulikai_kaalam(jd, place)),
            }
        except Exception as e:
            out["kaala_windows_error"] = f"{type(e).__name__}: {e}"
        try:
            out["durmuhurtam"] = list(drik.durmuhurtam(jd, place))
        except Exception as e:
            out["durmuhurtam_error"] = f"{type(e).__name__}: {e}"
        try:
            def _hora_name(idx):
                try:
                    ii = int(idx)
                    return PLANETS[ii] if 0 <= ii < 9 else str(idx)
                except Exception:
                    return str(idx)
            out["shubha_hora"] = [
                {"planet": _hora_name(w[0]) if len(w) > 0 else None,
                 "start": w[1] if len(w) > 1 else None,
                 "end": w[2] if len(w) > 2 else None}
                for w in drik.shubha_hora(jd, place)]
        except Exception as e:
            out["shubha_hora_error"] = f"{type(e).__name__}: {e}"
        try:  # Gauri Choghadiya (engine tables, South Indian variant)
            _types = {}
            for _entry in getattr(const, "gauri_choghadiya_types", []):
                _i, _rest = str(_entry).split(":", 1)
                _types[int(_i)] = {
                    "name": _rest.split("(")[0].strip(),
                    "quality": _rest[_rest.find("("):].strip("()") if "(" in _rest else "",
                }

            def _conv(e):
                return {"type_index": int(e[0]), **_types.get(int(e[0]), {}),
                        "start": e[1], "end": e[2]}

            _gc = drik.gauri_choghadiya(jd, place)
            out["gauri_choghadiya"] = {
                "convention": "Gauri Choghadiya (engine gauri tables)",
                "day": [_conv(e) for e in _gc[:8]],
                "night": [_conv(e) for e in _gc[8:16]],
            }
        except Exception as e:
            out["gauri_choghadiya_error"] = f"{type(e).__name__}: {e}"
        try:  # North Indian Choghadiya (wrapper implementation, labeled convention)
            out["choghadiya"] = _north_choghadiya(jd, place)
        except Exception as e:
            out["choghadiya_error"] = f"{type(e).__name__}: {e}"
        return out


def muhurta_at(date_str: str, time_str: str, lat: float, lon: float, tz_hours: float,
               place_name: str = "Custom", task: str | None = None):
    result = panchanga_at(date_str, time_str, lat, lon, tz_hours, place_name)
    try:
        with COMPUTE_LOCK:
            setup_profile({"ayanamsa": "Lahiri", "node_type": "Mean"})
            dd, mm, yyyy = [int(x) for x in date_str.split("/")]
            hh, mi = [int(x) for x in time_str.split(":")][:2]
            place = drik.Place(place_name, float(lat), float(lon), float(tz_hours))
            jd = utils.julian_day_number(drik.Date(yyyy, mm, dd), (hh, mi, 0))
            try:
                result["amrit_kaalam"] = [list(x) for x in drik.amrit_kaalam(jd, place)]
            except Exception as e:
                result["amrit_kaalam_error"] = f"{type(e).__name__}: {e}"
    except Exception as e:
        result["muhurta_error"] = f"{type(e).__name__}: {e}"
    if task:
        result["task"] = task
    result["note"] = ("Windows are engine panchanga values for the supplied moment/place. "
                      "Election (finding a future muhurta) must come from the caller's panchanga engine; "
                      "regional conventions vary - label the convention used.")
    return result


def _json_safe(obj):
    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(x) for x in obj]
    if isinstance(obj, (str, int, float, bool)) or obj is None:
        return obj
    return str(obj)


def _house_list_strings(positions):
    per_sign: list[list[str]] = [[] for _ in range(12)]
    for entry in positions:
        if entry[0] == "L":
            per_sign[int(entry[1][0])].append("L")
        else:
            per_sign[int(entry[1][0])].append(str(int(entry[0])))
    return ["".join(sorted(toks, key=lambda x: (x == "L", x))) if toks else "" for toks in per_sign]


def strength_block(birth: dict, profile: dict):
    with COMPUTE_LOCK:
        setup_profile(profile)
        dob, tob, place, jd_local, jd_utc, tz = _birth_context(birth)
        from jhora.horoscope.chart import charts, strength

        out: dict = {}
        try:
            rows = strength.shad_bala(jd_local, place)
            labels = ["sthana_bala", "kaala_bala", "dig_bala", "cheshta_bala",
                      "naisargika_bala", "drik_bala", "total_shashtiamsa", "total_rupas", "strength_ratio_raw"]
            planets7 = PLANETS[:7]
            out["shadbala"] = {
                planet: {labels[r]: round(float(rows[r][c]), 4) for r in range(min(len(labels), len(rows)))}
                for c, planet in enumerate(planets7)
            }
        except Exception as e:
            out["shadbala_error"] = f"{type(e).__name__}: {e}"
        try:
            bb = strength.bhava_bala(jd_local, place)
            mat = [list(map(float, row)) for row in bb]
            # Engine returns 3 rows x 12 houses; transpose to per-house triples.
            if len(mat) == 3 and len(mat[0]) == 12:
                out["bhava_bala"] = [
                    {"house": h + 1, "total_shashtiamsa": round(mat[0][h], 4),
                     "rupas": round(mat[1][h], 4), "ratio_raw": round(mat[2][h], 4)}
                    for h in range(12)
                ]
            else:
                out["bhava_bala_raw"] = mat
        except Exception as e:
            out["bhava_bala_error"] = f"{type(e).__name__}: {e}"
        for fname, key, names_attr in [
            ("vimsopaka_shadvarga_of_planets", "vimshopaka_shadvarga", "SHADVARGAMSA_NAMES"),
            ("vimsopaka_sapthavarga_of_planets", "vimshopaka_saptavarga", "SAPTAVARGAMSA_NAMES"),
            ("vimsopaka_dhasavarga_of_planets", "vimshopaka_dasavarga", "DHASAVARGAMSA_NAMES"),
        ]:
            fn = getattr(charts, fname, None)
            if fn is None:
                continue
            try:
                raw = fn(jd_local, place)
                amsa_names = getattr(utils, names_attr, [])
                block = {}
                for idx, vals in dict(raw).items():
                    planet = PLANETS[int(idx)] if str(idx).isdigit() and int(idx) < 9 else str(idx)
                    amsa_idx = int(vals[0]) if vals else 0
                    block[planet] = {
                        "amsa_name": amsa_names[amsa_idx] if 0 <= amsa_idx < len(amsa_names) else str(amsa_idx),
                        "group": vals[1] if len(vals) > 1 else None,
                        "score": round(float(vals[2]), 4) if len(vals) > 2 else None,
                    }
                out[key] = block
            except Exception as e:
                out[f"{key}_error"] = f"{type(e).__name__}: {e}"
        # Additional engine balas not in the Shadbala six (best-effort per item)
        def _planet_values(raw):
            return {PLANETS[int(k)]: round(float(v), 4)
                    for k, v in dict(raw).items()
                    if str(k).isdigit() and int(k) < 9 and isinstance(v, (int, float))}

        for _nm, _fn in [
            ("panchavargeeya_bala", lambda: strength.pancha_vargeeya_bala(jd_local, place)),
            ("dwadasavargeeya_bala", lambda: strength.dwadhasa_vargeeya_bala(jd_local, place)),
            ("harsha_bala", lambda: strength.harsha_bala(dob, tob, place)),
        ]:
            try:
                out[_nm] = _planet_values(_fn())
            except Exception as e:
                out[f"{_nm}_error"] = f"{type(e).__name__}: {e}"
        try:
            bd = strength.bhava_drishti_bala(jd_local, place)
            out["bhava_drishti_bala"] = [{"house": i + 1, "value": round(float(v), 4)}
                                        for i, v in enumerate(bd)]
        except Exception as e:
            out["bhava_drishti_bala_error"] = f"{type(e).__name__}: {e}"
        try:
            positions = charts.rasi_chart(jd_local, place)
            mat = strength.planet_aspect_relationship_table(positions)
            out["aspect_relationship"] = {
                PLANETS[i]: {PLANETS[j]: round(float(mat[i][j]), 4)
                             for j in range(min(9, len(mat[i])))}
                for i in range(min(9, len(mat)))}
        except Exception as e:
            out["aspect_relationship_error"] = f"{type(e).__name__}: {e}"
        return out


def sphutas_block(birth: dict, profile: dict):
    with COMPUTE_LOCK:
        setup_profile(profile)
        dob, tob, place, jd_local, jd_utc, tz = _birth_context(birth)
        from jhora.horoscope.chart import sphuta

        out = {}
        for name in getattr(const, "sphuta_list", []) or []:
            fn = getattr(sphuta, f"{name}_sphuta", None)
            if fn is None:
                continue
            try:
                v = fn(dob, tob, place)
                if isinstance(v, (list, tuple)) and len(v) >= 2:
                    sc = S.SIGN_CODES[int(v[0]) % 12]
                    out[name] = {"sign": sc, "sign_degree": round(float(v[1]) % 30, 6),
                                 "longitude_deg": round(S.longitude_of(sc, float(v[1]) % 30), 6)}
                else:
                    out[name] = {"raw": _json_safe(v)}
            except Exception as e:
                out[name] = {"error": f"{type(e).__name__}: {e}"}
        return {"sphutas": out, "note": "Supplied-value sphutas from PyJHora sphuta module; recomputed per request by the engine."}


def doshas_block(birth: dict, profile: dict):
    with COMPUTE_LOCK:
        setup_profile(profile)
        dob, tob, place, jd_local, jd_utc, tz = _birth_context(birth)
        from jhora.horoscope.chart import charts, dosha

        positions = charts.rasi_chart(jd_local, place)
        house_list = _house_list_strings(positions)
        moon_long = float(drik.sidereal_longitude(jd_utc, const._MOON)) % 360
        moon_nak_name, moon_pada = S.nakshatra_pada(moon_long)
        moon_nak_idx = S.NAKSHATRAS.index(moon_nak_name) + 1
        calls = [
            ("kala_sarpa", lambda: dosha.kala_sarpa(house_list)),
            ("manglik", lambda: dosha.manglik(positions)),
            ("pitru_dosha", lambda: dosha.pitru_dosha(positions)),
            ("guru_chandala", lambda: dosha.guru_chandala_dosha(positions)),
            ("kalathra", lambda: dosha.kalathra(positions)),
            ("ghata", lambda: dosha.ghata(positions)),
            ("shrapit", lambda: dosha.shrapit(positions)),
            ("ganda_moola", lambda: dosha.ganda_moola(moon_nak_idx)),
        ]
        out = {}
        for name, call in calls:
            try:
                out[name] = _json_safe(call())
            except Exception as e:
                out[name] = {"error": f"{type(e).__name__}: {e}"}
        return {"doshas": out, "moon_nakshatra": moon_nak_name, "moon_pada": moon_pada,
                "note": "Engine dosha flags only; regional conventions vary. Do not present as verdicts."}


def argala_block(birth: dict, profile: dict):
    with COMPUTE_LOCK:
        setup_profile(profile)
        dob, tob, place, jd_local, jd_utc, tz = _birth_context(birth)
        from jhora.horoscope.chart import charts, house

        positions = charts.rasi_chart(jd_local, place)
        house_list = _house_list_strings(positions)
        argala, virodha = house.get_argala(house_list)
        # Engine returns per-house slot tokens: argala slots are houses
        # [2,4,5,11] from the reference house; virodha slots [12,10,9,3].
        # Tokens are PyJHora planet indices joined by '/'; '' means empty.
        lagna_idx = int(next(e[1][0] for e in positions if e[0] == "L"))
        argala_labels = ["2nd", "4th", "5th", "11th"]
        virodha_labels = ["12th", "10th", "9th", "3rd"]

        def tok_names(tok):
            out = []
            for part in str(tok).split("/"):
                part = part.strip()
                if part.isdigit() and int(part) < 9:
                    out.append(PLANETS[int(part)])
            return out

        houses = []
        for h in range(12):
            sign = S.SIGN_CODES[(lagna_idx + h) % 12]
            houses.append({
                "house": h + 1, "sign": sign,
                "argala": {argala_labels[s]: tok_names(argala[h][s]) for s in range(min(4, len(argala[h])))},
                "virodhargala": {virodha_labels[s]: tok_names(virodha[h][s]) for s in range(min(4, len(virodha[h])))},
            })
        return {"houses": houses,
                "note": "Engine argala/virodhargala per house (slots: argala 2/4/5/11, virodha 12/10/9/3 from the reference house)."}


def _horoscope_instance(birth: dict, years_completed: int = 1):
    dob, tob, place, jd_local, jd_utc, tz = _birth_context(birth)
    from jhora.horoscope.main import Horoscope

    tob_str = f"{tob[0]:02d}:{tob[1]:02d}:{tob[2]:02d}"
    city = birth.get("city") or "Custom"
    return Horoscope(city, float(birth["lat"]), float(birth["lon"]), tz, dob, tob_str, years=years_completed), dob, tob, place


def yogas_block(birth: dict, profile: dict):
    with COMPUTE_LOCK:
        setup_profile(profile)
        h, dob, tob, place = _horoscope_instance(birth)
        with contextlib.redirect_stdout(io.StringIO()):
            info = h.get_ava_saha_yoga_info_for_chart(h.julian_day, place)
        return {"yogas_engine_raw": _json_safe(info),
                "note": "Engine yoga identifications (PyJHora). Verify against placements before interpreting; engine descriptions are not used as evidence by the skill."}


def _flat_periods(items):
    periods = []
    parsed = []
    for it in items or []:
        if isinstance(it, (list, tuple)) and len(it) >= 2:
            name, start = str(it[0]), it[1]
        else:
            continue
        if isinstance(start, (list, tuple)) and len(start) >= 3:
            parsed.append((name, start))
    for i, (name, start) in enumerate(parsed):
        rec = {"name": name, "lords": name.split("-"), "start": S.tuple_to_iso_date(start)}
        if i + 1 < len(parsed):
            rec["end"] = S.tuple_to_iso_date(parsed[i + 1][1])
        periods.append(rec)
    return periods


def annual_dasha(birth: dict, profile: dict, system: str, years_completed: int = 1):
    """Annual dashas via direct PyJHora module calls.

    Year-counting conventions differ per module (verified locally):
    - Mudda: years = completed years (37 -> starts Jan of birth_year+37)
    - Varsha Narayana: years is inclusive (37 -> pravesh in birth_year+36)
    - Patyayini: computed at jd_years (next_solar_date for completed years)
    - Varsha Vimsottari: years = completed years from birth jd
    """
    key = _norm_system(system)
    if key not in ("mudda", "patyayini", "varshanarayana", "varshavimsottari"):
        raise ValueError(f"Unsupported annual dasha system: {system}. Supported: {sorted(ANNUAL_DASHAS)}")
    with COMPUTE_LOCK:
        setup_profile(profile)
        dob, tob, place, jd_local, jd_utc, tz = _birth_context(birth)
        yc = int(years_completed)
        if key == "mudda":
            from jhora.horoscope.dhasa.annual.mudda import mudda_dhasa_bhukthi

            rows = mudda_dhasa_bhukthi(jd_local, place, yc, dhasa_level_index=2)
            norm = _normalize_rows(rows, "planet", place)
            return {"system": "Mudda", "years_completed": yc, "depth": 2,
                    "periods": _pivot_periods(norm, 2),
                    "note": "Mudda dasha (annual Vimshottari compression) via PyJHora annual.mudda module."}
        if key == "patyayini":
            from jhora.horoscope.dhasa.annual.patyayini import get_dhasa_bhukthi

            jd_years = drik.next_solar_date(jd_local, place, yc, 1, 1)
            res = get_dhasa_bhukthi(jd_years, place)
            rows = res[2] if isinstance(res, (list, tuple)) and len(res) >= 3 and isinstance(res[2], list) else res
            norm = _normalize_rows(rows, "planet", place)
            return {"system": "Patyayini", "years_completed": yc, "depth": 2,
                    "periods": _pivot_periods(norm, 2),
                    "note": "Patyayini dasha via PyJHora annual.patyayini module at the solar-return jd for the requested year."}
        if key == "varshanarayana":
            from jhora.horoscope.dhasa.raasi.narayana import varsha_narayana_dhasa_bhukthi

            rows = varsha_narayana_dhasa_bhukthi(dob, tob, place, years=yc + 1)
            norm = _normalize_rows(rows, "sign", place)
            return {"system": "VarshaNarayana", "years_completed": yc, "depth": 2,
                    "periods": _pivot_periods(norm, 2),
                    "note": "Varsha Narayana via PyJHora narayana module (inclusive year count: years_completed+1 passed to engine)."}
        # varshavimsottari
        from jhora.horoscope.dhasa.annual.mudda import varsha_vimsottari_dhasa_bhukthi

        rows = varsha_vimsottari_dhasa_bhukthi(jd_local, place, years=yc)
        norm = _normalize_rows(rows, "planet", place)
        return {"system": "VarshaVimsottari", "years_completed": yc, "depth": 2,
                "periods": _pivot_periods(norm, 2),
                "note": "Varsha Vimsottari via PyJHora annual.mudda module (completed-years count)."}


def sudarsana_dasha(birth: dict, profile: dict):
    with COMPUTE_LOCK:
        setup_profile(profile)
        dob, tob, place, jd_local, jd_utc, tz = _birth_context(birth)
        from jhora.horoscope.dhasa import sudharsana_chakra

        res = sudharsana_chakra.get_dhasa_bhukthi(jd_local, place)

        def conv(obj):
            if isinstance(obj, dict):
                return {str(k): conv(v) for k, v in obj.items()}
            if isinstance(obj, (list, tuple)):
                return [conv(x) for x in obj]
            if isinstance(obj, float) and obj > 2400000:
                y, m, d, fh = utils.jd_to_local(obj, place)
                return S.tuple_to_iso_date((y, m, d, fh))
            return obj

        return {"system": "Sudarsana", "engine_raw": conv(res),
                "note": "PyJHora Sudarsana Chakra dasha engine structure returned as-is (three-chart dasha). Depth/format per engine."}
