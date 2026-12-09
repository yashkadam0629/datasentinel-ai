"""Time-based (same-weekday) detection and per-pipeline method toggles (Feature B)."""
from datetime import datetime, timedelta

from database.schemas import validate_thresholds
from services.anomaly_detection import Thresholds, detect_all, seasonal_baseline
import pytest


def _history(weeks=5, weekday=1000, sunday=500):
    """Mon-Sat ~1000 records, Sundays ~500 (a normal weekly pattern). Starts on a Monday."""
    start = datetime(2026, 1, 5)  # Monday
    out = []
    for d in range(weeks * 7):
        day = start + timedelta(days=d)
        n = sunday if day.weekday() == 6 else weekday
        out.append({"status": "success", "records_out": n, "duration_seconds": 10.0, "quality_score": 100.0,
                    "started_at": day.isoformat()})
    return out


SUNDAY = datetime(2026, 2, 15)  # a Sunday after the history


def test_rolling_baseline_raises_false_alarm_on_normal_sunday():
    ex = {"status": "success", "records_out": 500, "duration_seconds": 10.0, "started_at": SUNDAY.isoformat()}
    th = Thresholds(use_seasonal=False)
    found = detect_all(ex, _history(), th)
    assert any(d.anomaly_type == "record_count_drop" for d in found), "without weekday awareness a quiet Sunday looks like a drop"


def test_seasonal_baseline_suppresses_the_false_alarm():
    ex = {"status": "success", "records_out": 500, "duration_seconds": 10.0, "started_at": SUNDAY.isoformat()}
    assert detect_all(ex, _history(), Thresholds()) == []


def test_seasonal_still_catches_a_real_sunday_drop_and_labels_it():
    ex = {"status": "success", "records_out": 200, "duration_seconds": 10.0, "started_at": SUNDAY.isoformat()}
    found = detect_all(ex, _history(), Thresholds())
    d = next(x for x in found if x.anomaly_type == "record_count_drop")
    assert d.method == "seasonal_avg_threshold" and d.expected == pytest.approx(500) and "same-weekday" in d.detail


def test_falls_back_to_rolling_when_too_few_same_weekday_samples():
    hist = _history(weeks=2)  # only two Sundays < seasonal_min_samples (3)
    ex = {"status": "success", "records_out": 500, "duration_seconds": 10.0, "started_at": SUNDAY.isoformat()}
    assert seasonal_baseline(ex, hist, "records_out", Thresholds()) is None


def test_missing_or_bad_timestamp_falls_back_safely():
    ex = {"status": "success", "records_out": 100, "duration_seconds": 10.0, "started_at": "not-a-date"}
    found = detect_all(ex, _history(), Thresholds())
    assert found and found[0].method.startswith("rolling")


def test_method_toggles_are_respected():
    ex = {"status": "success", "records_out": 700, "duration_seconds": 10.0, "started_at": datetime(2026, 2, 16).isoformat()}  # Monday, -30%
    assert any(d.anomaly_type == "record_count_drop" for d in detect_all(ex, _history(), Thresholds()))
    assert detect_all(ex, _history(), Thresholds(use_rolling=False, use_zscore=False)) == []


def test_zscore_only_mode():
    hist = [{"status": "success", "records_out": v, "duration_seconds": 5.0, "started_at": None}
            for v in (1000, 1010, 990, 1005, 995, 1002, 998)]
    ex = {"status": "success", "records_out": 940, "duration_seconds": 5.0}   # -5.9%: below the % rule, far in std-dev terms
    assert detect_all(ex, hist, Thresholds(use_rolling=False))[0].method == "zscore"
    assert detect_all(ex, hist, Thresholds(use_zscore=False)) == []


def test_threshold_validation_for_new_keys():
    assert validate_thresholds({"use_seasonal": False, "seasonal_min_samples": 4})
    for bad in ({"use_zscore": 1}, {"use_rolling": "yes"}, {"seasonal_min_samples": 2.5}, {"seasonal_min_samples": -1}):
        with pytest.raises(ValueError):
            validate_thresholds(bad)
