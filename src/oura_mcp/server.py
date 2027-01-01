"""Read-only tools. Only the fields below can leave the server."""

from datetime import UTC, date, datetime, timedelta
from statistics import fmean

from mcp.server import MCPServer
from mcp.types import ToolAnnotations

from . import __version__, api

mcp = MCPServer("oura-mcp", version=__version__, log_level="WARNING")
READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True)

# Use the same allowlist for the v2 fields query and local projection.
FIELDS = {
    "sleep": (
        "type bedtime_start bedtime_end total_sleep_duration time_in_bed awake_time "
        "deep_sleep_duration light_sleep_duration rem_sleep_duration efficiency latency "
        "average_heart_rate lowest_heart_rate average_hrv average_breath sleep_phase_5_min"
    ),
    "daily_sleep": "score contributors",
    "daily_readiness": "score contributors temperature_deviation temperature_trend_deviation",
    "daily_activity": (
        "score steps active_calories total_calories equivalent_walking_distance "
        "high_activity_time medium_activity_time low_activity_time sedentary_time contributors"
    ),
    "workout": "activity start_datetime end_datetime intensity source calories distance",
    "session": "type mood start_datetime end_datetime heart_rate heart_rate_variability",
    "daily_spo2": "spo2_percentage breathing_disturbance_index",
    "daily_stress": "day_summary stress_high recovery_high",
    "daily_resilience": "level contributors",
    "vO2_max": "vo2_max timestamp",
    "daily_cardiovascular_age": "vascular_age pulse_wave_velocity",
}
MINUTES = {
    "total_sleep_duration": "sleep_min",
    "time_in_bed": "in_bed_min",
    "awake_time": "awake_min",
    "deep_sleep_duration": "deep_min",
    "light_sleep_duration": "light_min",
    "rem_sleep_duration": "rem_min",
    "latency": "latency_min",
    "high_activity_time": "high_activity_min",
    "medium_activity_time": "medium_activity_min",
    "low_activity_time": "low_activity_min",
    "sedentary_time": "sedentary_min",
    "stress_high": "high_stress_min",
    "recovery_high": "high_recovery_min",
}
LABELS = {
    "efficiency": "efficiency_pct",
    "sleep_phase_5_min": "hypnogram_5_min",
    "average_heart_rate": "avg_hr_bpm",
    "lowest_heart_rate": "lowest_hr_bpm",
    "average_hrv": "avg_hrv_ms",
    "average_breath": "breaths_per_min",
    "temperature_deviation": "temperature_deviation_c",
    "temperature_trend_deviation": "temperature_trend_deviation_c",
    "active_calories": "active_kcal",
    "total_calories": "total_kcal",
    "equivalent_walking_distance": "walking_equivalent_m",
    "calories": "kcal",
    "distance": "distance_m",
    "vascular_age": "vascular_age_years",
    "pulse_wave_velocity": "pulse_wave_velocity_m_s",
    "vo2_max": "vo2_max_ml_kg_min",
}


def project(row, fields):
    result = {}
    for key in fields:
        value = row.get(key)
        if value is None:
            continue
        if key in MINUTES:
            result[MINUTES[key]] = round(value / 60, 1)
        elif key == "spo2_percentage":
            result["avg_spo2_pct"] = value.get("average")
        elif key in ("heart_rate", "heart_rate_variability"):
            samples = [v for v in value["items"] if v is not None]
            if samples:
                label = "avg_hr_bpm" if key == "heart_rate" else "avg_hrv_ms"
                result[label] = round(fmean(samples), 1)
        else:
            result[LABELS.get(key, key)] = value
    return result


def shift(day, days):
    try:
        return day + timedelta(days=days)
    except OverflowError:
        raise api.ToolError("Date range extends beyond the supported calendar.") from None


def records(endpoint, start, end):
    if start > end:
        raise api.ToolError("start_date must be on or before end_date.")
    fields = ["day", *FIELDS[endpoint].split()]
    # Query through the next midnight, then enforce inclusive Oura days locally.
    rows = api.rows(
        endpoint,
        fields=",".join(fields),
        start_date=start.isoformat(),
        end_date=shift(end, 1).isoformat(),
    )
    return [
        project(row, fields)
        for row in rows
        if start <= date.fromisoformat(row["day"]) <= end and row.get("type") != "deleted"
    ]


def register(name, endpoint, description):
    description += " Inclusive YYYY-MM-DD dates, defaulting to seven days ending today."

    @mcp.tool(name=name, description=description, annotations=READ_ONLY)
    def query(
        start_date: date | None = None, end_date: date | None = None
    ) -> dict[str, list[dict]]:
        end = end_date or date.today()
        return {name: records(endpoint, start_date or shift(end, -6), end)}


register("sleep_periods", "sleep", "Sleep stages, HR, HRV, breathing and 5-minute hypnogram.")
register("daily_sleep", "daily_sleep", "Daily sleep scores and contributors.")
register("daily_readiness", "daily_readiness", "Readiness scores, contributors and temperature.")
register("daily_activity", "daily_activity", "Activity scores, steps, calories and intensity.")
register("workouts", "workout", "Workouts with timestamps, activity, distance and calories.")
register("sessions", "session", "Oura sessions with mood and mean HR and HRV.")
register("daily_spo2", "daily_spo2", "Nightly oxygen saturation and breathing disturbances.")
register("daily_stress", "daily_stress", "High stress and recovery minutes and day summary.")
register("daily_resilience", "daily_resilience", "Resilience levels and contributors.")
register("vo2_max", "vO2_max", "VO2 max estimates when available.")
register("cardiovascular_age", "daily_cardiovascular_age", "Vascular age and pulse wave velocity.")


@mcp.tool(annotations=READ_ONLY)
def personal_info() -> dict[str, object]:
    """Get Oura profile age, height, weight and biological sex without email or identifiers."""
    return project(api.get("personal_info"), ["age", "height", "weight", "biological_sex"])


@mcp.tool(annotations=READ_ONLY)
def heart_rate(
    start_datetime: datetime | None = None,
    end_datetime: datetime | None = None,
    max_points: int = 144,
) -> dict[str, object]:
    """HR samples for ISO 8601 times with offsets (last 24h). Above max_points (1-500),
    return min, mean and max BPM for nonempty equal time intervals."""
    end = end_datetime or datetime.now(UTC)
    start = start_datetime or shift(end, -1)
    if not start.tzinfo or not end.tzinfo or start >= end or not 1 <= max_points <= 500:
        raise api.ToolError(
            "Use increasing datetimes with UTC offsets and max_points from 1 to 500."
        )
    samples, buckets = [], {}
    count = 0
    for row in api.rows(
        "heartrate",
        start_datetime=start.isoformat(),
        end_datetime=end.isoformat(),
        fields="timestamp,bpm,source",
    ):
        stamp = datetime.fromisoformat(row["timestamp"])
        if not start <= stamp <= end:
            continue
        count += 1
        if count <= max_points:
            samples.append(project(row, ["timestamp", "bpm", "source"]))
        index = min(int((stamp - start) / (end - start) * max_points), max_points - 1)
        bpm = row["bpm"]
        bucket = buckets.setdefault(index, {"min_bpm": bpm, "max_bpm": bpm, "sum": 0, "n": 0})
        bucket["min_bpm"] = min(bucket["min_bpm"], bpm)
        bucket["max_bpm"] = max(bucket["max_bpm"], bpm)
        bucket["sum"] += bpm
        bucket["n"] += 1
    if count <= max_points:
        return {"samples": samples}
    width = (end - start) / max_points
    for i, bucket in buckets.items():
        bucket["start"] = (start + i * width).isoformat()
        bucket["avg_bpm"] = round(bucket.pop("sum") / bucket["n"], 1)
    return {
        "sample_count": count,
        "interval_seconds": width.total_seconds(),
        "intervals": [buckets[i] for i in sorted(buckets)],
    }


@mcp.tool(annotations=READ_ONLY)
def recovery_snapshot(day: date | None = None) -> dict[str, object]:
    """Main sleep and readiness for an Oura day (YYYY-MM-DD, default today), with means
    over the preceding 7 and 30 days. Missing nights are excluded, never filled with zeros."""
    day = day or date.today()
    nights = {}
    for sleep in records("sleep", shift(day, -30), day):
        key = sleep["day"]
        if sleep.get("type") == "long_sleep" and (
            key not in nights or sleep.get("sleep_min", 0) > nights[key].get("sleep_min", 0)
        ):
            nights[key] = sleep

    def baseline(days):
        start = shift(day, -days).isoformat()
        history = [night for key, night in nights.items() if start <= key < day.isoformat()]
        result = {}
        for metric in ("avg_hrv_ms", "lowest_hr_bpm", "sleep_min"):
            values = [night[metric] for night in history if metric in night]
            result[metric] = {"mean": round(fmean(values), 1) if values else None, "n": len(values)}
        return result

    def today(endpoint):
        return next(iter(records(endpoint, day, day)), None)

    return {
        "day": day.isoformat(),
        "last_night": nights.get(day.isoformat()),
        "daily_sleep": today("daily_sleep"),
        "readiness": today("daily_readiness"),
        "baselines": {"7d": baseline(7), "30d": baseline(30)},
    }
