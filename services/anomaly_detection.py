"""Deterministic anomaly detection (no LLM, no pydantic). Pure functions, fully unit-testable.

History lists are chronological (oldest -> newest). Only successful runs form the baseline.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass, fields
from datetime import datetime
from typing import Any, Optional, Sequence

SEVERITY_ORDER = {"low": 0, "medium": 1, "high": 2, "critical": 3}


@dataclass
class Thresholds:
    record_drop_high_pct: float = 25.0
    record_drop_medium_pct: float = 10.0
    duration_increase_pct: float = 100.0
    zscore_threshold: float = 3.0
    quality_drop_points: float = 5.0
    rolling_window: int = 7
    min_history: int = 3
    seasonal_min_samples: int = 3   # same-weekday runs needed before the weekday pattern is trusted
    use_rolling: bool = True        # percentage change vs rolling average
    use_zscore: bool = True         # standard-deviation rule
    use_seasonal: bool = True       # compare with the same weekday when enough history exists
    # Absolute checks that need NO history (essential for the first run on real data). 0 = disabled.
    quality_min_score: float = 0.0   # flag a run whose quality score is below this (0-100)
    row_loss_max_pct: float = 0.0    # flag a run that loses more than this % of its input rows

    @classmethod
    def from_dict(cls, base: Optional[dict] = None, overrides: Optional[dict] = None) -> "Thresholds":
        """Merge global defaults with per-pipeline overrides; unknown keys are ignored."""
        merged = {**(base or {}), **(overrides or {})}
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in merged.items() if k in known and v is not None})


@dataclass
class Detection:
    anomaly_type: str
    severity: str
    method: str
    expected: Optional[float]
    actual: Optional[float]
    deviation_pct: Optional[float]
    recommended_action: str
    detail: str = ""


def pct_change(expected: Optional[float], actual: Optional[float]) -> Optional[float]:
    if expected in (None, 0) or actual is None:
        return None
    return (actual - expected) / expected * 100.0


def _window(values: Sequence[Optional[float]], th: Thresholds) -> list[float]:
    vals = [float(v) for v in values if v is not None]
    return vals[-th.rolling_window:]


def _zscore(current: float, vals: list[float], th: Thresholds) -> Optional[tuple[float, float]]:
    if len(vals) < max(th.min_history, 2):
        return None
    sd = statistics.stdev(vals)
    if sd == 0:
        return None
    mean = statistics.fmean(vals)
    return (current - mean) / sd, mean


def detect_record_anomalies(current: Optional[float], history: Sequence[Optional[float]],
                            th: Thresholds, scope: str = "rolling") -> list[Detection]:
    """Compare record count to the baseline (percentage rule), then Z-score.

    `scope` is "rolling" (last N runs) or "seasonal" (last N runs on the same weekday); it is
    recorded in Detection.method so users can see which pattern fired.
    """
    vals = _window(history, th)
    if current is None or not vals:
        return []
    mean = statistics.fmean(vals)
    dev = pct_change(mean, current)
    label = "same-weekday " if scope == "seasonal" else ""
    out: list[Detection] = []
    if dev is not None and th.use_rolling:
        if dev <= -th.record_drop_medium_pct:
            if dev <= -2 * th.record_drop_high_pct:
                sev = "critical"
            elif dev <= -th.record_drop_high_pct:
                sev = "high"
            else:
                sev = "medium"
            out.append(Detection(
                "record_count_drop", sev, f"{scope}_avg_threshold", mean, current, dev,
                "Compare source vs transformed row counts and inspect the transformation "
                "logic (joins/filters) and execution logs.",
                f"Average of last {len(vals)} {label}runs = {mean:,.0f}"))
        elif dev >= th.record_drop_high_pct:
            out.append(Detection(
                "record_count_spike", "medium", "rolling_avg_threshold", mean, current, dev,
                "Check for duplicated input or join fan-out.",
                f"Average of last {len(vals)} {label}runs = {mean:,.0f}"))
    if not out and th.use_zscore:
        z = _zscore(current, vals, th)
        if z and abs(z[0]) >= th.zscore_threshold:
            zs, m = z
            out.append(Detection(
                "record_count_drop" if zs < 0 else "record_count_spike",
                "high" if abs(zs) >= 2 * th.zscore_threshold else "medium",
                "zscore" if scope == "rolling" else "seasonal_zscore",
                m, current, pct_change(m, current),
                "Investigate unusual record volume against historical pattern.",
                f"Z-score = {zs:.2f}"))
    return out


def detect_duration_anomalies(current: Optional[float], history: Sequence[Optional[float]],
                              th: Thresholds, scope: str = "rolling") -> list[Detection]:
    vals = _window(history, th)
    if current is None or not vals:
        return []
    mean = statistics.fmean(vals)
    inc = pct_change(mean, current)
    if inc is not None and inc >= th.duration_increase_pct and th.use_rolling:
        return [Detection("long_execution", "high" if inc >= 200 else "medium",
                          f"{scope}_avg_threshold", mean, current, inc,
                          "Check for slow queries, larger input volume, or resource contention.",
                          f"Baseline duration {mean:.1f}s")]
    z = _zscore(current, vals, th) if th.use_zscore else None
    if z and z[0] >= th.zscore_threshold:
        return [Detection("long_execution", "medium", "zscore" if scope == "rolling" else "seasonal_zscore", z[1], current,
                          pct_change(z[1], current),
                          "Investigate unusually long execution.", f"Z-score = {z[0]:.2f}")]
    return []


def detect_quality_drop(current: Optional[float], history: Sequence[Optional[float]],
                        th: Thresholds) -> list[Detection]:
    vals = _window(history, th)
    if current is None or not vals:
        return []
    mean = statistics.fmean(vals)
    drop = mean - current
    if drop >= th.quality_drop_points:
        return [Detection("data_quality_drop", "high" if drop >= 15 else "medium",
                          "rolling_avg_threshold", mean, current, pct_change(mean, current),
                          "Review failed data quality checks for the latest output.")]
    return []


def detect_absolute(execution: dict[str, Any], th: Thresholds) -> list[Detection]:
    """History-free checks: low quality score and input-to-output row loss. Disabled unless thresholds are set."""
    found: list[Detection] = []
    q = execution.get("quality_score")
    if th.quality_min_score and q is not None and q < th.quality_min_score:
        found.append(Detection("data_quality_drop", "high" if q < th.quality_min_score - 15 else "medium",
                               "min_quality_score", th.quality_min_score, q, pct_change(th.quality_min_score, q),
                               "Review failed data quality checks for the latest output.",
                               f"Quality score {q} is below the minimum {th.quality_min_score}"))
    rin, rout = execution.get("records_in"), execution.get("records_out")
    if th.row_loss_max_pct and rin and rout is not None and execution.get("status") == "success":
        loss = (rin - rout) / rin * 100.0
        if loss > th.row_loss_max_pct:
            found.append(Detection("record_count_drop", "high" if loss >= 2 * th.row_loss_max_pct else "medium",
                                   "row_loss_vs_source", float(rin), float(rout), pct_change(rin, rout),
                                   "Check joins/filters that drop input rows.",
                                   f"{loss:.1f}% of input rows were lost (limit {th.row_loss_max_pct}%)"))
    return found


def detect_status(status: Optional[str]) -> list[Detection]:
    mapping = {
        "failed": ("task_failure", "high", "Inspect the failed task logs."),
        "timeout": ("execution_timeout", "high", "Inspect long-running task and resources."),
        "delayed": ("delayed_execution", "medium", "Check scheduler and upstream dependencies."),
    }
    if status in mapping:
        t, sev, action = mapping[status]
        return [Detection(t, sev, "status", None, None, None, action, f"Run status = {status}")]
    return []


def _weekday(ts: Any) -> Optional[int]:
    try:
        return datetime.fromisoformat(ts).weekday() if isinstance(ts, str) else ts.weekday()
    except (ValueError, AttributeError, TypeError):
        return None


def seasonal_baseline(execution: dict[str, Any], ok_hist: Sequence[dict[str, Any]], key: str,
                      th: Thresholds) -> Optional[list[Optional[float]]]:
    """Values of `key` from earlier successful runs on the same weekday as `execution`, if there are enough
    of them to trust the pattern; otherwise None (callers fall back to the rolling baseline).

    Why: a business that sells half as much on Sundays would otherwise raise a false 'record drop'
    every Sunday against a Monday-to-Saturday average.
    """
    if not th.use_seasonal:
        return None
    wd = _weekday(execution.get("started_at"))
    if wd is None:
        return None
    same = [h.get(key) for h in ok_hist if _weekday(h.get("started_at")) == wd and h.get(key) is not None]
    return same if len(same) >= th.seasonal_min_samples else None


def detect_all(execution: dict[str, Any], history: Sequence[dict[str, Any]],
               th: Thresholds) -> list[Detection]:
    """Run every detector on one execution. Returns detections sorted by severity (desc).

    Record volume and duration use the same-weekday baseline when enough history exists (time-based
    pattern), otherwise the rolling baseline.
    """
    ok_hist = [h for h in history if h.get("status") == "success"]
    found: list[Detection] = []
    found += detect_status(execution.get("status"))
    for key, fn in (("records_out", detect_record_anomalies), ("duration_seconds", detect_duration_anomalies)):
        seasonal = seasonal_baseline(execution, ok_hist, key, th)
        if seasonal is not None:
            found += fn(execution.get(key), seasonal, th, scope="seasonal")
        else:
            found += fn(execution.get(key), [h.get(key) for h in ok_hist], th)
    found += detect_quality_drop(execution.get("quality_score"),
                                 [h.get("quality_score") for h in ok_hist], th)
    found += detect_absolute(execution, th)
    return sorted(found, key=lambda d: SEVERITY_ORDER[d.severity], reverse=True)
