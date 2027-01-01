import asyncio
import sys
from datetime import date
from pathlib import Path

import httpx2
import pytest
from mcp import Client, StdioServerParameters

from oura_mcp import api, server


def call(name, **arguments):
    async def run():
        async with Client(server.mcp) as client:
            return await client.call_tool(name, arguments)

    result = asyncio.run(run())
    assert not result.is_error, result.content
    assert result.structured_content is not None
    return result.structured_content


def test_real_stdio_discovery_and_missing_auth(oura):
    params = StdioServerParameters(
        command=str(Path(sys.executable).with_name("oura-mcp")),
        args=["serve"],
        env={"OURA_TOKEN_FILE": str(oura.path)},
    )

    async def run():
        async with Client(params, read_timeout_seconds=15) as client:
            tools = (await client.list_tools()).tools
            assert {tool.name for tool in tools} == {
                "personal_info",
                "sleep_periods",
                "daily_sleep",
                "daily_readiness",
                "daily_activity",
                "heart_rate",
                "workouts",
                "sessions",
                "daily_spo2",
                "daily_stress",
                "daily_resilience",
                "vo2_max",
                "cardiovascular_age",
                "recovery_snapshot",
            }
            assert all(tool.annotations.read_only_hint and tool.output_schema for tool in tools)
            result = await client.call_tool("personal_info")
            assert result.is_error and "oura-mcp auth" in result.content[0].text

    asyncio.run(run())


def test_paginated_sleep_keeps_filters_and_drops_raw_arrays(authorized):
    period = {
        "day": "2026-03-07",
        "type": "long_sleep",
        "bedtime_start": "2026-03-06T22:15:00-05:00",
        "bedtime_end": "2026-03-07T06:15:00-05:00",
        "total_sleep_duration": 27000,
        "deep_sleep_duration": 5400,
        "rem_sleep_duration": 7200,
        "light_sleep_duration": 14400,
        "time_in_bed": 28800,
        "awake_time": 1800,
        "efficiency": 94,
        "latency": 510,
        "average_heart_rate": 56.2,
        "lowest_heart_rate": 47,
        "average_hrv": 53,
        "average_breath": 15,
        "sleep_phase_5_min": "432211",
        "hrv": {"items": [1] * 200},
        "heart_rate": {"items": [2] * 500},
        "movement_30_sec": "1" * 500,
    }
    authorized.responses.extend(
        [
            {"data": [period], "next_token": "p+1/=="},
            {"data": [], "next_token": "p2"},
            {
                "data": [
                    {"day": "2026-03-08", "type": "late_nap"},
                    {"day": "2026-03-09", "type": "long_sleep"},
                ],
                "next_token": None,
            },
        ]
    )
    result = call("sleep_periods", start_date="2026-03-07", end_date="2026-03-08")
    assert result["sleep_periods"] == [
        {
            "day": "2026-03-07",
            "type": "long_sleep",
            "bedtime_start": period["bedtime_start"],
            "bedtime_end": period["bedtime_end"],
            "sleep_min": 450,
            "deep_min": 90,
            "rem_min": 120,
            "light_min": 240,
            "in_bed_min": 480,
            "awake_min": 30,
            "efficiency_pct": 94,
            "latency_min": 8.5,
            "avg_hr_bpm": 56.2,
            "lowest_hr_bpm": 47,
            "avg_hrv_ms": 53,
            "breaths_per_min": 15,
            "hypnogram_5_min": "432211",
        },
        {"day": "2026-03-08", "type": "late_nap"},
    ]
    assert [r.url.params.get("next_token") for r in authorized.requests] == [None, "p+1/==", "p2"]
    for request in authorized.requests:
        assert request.url.path == "/v2/usercollection/sleep"
        assert request.url.params["start_date"] == "2026-03-07"
        assert request.url.params["end_date"] == "2026-03-09"
        assert "hrv" not in request.url.params["fields"].split(",")
        assert request.headers["authorization"] == "Bearer access-1"


@pytest.mark.parametrize(
    ("tool", "path", "data", "expected"),
    [
        ("daily_sleep", "daily_sleep", {"score": 75}, {"score": 75}),
        (
            "daily_readiness",
            "daily_readiness",
            {"score": 84, "temperature_deviation": -0.2, "contributors": {"hrv_balance": 78}},
            {"score": 84, "temperature_deviation_c": -0.2, "contributors": {"hrv_balance": 78}},
        ),
        (
            "daily_activity",
            "daily_activity",
            {"steps": 0, "high_activity_time": 120, "met": [1, 2]},
            {"steps": 0, "high_activity_min": 2},
        ),
        (
            "workouts",
            "workout",
            {"activity": "cycling", "distance": 3000, "calories": 80},
            {"activity": "cycling", "distance_m": 3000, "kcal": 80},
        ),
        (
            "sessions",
            "session",
            {
                "heart_rate": {"items": [55, None, 65]},
                "heart_rate_variability": {"items": [None]},
                "mood": "good",
                "motion_count": [1],
            },
            {"avg_hr_bpm": 60, "mood": "good"},
        ),
        (
            "daily_spo2",
            "daily_spo2",
            {"spo2_percentage": {"average": 98.5}},
            {"avg_spo2_pct": 98.5},
        ),
        (
            "daily_stress",
            "daily_stress",
            {"stress_high": 3600, "recovery_high": 1800},
            {"high_stress_min": 60, "high_recovery_min": 30},
        ),
        ("daily_resilience", "daily_resilience", {"level": "solid"}, {"level": "solid"}),
        ("vo2_max", "vO2_max", {"vo2_max": 47}, {"vo2_max_ml_kg_min": 47}),
        (
            "cardiovascular_age",
            "daily_cardiovascular_age",
            {"vascular_age": 34, "pulse_wave_velocity": 6.1},
            {"vascular_age_years": 34, "pulse_wave_velocity_m_s": 6.1},
        ),
    ],
)
def test_collection_tools(authorized, tool, path, data, expected):
    day = "2026-06-01"
    authorized.responses.append({"data": [{"id": "private", "day": day, **data}]})
    assert call(tool, end_date=day) == {tool: [{"day": day, **expected}]}
    (request,) = authorized.requests
    assert request.url.path == f"/v2/usercollection/{path}"
    assert request.url.params["start_date"] == "2026-05-26"


def test_profile_omits_identifiers(authorized):
    authorized.responses.append({"id": "private", "age": 40, "email": "hidden@example.com"})
    assert call("personal_info") == {"age": 40}
    assert authorized.requests[0].url.path == "/v2/usercollection/personal_info"


def test_heart_rate_aggregates_across_pages(authorized):
    rows = [
        {"timestamp": f"2026-01-01T00:{minute:02}:00Z", "bpm": bpm, "source": "awake"}
        for minute, bpm in [(0, 50), (5, 70), (10, 90), (15, 110)]
    ]
    authorized.responses.extend(
        [
            {"data": rows[:1], "next_token": "second"},
            {"data": rows[1:]},
            {"data": rows},
        ]
    )
    args = {
        "start_datetime": "2026-01-01T01:00:00+01:00",
        "end_datetime": "2026-01-01T01:20:00+01:00",
    }
    result = call("heart_rate", max_points=2, **args)
    assert result["sample_count"] == 4 and result["interval_seconds"] == 600
    assert result["intervals"] == [
        {"start": "2026-01-01T01:00:00+01:00", "min_bpm": 50, "max_bpm": 70, "avg_bpm": 60, "n": 2},
        {
            "start": "2026-01-01T01:10:00+01:00",
            "min_bpm": 90,
            "max_bpm": 110,
            "avg_bpm": 100,
            "n": 2,
        },
    ]
    assert call("heart_rate", max_points=4, **args) == {"samples": rows}
    assert authorized.requests[1].url.params["next_token"] == "second"
    assert "%2B01" in str(authorized.requests[0].url)
    assert authorized.requests[0].url.path == "/v2/usercollection/heartrate"


def test_snapshot_calendar_windows_main_sleep_and_missing_values(authorized):
    def night(day, hrv, lowest, hours=8, kind="long_sleep"):
        return {
            "day": f"2026-01-{day:02}",
            "type": kind,
            "average_hrv": hrv,
            "lowest_heart_rate": lowest,
            "total_sleep_duration": hours * 3600,
        }

    authorized.responses.extend(
        [
            {
                "data": [
                    night(31, 90, 39),
                    night(31, 5, 5, 1, "late_nap"),
                    night(30, None, 50, 7),
                    night(24, 60, 40),
                    night(24, 1, 1, 4),
                ],
                "next_token": "more",
            },
            {"data": [night(23, 30, 55, 6), night(1, 60, 55, 9), night(29, 0, 0, 1, "rest")]},
            {"data": [{"day": "2026-01-31", "score": 92}]},
            {"data": [{"day": "2026-01-31", "score": 80, "temperature_deviation": 0}]},
        ]
    )
    snapshot = call("recovery_snapshot", day="2026-01-31")
    assert snapshot["last_night"]["avg_hrv_ms"] == 90
    assert snapshot["daily_sleep"]["score"] == 92
    assert snapshot["readiness"]["score"] == 80
    assert snapshot["readiness"]["temperature_deviation_c"] == 0
    assert snapshot["baselines"] == {
        "7d": {
            "avg_hrv_ms": {"mean": 60, "n": 1},
            "lowest_hr_bpm": {"mean": 45, "n": 2},
            "sleep_min": {"mean": 450, "n": 2},
        },
        "30d": {
            "avg_hrv_ms": {"mean": 50, "n": 3},
            "lowest_hr_bpm": {"mean": 50, "n": 4},
            "sleep_min": {"mean": 450, "n": 4},
        },
    }


def test_unsynced_day_never_substitutes_stale_sleep(authorized):
    authorized.responses.extend(
        [
            {"data": [{"day": "2026-03-06", "type": "long_sleep"}]},
            {"data": []},
            {"data": []},
        ]
    )
    result = server.recovery_snapshot(date(2026, 3, 7))
    assert result["last_night"] is result["readiness"] is None
    assert result["baselines"]["7d"]["avg_hrv_ms"] == {"mean": None, "n": 0}


def test_rate_limit_honors_retry_after_across_calls(authorized, monkeypatch):
    monkeypatch.setattr(api.time, "monotonic", lambda: 100)
    authorized.responses.extend([httpx2.Response(429, headers={"Retry-After": "42"}), {"age": 30}])
    for _ in range(2):
        with pytest.raises(api.ToolError, match="429.*42 seconds"):
            server.personal_info()
    assert len(authorized.requests) == 1
    monkeypatch.setattr(api.time, "monotonic", lambda: 142)
    assert server.personal_info() == {"age": 30}


def test_membership_and_pagination_errors(authorized):
    page = {"data": [], "next_token": "loop"}
    authorized.responses.extend([httpx2.Response(403), page, page])
    with pytest.raises(api.ToolError, match="membership.*scopes"):
        server.personal_info()
    with pytest.raises(api.ToolError, match="repeated pagination"):
        list(api.rows("sleep"))


def test_bad_ranges_rejected_before_http(authorized):
    with pytest.raises(api.ToolError, match="start_date"):
        server.records("daily_sleep", date(2026, 2, 2), date(2026, 2, 1))
    with pytest.raises(api.ToolError, match="max_points"):
        server.heart_rate(max_points=501)
    assert not authorized.requests


def test_calendar_overflow_is_an_actionable_tool_error(authorized):
    async def run():
        async with Client(server.mcp) as client:
            for day in ("0001-01-01", "9999-12-31"):
                result = await client.call_tool("daily_sleep", {"end_date": day})
                assert result.is_error and "calendar" in result.content[0].text

    asyncio.run(run())
    assert not authorized.requests
