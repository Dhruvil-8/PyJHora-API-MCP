import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import serializers as S  # noqa: E402


def test_sign_and_longitude():
    assert S.sign_code("Cancer") == "Cn"
    assert S.sign_code(11) == "Pi"
    assert abs(S.longitude_of("Pi", 25.888558122248355) - 355.88855812224836) < 1e-9


def test_nakshatra_pada_grid():
    assert S.nakshatra_pada(100.123) == ("Pushya", 3)
    assert S.nakshatra_pada(305.42) == ("Dhanishta", 4)
    assert S.nakshatra_pada(320.1) == ("Purva Bhadrapada", 1)
    assert S.nakshatra_pada(170.0) == ("Hasta", 4)  # Hasta = 10-23°20' Virgo; pada 4 = 20-23°20'


def test_dignity_sign_level():
    assert S.dignity("Sun", "Ar", 5.0) == "exalted"
    assert S.dignity("Moon", "Ta", 10.0) == "moolatrikona"
    assert S.dignity("Mercury", "Vi", 10.0) == "exalted"  # exaltation sign (sign-level dignity)
    assert S.dignity("Mercury", "Vi", 17.0) == "moolatrikona"  # 15-20 degree moola range
    assert S.dignity("Mercury", "Pi", 10.0) == "debilitated"
    assert S.dignity("Saturn", "Li", 10.0) == "exalted"
    assert S.dignity("Rahu", "Cp", 10.0) is None  # nodes omitted by design


def test_house_counting_and_combustion():
    assert S.house_from("Sg", "Pi") == 10
    assert S.is_combust("Saturn", 261.91, 256.88) is True
    assert S.is_combust("Venus", 282.53, 256.88) is False


def test_pvr_varga_examples():
    """PVR Narasimha Rao, Vedic Astrology Ch.6 worked examples (sign outcomes)."""
    v = S.varga_sign
    assert v(63.0, 3)[0] == "Ge"    # Mercury Ge 3deg, D3 first drekkana
    assert v(77.0, 3)[0] == "Li"    # Jupiter Ge 19deg, D3 middle -> 5th
    assert v(81.0, 3)[0] == "Aq"    # Venus Ge 21deg, D3 last -> 9th
    assert v(33.0, 4)[0] == "Ta"    # Mercury Ta 3deg, D4 first
    assert v(44.0, 4)[0] == "Le"    # Jupiter Ta 14deg, D4 second -> 4th
    assert v(53.0, 4)[0] == "Aq"    # Venus Ta 23deg, D4 fourth -> 10th
    assert v(71.0, 9)[0] == "Cp"    # Mercury Ge 11deg D9 (airy start Li, 4th part)
    assert v(229.0, 9)[0] == "Sg"   # Jupiter Sc 19deg D9 (watery start Cn, 6th part)
    assert v(70.0, 10)[0] == "Vi"   # Mercury Ge 10deg D10 (odd start self, 4th)
    assert v(229.0, 10)[0] == "Cp"  # Jupiter Sc 19deg D10 (even start 9th=Cn, 7th part)
    assert v(71.0, 12)[0] == "Li"   # Mercury Ge 11deg D12
    assert v(229.0, 12)[0] == "Ge"  # Jupiter Sc 19deg D12
    assert v(71.0, 16)[0] == "Ta"   # Mercury Ge 11deg D16 (dual start Sg, 6th part)
    assert v(229.0, 16)[0] == "Ge"  # Jupiter Sc 19deg D16 (fixed start Le, 11th part)
    assert v(71.0, 20)[0] == "Pi"   # Mercury Ge 11deg D20 (dual start Le, 8th part)
    assert v(229.0, 20)[0] == "Sg"  # Jupiter Sc 19deg D20 (fixed start Sg, 13th=1st)
    assert v(71.0, 24)[0] == "Ar"   # Mercury Ge 11deg D24 (odd start Le, 9th part)
    assert v(229.0, 24)[0] == "Li"  # Jupiter Sc 19deg D24 (even start Cn, 16th=4th)
    # NOTE: PVR Example 23 states Mercury Ge 11deg -> Le in D27, but the book's own
    # stated start rule (airy from Li, seg 9) gives Cn; Rust/JHora gives Le for its
    # chart Mercury. Flagged convention discrepancy - implementation follows the
    # stated start rule (Li + seg), which matches Rust for Sun/Moon/Lagna here.
    assert v(71.0, 27)[0] == "Cn"
    assert v(229.0, 27)[0] == "Ge"  # Jupiter Sc 19deg D27 (watery start Cp, 18th=6th)
    assert v(71.0, 45)[0] == "Ar"   # Mercury Ge 11deg D45 (dual start Sg, 17th=5th)
    assert v(229.0, 45)[0] == "Sg"  # Jupiter Sc 19deg D45 (fixed start Le, 29th)
    assert v(222.967, 60)[0] == "Sg"  # Jupiter Sc 12deg58' D60 example 26
    assert v(256.89, 2)[0] == "Cn"  # Sun Sg 16.88deg D2 Moon hora
    assert v(355.888, 2)[0] == "Le"  # Lagna Pi 25.888deg D2 Sun hora (even second half)
    assert v(256.89, 30)[0] == "Sg"  # Sun Sg D30 odd part 10-18
    assert v(306.78, 30)[0] == "Aq"  # Moon Aq D30: Aq is an odd sign, part 5-10 -> Aq
