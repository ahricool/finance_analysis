# -*- coding: utf-8 -*-
"""Tests for the Celery scheduling registry, Beat schedule, and next-run math."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from finance_analysis.tasks.celery.app import celery_app  # pragma: allowlist secret
from finance_analysis.tasks.celery.schedule import (  # pragma: allowlist secret
    ALL_QUEUES,
    build_beat_schedule,
    build_task_routes,
    celery_task_name,
    get_scheduled_task_definition,
    get_scheduled_task_definitions,
)
from finance_analysis.tasks.celery.schedule.cron import (
    LocalizedCrontab,
    compute_next_run,
    next_run_for_crontab,
)  # pragma: allowlist secret

EXPECTED_JOBS = {
    "contract_daily_sync": ("scheduled_contract_daily_sync", "UTC"),
    "analysis_us_pre_close_review": ("scheduled_us_pre_close_review", "America/New_York"),
    "market_heatmap_cn": ("scheduled_market_heatmap_cn", "Asia/Shanghai"),
    "market_heatmap_us": ("scheduled_market_heatmap_us", "America/New_York"),
    "stock_strategies": ("scheduled_stock_strategies", "Asia/Shanghai"),
    "industry_reference_sync": ("scheduled_industry_reference_sync", "Asia/Shanghai"),
    "options_intelligence_daily": ("scheduled_options_intelligence_daily", "America/New_York"),
    "earnings_outlook_final": ("scheduled_earnings_outlook_final", "America/New_York"),
    "earnings_outlook_review": ("scheduled_earnings_outlook_review", "America/New_York"),
    "intraday_confirmation_cn": ("scheduled_intraday_confirmation_cn", "Asia/Shanghai"),
    "intraday_confirmation_us": ("scheduled_intraday_confirmation_us", "America/New_York"),
    "signal_center_cn": ("scheduled_signal_center_cn", "Asia/Shanghai"),
    "signal_center_us": ("scheduled_signal_center_us", "America/New_York"),
    "confluence_cn": ("scheduled_confluence_cn", "Asia/Shanghai"),
    "confluence_us": ("scheduled_confluence_us", "America/New_York"),
    "dragon_tiger_flow_cn": ("scheduled_dragon_tiger_flow_cn", "Asia/Shanghai"),
    "industry_strength_preview_cn": ("scheduled_industry_strength_preview_cn", "Asia/Shanghai"),
    "market_sentiment_cn": ("scheduled_market_sentiment_cn", "Asia/Shanghai"),
    "industry_strength_cn": ("scheduled_industry_strength_cn", "Asia/Shanghai"),
    "market_structure_cn": ("scheduled_market_structure_cn", "Asia/Shanghai"),
    "style_ratios_cn": ("scheduled_style_ratios_cn", "Asia/Shanghai"),
    "market_structure_us": ("scheduled_market_structure_us", "America/New_York"),
    "style_ratios_us": ("scheduled_style_ratios_us", "America/New_York"),
    "market_calendar": ("scheduled_market_calendar", "America/New_York"),
    "business_profile_sync": ("scheduled_business_profile_sync", "Asia/Shanghai"),
    "reference_data_sync": ("scheduled_reference_data_sync", "Asia/Shanghai"),
    "market_data_sync_cn": ("scheduled_market_data_sync_cn", "Asia/Shanghai"),
    "market_data_sync_us": ("scheduled_market_data_sync_us", "America/New_York"),
    "analysis_a_share_pre_close_review": ("scheduled_a_share_pre_close_review", "Asia/Shanghai"),
    "quant_cleanup": ("scheduled_quant_cleanup", "Asia/Shanghai"),
    "quant_daily_pipeline_us": ("scheduled_quant_daily_us", "America/New_York"),
    "quant_daily_pipeline_cn": ("scheduled_quant_daily_cn", "Asia/Shanghai"),
    "etf_rotation_cn": ("scheduled_etf_rotation_cn", "Asia/Shanghai"),
    "etf_rotation_us": ("scheduled_etf_rotation_us", "America/New_York"),
    "etf_rotation_preview_cn": ("scheduled_etf_rotation_preview_cn", "Asia/Shanghai"),
    "etf_rotation_preview_us": ("scheduled_etf_rotation_preview_us", "America/New_York"),
    "trend_following_cn": ("scheduled_trend_following_cn", "Asia/Shanghai"),
    "trend_following_us": ("scheduled_trend_following_us", "America/New_York"),
    "trend_following_preview_cn": ("scheduled_trend_following_preview_cn", "Asia/Shanghai"),
    "trend_following_preview_us": ("scheduled_trend_following_preview_us", "America/New_York"),
}


def test_registry_preserves_job_id_task_type_and_timezone():
    definitions = {d.job_id: d for d in get_scheduled_task_definitions()}
    assert set(definitions) == set(EXPECTED_JOBS)
    for job_id, (task_type, tz) in EXPECTED_JOBS.items():
        definition = definitions[job_id]
        assert definition.task_type == task_type
        assert definition.timezone == tz
        assert definition.allow_manual_run is (job_id != "industry_strength_preview_cn")
        assert definition.celery_task_name == celery_task_name(job_id)


def test_all_original_jobs_enter_beat_schedule():
    schedule = build_beat_schedule()
    task_names = {entry["task"] for entry in schedule.values()}
    for job_id in EXPECTED_JOBS:
        definition = get_scheduled_task_definition(job_id)
        if definition.enabled:
            assert celery_task_name(job_id) in task_names


def test_beat_entries_carry_scheduler_kwargs_queue_and_expires():
    schedule = build_beat_schedule()
    scheduled = schedule["market_structure_us"]
    assert scheduled["kwargs"]["scheduler_job_id"] == "market_structure_us"
    assert scheduled["kwargs"]["_trigger_source"] == "scheduler"
    assert scheduled["options"]["queue"] == "analysis"
    assert scheduled["options"]["expires"] > 0


def test_market_heatmap_beat_runs_every_fifteen_minutes_during_weekday_sessions():
    beat = build_beat_schedule()
    for market, zone_name, minutes in (
        ("cn", "Asia/Shanghai", (*range(9 * 60 + 30, 11 * 60 + 30, 15), *range(13 * 60, 15 * 60, 15))),
        ("us", "America/New_York", range(9 * 60 + 30, 16 * 60, 15)),
    ):
        schedules = [
            entry["schedule"] for entry in beat.values()
            if entry["kwargs"]["scheduler_job_id"] == f"market_heatmap_{market}"
        ]
        zone = ZoneInfo(zone_name)
        friday = datetime(2026, 3, 6, tzinfo=zone)
        now = friday
        for minute in minutes:
            now = compute_next_run(schedules, zone_name, now=now)
            assert now == (friday + timedelta(minutes=minute)).astimezone(timezone.utc)

        # New York moves to daylight saving time over this weekend.
        monday_open = datetime(2026, 3, 9, 9, 30, tzinfo=zone)
        assert compute_next_run(schedules, zone_name, now=now) == monday_open.astimezone(timezone.utc)


def test_options_scan_runs_once_after_close_new_york_time():
    entries = [
        entry for entry in build_beat_schedule().values()
        if entry["task"].startswith("scheduled.options_intelligence")
    ]
    assert [entry["task"] for entry in entries] == ["scheduled.options_intelligence_daily"]
    assert entries[0]["options"] == {"queue": "ingestion", "expires": 3600}
    schedule = entries[0]["schedule"]
    assert schedule.hour == {17}
    assert schedule.minute == {0}
    assert schedule.day_of_week == {1, 2, 3, 4, 5}
    assert str(schedule.tz) == "America/New_York"

    # The next run after Friday at 17:00 EST is Monday at 17:00 EDT.
    friday = datetime(2026, 3, 6, 22, tzinfo=timezone.utc)
    monday = datetime(2026, 3, 9, 21, tzinfo=timezone.utc)
    assert get_scheduled_task_definition("options_intelligence_daily").next_run_time(now=friday) == monday


def test_a_share_pre_close_review_runs_once_at_1410():
    definition = get_scheduled_task_definition("analysis_a_share_pre_close_review")

    assert definition.timezone == "Asia/Shanghai"
    assert {(item.hour, item.minute, item.day_of_week, item.timezone) for item in definition.schedules} == {
        ("14", "10", "mon-fri", "Asia/Shanghai")
    }
    assert "14:10" in definition.schedule_text


def test_all_scheduled_celery_tasks_are_registered():
    celery_app.loader.import_default_modules()
    for job_id in EXPECTED_JOBS:
        assert celery_task_name(job_id) in celery_app.tasks


def test_worker_disable_prefetch_is_true():
    assert celery_app.conf.worker_disable_prefetch is True


def test_task_routes_match_worker_queues():
    routes = build_task_routes()
    routed_queues = {route["queue"] for route in routes.values()}
    assert routed_queues.issubset(set(ALL_QUEUES))
    # Every scheduled task is routed.
    for job_id in EXPECTED_JOBS:
        assert celery_task_name(job_id) in routes


def test_acks_late_is_not_globally_enabled():
    assert not celery_app.conf.task_acks_late


def test_single_cron_next_run_is_timezone_aware_utc():
    cron = LocalizedCrontab(minute="0", hour="18", tz="Asia/Shanghai")
    now = datetime(2026, 6, 24, 0, 0, tzinfo=timezone.utc)  # 08:00 Shanghai
    nxt = next_run_for_crontab(cron, "Asia/Shanghai", after=now)
    assert nxt is not None
    assert nxt.tzinfo is not None
    # 18:00 Shanghai == 10:00 UTC same day.
    assert nxt == datetime(2026, 6, 24, 10, 0, tzinfo=timezone.utc)


def test_next_run_rolls_over_to_next_day():
    cron = LocalizedCrontab(minute="0", hour="9", tz="Asia/Shanghai")
    now = datetime(2026, 6, 24, 5, 0, tzinfo=timezone.utc)  # 13:00 Shanghai, past 09:00
    nxt = next_run_for_crontab(cron, "Asia/Shanghai", after=now)
    # Next 09:00 Shanghai is the following day == 01:00 UTC next day.
    assert nxt == datetime(2026, 6, 25, 1, 0, tzinfo=timezone.utc)


def test_market_data_sync_schedules_and_queue():
    cn_hk = get_scheduled_task_definition("market_data_sync_cn")
    us = get_scheduled_task_definition("market_data_sync_us")
    assert cn_hk.queue == us.queue == "ingestion"
    assert cn_hk.allow_manual_run is us.allow_manual_run is True
    assert cn_hk.sync_modes == us.sync_modes == ("incremental", "full")
    beat = build_beat_schedule()
    assert beat["market_data_sync_cn__0"]["kwargs"]["sync_mode"] == "incremental"
    assert beat["market_data_sync_cn__1"]["kwargs"]["sync_mode"] == "full"
    assert beat["market_data_sync_us__0"]["kwargs"]["sync_mode"] == "incremental"
    assert beat["market_data_sync_us__1"]["kwargs"]["sync_mode"] == "full"
    assert {
        (item.hour, item.minute, item.day_of_week, item.day_of_month, item.timezone, item.sync_mode)
        for item in cn_hk.schedules
    } == {
        ("18", "0", "mon-fri", "*", "Asia/Shanghai", "incremental"),
        ("10", "0", "sun", "1-7", "Asia/Shanghai", "full"),
    }
    assert {
        (item.hour, item.minute, item.day_of_week, item.day_of_month, item.timezone, item.sync_mode)
        for item in us.schedules
    } == {
        ("21", "0", "mon-fri", "*", "America/New_York", "incremental"),
        ("10", "0", "sun", "1-7", "America/New_York", "full"),
    }
    assert cn_hk.schedule_text == "周一至周五 18:00 增量；每月第一个周日 10:00 全量（Asia/Shanghai）"
    assert us.schedule_text == "周一至周五 21:00 增量；每月第一个周日 10:00 全量（America/New_York）"


def test_market_data_full_beat_crons_fire_only_on_the_first_sunday_of_each_month():
    beat = build_beat_schedule()
    cn_full = beat["market_data_sync_cn__1"]["schedule"]
    us_full = beat["market_data_sync_us__1"]["schedule"]

    for schedule, timezone_name in ((cn_full, "Asia/Shanghai"), (us_full, "America/New_York")):
        assert schedule.minute == {0}
        assert schedule.hour == {10}
        assert schedule.day_of_week == {0}
        assert schedule.day_of_month == set(range(1, 8))
        assert schedule.tz_name == timezone_name

    assert next_run_for_crontab(
        cn_full,
        "Asia/Shanghai",
        after=datetime(2026, 9, 6, 2, 1, tzinfo=timezone.utc),
    ) == datetime(2026, 10, 4, 2, 0, tzinfo=timezone.utc)
    assert next_run_for_crontab(
        us_full,
        "America/New_York",
        after=datetime(2026, 9, 6, 14, 1, tzinfo=timezone.utc),
    ) == datetime(2026, 10, 4, 14, 0, tzinfo=timezone.utc)


def test_cn_quant_runs_one_hour_after_cn_daily_sync_on_analysis_queue():
    sync = get_scheduled_task_definition("market_data_sync_cn")
    quant = get_scheduled_task_definition("quant_daily_pipeline_cn")

    assert sync.queue == "ingestion"
    assert quant.queue == "analysis"
    assert quant.celery_task_name == "scheduled.quant_daily_pipeline_cn"
    assert {(item.hour, item.minute, item.day_of_week, item.timezone) for item in quant.schedules} == {
        ("19", "0", "mon-fri", "Asia/Shanghai")
    }


def _beat_runs(job_id, start, end):
    # Beat publishes each entry separately. compute_next_run alone hides collisions.
    runs = []
    for entry in build_beat_schedule().values():
        if entry["kwargs"]["scheduler_job_id"] != job_id:
            continue
        schedule = entry["schedule"]
        stamp = start - timedelta(seconds=1)
        while (stamp := next_run_for_crontab(schedule, schedule.tz_name, after=stamp)) < end:
            runs.append(stamp)
    return sorted(runs)


def test_intraday_confirmation_beat_preserves_freeze_and_uses_five_minute_evaluations():
    for market, zone_name, close_hour in (("cn", "Asia/Shanghai", 15), ("us", "America/New_York", 16)):
        job_id = f"intraday_confirmation_{market}"
        assert "每5分钟" in get_scheduled_task_definition(job_id).schedule_text
        for month, day in ((7, 1), (1, 5)):
            start = datetime(2026, month, day, tzinfo=ZoneInfo(zone_name))
            # The 09:20/09:25 freeze slots and return refreshes outside trading hours all run once.
            expected = [
                (start + timedelta(minutes=minute)).astimezone(timezone.utc)
                for minute in range(9 * 60, (close_hour + 1) * 60, 5)
            ]
            assert _beat_runs(job_id, start, start + timedelta(days=1)) == expected


def test_stock_strategies_beat_runs_once_for_overlapping_evening_and_morning_slots():
    shanghai, new_york = ZoneInfo("Asia/Shanghai"), ZoneInfo("America/New_York")
    for month, monday in ((1, 5), (7, 6)):
        start = datetime(2026, month, monday, tzinfo=shanghai)
        expected = set()
        for offset in range(7):
            for zone, evening_hour in ((shanghai, 19), (new_york, 22)):
                day = datetime(2026, month, monday + offset, tzinfo=zone)
                hours = [7, 8]
                if day.weekday() < 5:
                    hours.extend(range(evening_hour, 24))
                for hour in hours:
                    for minute in range(0, 60, 10):
                        expected.add(day.replace(hour=hour, minute=minute).astimezone(timezone.utc))
        assert _beat_runs("stock_strategies", start, start + timedelta(days=7)) == sorted(expected)


def test_trend_following_preview_schedules_use_market_timezones_and_dst():
    cn = get_scheduled_task_definition("trend_following_preview_cn")
    us = get_scheduled_task_definition("trend_following_preview_us")
    assert cn.timezone == "Asia/Shanghai"
    assert us.timezone == "America/New_York"
    assert cn.queue == us.queue == "analysis"
    beat = build_beat_schedule()
    assert len([key for key in beat if key.startswith("trend_following_preview_cn")]) == 3
    assert len([key for key in beat if key.startswith("trend_following_preview_us")]) == 1

    # Summer EDT UTC-4: 10:00 New York == 14:00 UTC.
    summer = datetime(2026, 7, 1, 0, 0, tzinfo=timezone.utc)
    assert us.next_run_time(now=summer) == datetime(2026, 7, 1, 14, 0, tzinfo=timezone.utc)
    # Winter EST UTC-5: 10:00 New York == 15:00 UTC.
    winter = datetime(2026, 1, 5, 0, 0, tzinfo=timezone.utc)
    assert us.next_run_time(now=winter) == datetime(2026, 1, 5, 15, 0, tzinfo=timezone.utc)


def test_etf_rotation_preview_schedules_use_market_timezones_and_dst():
    cn = get_scheduled_task_definition("etf_rotation_preview_cn")
    us = get_scheduled_task_definition("etf_rotation_preview_us")
    assert cn.timezone == "Asia/Shanghai"
    assert us.timezone == "America/New_York"
    assert cn.queue == us.queue == "analysis"
    cn_trend = get_scheduled_task_definition("trend_following_preview_cn")
    us_trend = get_scheduled_task_definition("trend_following_preview_us")
    assert cn.schedules == cn_trend.schedules
    assert us.schedules == us_trend.schedules
    assert cn.schedule_text == cn_trend.schedule_text
    assert us.schedule_text == us_trend.schedule_text
    beat = build_beat_schedule()
    assert len([key for key in beat if key.startswith("etf_rotation_preview_cn")]) == 3
    assert len([key for key in beat if key.startswith("etf_rotation_preview_us")]) == 1

    summer = datetime(2026, 7, 1, 0, 0, tzinfo=timezone.utc)
    assert us.next_run_time(now=summer) == datetime(2026, 7, 1, 14, 0, tzinfo=timezone.utc)
    winter = datetime(2026, 1, 5, 0, 0, tzinfo=timezone.utc)
    assert us.next_run_time(now=winter) == datetime(2026, 1, 5, 15, 0, tzinfo=timezone.utc)


def test_compute_next_run_handles_localized_per_schedule_timezone():
    ny = LocalizedCrontab(minute="30", hour="16", tz="America/New_York")
    summer = datetime(2026, 7, 1, 0, 0, tzinfo=timezone.utc)
    nxt = compute_next_run([ny], "Asia/Shanghai", now=summer)
    assert nxt == datetime(2026, 7, 1, 20, 30, tzinfo=timezone.utc)


def test_scheduled_celery_tasks_are_lifecycle_tracked():
    from finance_analysis.tasks.lifecycle import is_tracked_callable  # pragma: allowlist secret

    celery_app.loader.import_default_modules()
    tasks = {
        definition.job_id: celery_app.tasks[definition.celery_task_name]
        for definition in get_scheduled_task_definitions()
    }
    assert set(tasks) == set(EXPECTED_JOBS)
    for task in tasks.values():
        assert is_tracked_callable(task)


def test_before_publish_creates_single_pending_record_with_scheduler_metadata():
    from unittest.mock import patch

    from finance_analysis.tasks.celery import app as app_module  # pragma: allowlist secret

    events = []

    class _RecordingService:
        def create_pending(self, **kwargs):
            events.append(kwargs)

    with patch.object(app_module, "get_task_lifecycle_service", return_value=_RecordingService()):
        app_module._create_pending_task_record(
            sender="scheduled.market_structure_us",
            headers={"id": "tid-1"},
            body=([], {"scheduler_job_id": "market_structure_us", "_trigger_source": "scheduler"}, {}),
        )

    assert len(events) == 1
    event = events[0]
    assert event["task_id"] == "tid-1"
    metadata = event["metadata"]
    assert metadata.task_type == "scheduled_market_structure_us"
    assert metadata.source == "celery"
    assert metadata.scheduler_job_id == "market_structure_us"
    assert metadata.trigger_source == "scheduler"


def test_before_publish_carries_manual_trigger_metadata():
    from unittest.mock import patch

    from finance_analysis.tasks.celery import app as app_module  # pragma: allowlist secret

    events = []

    class _RecordingService:
        def create_pending(self, **kwargs):
            events.append(kwargs)

    with patch.object(app_module, "get_task_lifecycle_service", return_value=_RecordingService()):
        app_module._create_pending_task_record(
            sender="scheduled.market_structure_us",
            headers={"id": "tid-2"},
            body=(
                [],
                {
                    "scheduler_job_id": "market_structure_us",
                    "_trigger_source": "manual",
                    "_triggered_by_uid": 42,
                },
                {},
            ),
        )

    assert len(events) == 1
    metadata = events[0]["metadata"]
    assert metadata.trigger_source == "manual"
    assert metadata.triggered_by_uid == 42


def test_before_publish_skips_internal_quant_callback_record():
    from unittest.mock import MagicMock, patch

    from finance_analysis.tasks.celery import app as app_module  # pragma: allowlist secret

    service = MagicMock()
    with patch.object(app_module, "get_task_lifecycle_service", return_value=service):
        app_module._create_pending_task_record(
            sender="quant.daily.finalize",
            headers={"id": "callback-1"},
            body=([], {"context": {"market": "CN"}, "_skip_task_record": True}, {}),
        )

    service.create_pending.assert_not_called()


def test_before_publish_uses_importance_task_metadata():
    from unittest.mock import patch

    from finance_analysis.tasks.celery import app as app_module  # pragma: allowlist secret

    events = []

    class _RecordingService:
        def create_pending(self, **kwargs):
            events.append(kwargs)

    with patch.object(app_module, "get_task_lifecycle_service", return_value=_RecordingService()):
        app_module._create_pending_task_record(
            sender="analysis.market_calendar_importance",
            headers={"id": "importance-1"},
            body=([], {"event_ids": [1, 2]}, {}),
        )

    metadata = events[0]["metadata"]
    assert metadata.task_type == "market_calendar_importance"
    assert metadata.task_name == "财经日历重要性评分"
    assert metadata.source == "celery"


def test_industry_preview_staggers_midday_runs():
    industry = get_scheduled_task_definition("industry_strength_preview_cn")
    assert [(item.hour, item.minute) for item in industry.schedules] == [("10,14", "0"), ("11,13", "5"), ("14", "30")]
    assert industry.queue == "analysis"
    assert industry.allow_manual_run is False


def test_before_publish_skips_internal_qlib_child_without_changing_protocol():
    from unittest.mock import MagicMock, patch
    from finance_analysis.tasks.celery import app as app_module

    service = MagicMock()
    with patch.object(app_module, "get_task_lifecycle_service", return_value=service):
        app_module._create_pending_task_record(
            sender="qlib.daily.predict",
            headers={"id": "qlib-child", "_skip_task_record": True},
            body=([], {"protocol_version": 1, "market": "US"}, {}),
        )
    service.create_pending.assert_not_called()


def test_contract_daily_sync_runs_utc_0030_every_day():
    definition = get_scheduled_task_definition("contract_daily_sync")
    assert definition.queue == "ingestion"
    assert definition.allow_manual_run
    for day in (25, 28, 29):  # weekdays and weekend
        before = datetime(2026, 11, day, 0, 29, tzinfo=timezone.utc)
        assert definition.next_run_time(now=before) == before + timedelta(minutes=1)
    beat = build_beat_schedule()["contract_daily_sync"]
    assert beat["options"]["queue"] == "ingestion"
