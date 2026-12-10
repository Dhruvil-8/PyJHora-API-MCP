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
