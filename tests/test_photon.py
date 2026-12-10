import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.photon import normalize_feature  # noqa: E402


def test_normalize_feature():
    feature = {
        "properties": {"name": "New Delhi", "state": "Delhi", "country": "India"},
        "geometry": {"coordinates": [77.209, 28.6139]},
    }
    out = normalize_feature(feature)
    assert out["latitude"] == 28.6139
    assert out["longitude"] == 77.209
    assert out["label"] == "New Delhi, Delhi, India"
    assert "timezone_offset_hours" in out  # float when timezonefinder present, else None


def test_normalize_missing_geometry():
    assert normalize_feature({"properties": {}, "geometry": {}}) is None
