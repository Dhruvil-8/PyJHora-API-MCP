"""Pure representation helpers: PyJHora internal values -> API JSON contract.

No ephemeris arithmetic here beyond lossless representation conversion of
engine-supplied values (sign<->index, degree-in-sign<->longitude, grid
indexing of a supplied longitude into nakshatra/pada, date formatting).
"""
from __future__ import annotations

SIGN_CODES = ["Ar", "Ta", "Ge", "Cn", "Le", "Vi", "Li", "Sc", "Sg", "Cp", "Aq", "Pi"]
SIGN_FULL = {
    "Aries": "Ar", "Taurus": "Ta", "Gemini": "Ge", "Cancer": "Cn", "Leo": "Le",
    "Virgo": "Vi", "Libra": "Li", "Scorpio": "Sc", "Sagittarius": "Sg",
    "Capricorn": "Cp", "Aquarius": "Aq", "Pisces": "Pi",
}
SIGN_LORD = {
    "Ar": "Mars", "Ta": "Venus", "Ge": "Mercury", "Cn": "Moon", "Le": "Sun",
    "Vi": "Mercury", "Li": "Venus", "Sc": "Mars", "Sg": "Jupiter",
    "Cp": "Saturn", "Aq": "Saturn", "Pi": "Jupiter",
}
NAKSHATRAS = [
    "Ashwini", "Bharani", "Krittika", "Rohini", "Mrigashira", "Ardra", "Punarvasu",
    "Pushya", "Ashlesha", "Magha", "Purva Phalguni", "Uttara Phalguni", "Hasta",
    "Chitra", "Swati", "Vishakha", "Anuradha", "Jyeshtha", "Mula", "Purva Ashadha",
    "Uttara Ashadha", "Shravana", "Dhanishta", "Shatabhisha", "Purva Bhadrapada",
    "Uttara Bhadrapada", "Revati",
]
# Classical dignity tables (sign-level), aligned with BPHS/PVR textbook ch.3.
EXALTATION_SIGN = {"Sun": "Ar", "Moon": "Ta", "Mars": "Cp", "Mercury": "Vi",
                   "Jupiter": "Cn", "Venus": "Pi", "Saturn": "Li"}
DEBILITATION_SIGN = {p: {"Ar": "Li", "Ta": "Sc", "Cp": "Cn", "Vi": "Pi",
                         "Cn": "Cp", "Pi": "Vi", "Li": "Ar"}[s] for p, s in EXALTATION_SIGN.items()}
MOOLATRIKONA = {  # planet -> (sign, min_deg_in_sign, max_deg_in_sign)
    "Sun": ("Le", 0.0, 20.0), "Moon": ("Ta", 3.0, 30.0), "Mars": ("Ar", 0.0, 12.0),
    "Mercury": ("Vi", 15.0, 20.0), "Jupiter": ("Sg", 0.0, 10.0),
    "Venus": ("Li", 0.0, 15.0), "Saturn": ("Aq", 0.0, 20.0),
}
OWN_SIGNS = {"Sun": {"Le"}, "Moon": {"Cn"}, "Mars": {"Ar", "Sc"}, "Mercury": {"Ge", "Vi"},
             "Jupiter": {"Sg", "Pi"}, "Venus": {"Ta", "Li"}, "Saturn": {"Cp", "Aq"}}
NATURAL_FRIENDS = {
    "Sun": {"Moon", "Mars", "Jupiter"}, "Moon": {"Sun", "Mercury"},
    "Mars": {"Sun", "Moon", "Jupiter"}, "Mercury": {"Sun", "Venus"},
    "Jupiter": {"Sun", "Moon", "Mars"}, "Venus": {"Mercury", "Saturn"},
    "Saturn": {"Mercury", "Venus"},
}
NATURAL_ENEMIES = {
    "Sun": {"Venus", "Saturn"}, "Moon": set(), "Mars": {"Mercury"},
    "Mercury": {"Moon"}, "Jupiter": {"Venus", "Mercury"},
    "Venus": {"Sun", "Moon"}, "Saturn": {"Sun", "Moon", "Mars"},
}
# Deeptamsa (combustion orb, degrees) - classical orbs used by Tajaka tradition.
DEEPTAMSA = {"Sun": 15.0, "Moon": 12.0, "Mars": 8.0, "Mercury": 7.0,
             "Jupiter": 9.0, "Venus": 7.0, "Saturn": 9.0}


def sign_code(sign) -> str:
    if isinstance(sign, int):
        return SIGN_CODES[sign % 12]
    return SIGN_FULL.get(sign, sign)


def longitude_of(sign_code_str: str, deg_in_sign: float) -> float:
    return (SIGN_CODES.index(sign_code_str) * 30 + deg_in_sign) % 360


def nakshatra_pada(longitude: float):
    lon = longitude % 360
    idx = int(lon / (40 / 3)) % 27
    pada = int((lon - idx * (40 / 3)) / (10 / 3)) + 1
    return NAKSHATRAS[idx], pada


def dignity(planet: str, sign: str, deg_in_sign: float):
    """Sign-level dignity in the skill contract's vocabulary (or None for nodes)."""
    if planet not in EXALTATION_SIGN:
        return None  # Rahu/Ketu dignity conventions vary by school; omit.
    if sign == DEBILITATION_SIGN[planet]:
        return "debilitated"
    # Moolatrikona ranges partition the exaltation sign from its deep degree
    # (e.g. Moon Taurus 3-30 = moolatrikona), so check moolatrikona first.
    mt_sign, lo, hi = MOOLATRIKONA[planet]
    if sign == mt_sign and lo <= deg_in_sign < hi:
        return "moolatrikona"
    if sign == EXALTATION_SIGN[planet]:
        return "exalted"
    if sign in OWN_SIGNS[planet]:
        return "own"
    lord = SIGN_LORD[sign]
    if lord in NATURAL_FRIENDS.get(planet, set()):
        return "friend"
    if lord in NATURAL_ENEMIES.get(planet, set()):
        return "enemy"
    return "neutral"


def is_combust(planet: str, longitude: float, sun_longitude: float) -> bool:
    orb = DEEPTAMSA.get(planet)
    if orb is None:
        return False
    diff = abs((longitude - sun_longitude + 180) % 360 - 180)
    return diff < orb


def house_from(sign_code_str: str, lagna_sign: str) -> int:
    return (SIGN_CODES.index(sign_code_str) - SIGN_CODES.index(lagna_sign)) % 12 + 1


# --- Divisional (varga) sign computation following PVR Narasimha Rao,
#     Vedic Astrology Ch.6 (the skill's primary textbook), including the
#     special starting-sign rules for D2/D3/D4/D5/D7/D8/D10/D11/D16/D20/
#     D24/D27/D30/D40/D45. Returns (sign_code, degree_within_part_scaled)
#     where the degree is the position inside the divisional part scaled
#     to 0-30 (the convention used by the Rust engine's divisional output).
def varga_sign(longitude: float, factor: int):
    lon = longitude % 360
    sign_idx = int(lon // 30) % 12
    deg = lon % 30
    width = 30.0 / factor
    seg = min(int(deg // width), factor - 1)
    deg_in_part = (deg - seg * width) * factor
    odd = sign_idx % 2 == 0  # Aries = odd sign (index 0)
    movable = sign_idx % 3 == 0
    fixed = sign_idx % 3 == 1
    # dual = idx % 3 == 2
    element = sign_idx % 4  # 0 fire, 1 earth, 2 air, 3 water

    if factor == 2:  # Hora: Sun hora = Leo, Moon hora = Cancer (PVR 6.2.2)
        sun_hora = (odd and seg == 0) or (not odd and seg == 1)
        return ("Le" if sun_hora else "Cn"), deg_in_part
    if factor == 3:  # Drekkana: same, 5th, 9th
        start = sign_idx
    elif factor == 4:  # Chaturthamsa: 1st, 4th, 7th, 10th
        start = sign_idx
        return SIGN_CODES[(start + (0, 3, 6, 9)[seg]) % 12], deg_in_part
    elif factor == 5:  # Panchamsa odd: Ar,Aq,Sg,Ge,Li; even: Ta,Vi,Pi,Cp,Sc
        seq = [0, 10, 8, 2, 6] if odd else [1, 5, 11, 9, 7]
        return SIGN_CODES[seq[seg]], deg_in_part
    elif factor == 6:  # Shashthamsa: odd from Ar, even from Li
        start = 0 if odd else 6
    elif factor == 7:  # Saptamsa: odd from itself, even from 7th
        start = sign_idx if odd else (sign_idx + 6) % 12
    elif factor == 8:  # Ashtamsa: movable Ar, fixed Sg, dual Le
        start = 0 if movable else (8 if fixed else 4)
    elif factor == 9:  # Navamsa: fire Ar, earth Cp, air Li, water Cn
        start = {0: 0, 1: 9, 2: 6, 3: 3}[element]
    elif factor == 10:  # Dasamsa: odd from itself, even from 9th
        start = sign_idx if odd else (sign_idx + 8) % 12
    elif factor == 11:  # Rudramsa: anti-zodiacal start counted from Ar
        start = (-sign_idx) % 12
    elif factor == 12:  # Dwadasamsa: from itself
        start = sign_idx
    elif factor == 16:  # Shodasamsa: movable Ar, fixed Le, dual Sg
        start = 0 if movable else (4 if fixed else 8)
    elif factor == 20:  # Vimsamsa: movable Ar, fixed Sg, dual Le
        start = 0 if movable else (8 if fixed else 4)
    elif factor == 24:  # Siddhamsa: odd from Le, even from Cn
        start = 4 if odd else 3
    elif factor == 27:  # Nakshatramsa: fire Ar, earth Cn, air Li, water Cp
        start = {0: 0, 1: 3, 2: 6, 3: 9}[element]
    elif factor == 30:  # Trimsamsa: fixed part-sign tables (PVR 6.2.17)
        if odd:
            bounds = [(0, "Ar"), (5, "Aq"), (10, "Sg"), (18, "Ge"), (25, "Li")]
        else:
            bounds = [(0, "Ta"), (5, "Vi"), (12, "Pi"), (20, "Cp"), (25, "Sc")]
        chosen = bounds[0][1]
        for lo, sc in bounds:
            if deg >= lo:
                chosen = sc
        return chosen, deg_in_part
    elif factor == 40:  # Khavedamsa: odd from Ar, even from Li
        start = 0 if odd else 6
    elif factor == 45:  # Akshavedamsa: movable Ar, fixed Le, dual Sg
        start = 0 if movable else (4 if fixed else 8)
    elif factor == 60:  # Shashtyamsa: from itself
        start = sign_idx
    else:
        start = sign_idx
    if factor == 3:
        return SIGN_CODES[(start + (0, 4, 8)[seg]) % 12], deg_in_part
    return SIGN_CODES[(start + seg) % 12], deg_in_part


def tuple_to_iso_date(t) -> str:
    """PyJHora (Y, M, D[, fractional_hour]) -> ISO date or datetime-local string."""
    y, m, d = int(t[0]), int(t[1]), int(t[2])
    if len(t) > 3 and isinstance(t[3], (int, float)) and t[3]:
        total_minutes = int(round(float(t[3]) * 60))
        hh, rem = divmod(total_minutes, 60)
        mm = rem
        return f"{y:04d}-{m:02d}-{d:02d}T{hh:02d}:{mm:02d}:00"
    return f"{y:04d}-{m:02d}-{d:02d}"


def jd_to_iso(jd_local_tuple) -> str:
    return tuple_to_iso_date(jd_local_tuple)
