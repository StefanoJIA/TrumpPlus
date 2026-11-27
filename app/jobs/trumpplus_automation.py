from __future__ import annotations

import argparse
import asyncio
from datetime import date as dt_date, datetime, timezone
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from dotenv import load_dotenv
from sqlalchemy import select

from app.db import SessionLocal
from app.jobs.daily_run_orchestrator import run_daily
from app.jobs.truth_monitor_job import run_truth_monitor_job
from app.models import Post
from app.notifier.telegram import send_message
from app.services.truth_review_automation import run_truth_source_auto_review


scheduler: AsyncIOScheduler | None = None


def configure_logging() -> None:
    Path("logs").mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter("%(asctime)s [trumpplus-auto] [%(levelname)s] %(message)s")
    handlers: list[logging.Handler] = [
        logging.StreamHandler(),
        RotatingFileHandler("logs/trumpplus_automation.log", mode="a", encoding="utf-8", maxBytes=8 * 1024 * 1024, backupCount=5),
    ]
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(os.getenv("LOG_LEVEL", "INFO"))
    for handler in handlers:
        handler.setFormatter(formatter)
        root.addHandler(handler)


async def collect_once() -> dict[str, Any]:
    workspace_id = os.getenv("DEFAULT_WORKSPACE_ID", "default")
    result = await run_truth_monitor_job(workspace_id)
    logging.info(
        "collect fetched=%s new=%s downloaded=%s injected=%s errors=%s",
        result.get("fetched", 0),
        result.get("new", 0),
        result.get("downloaded", 0),
        result.get("injected", 0),
        len(result.get("errors", [])),
    )
    if result.get("errors"):
        await send_message("TrumpPlus collect warning:\n" + "\n".join(str(item) for item in result["errors"][:5]))
    return result


async def cutoff_notice() -> None:
    await send_message("TrumpPlus 21:00 cutoff reached. Starting automated review/video window. Manual upload remains disabled.")


async def auto_review_once() -> dict[str, Any]:
    workspace_id = os.getenv("DEFAULT_WORKSPACE_ID", "default")
    report = await asyncio.to_thread(run_truth_source_auto_review, workspace_id=workspace_id)
    _write_json_report("auto_review_report.json", report)
    logging.info(
        "auto-review reviewed=%s approved=%s rejected=%s promoted=%s errors=%s",
        report.get("reviewed_count", 0),
        report.get("approved_count", 0),
        report.get("rejected_count", 0),
        report.get("promoted_count", 0),
        report.get("error_count", 0),
    )
    await send_message(
        "\n".join(
            [
                "TrumpPlus auto-review done",
                f"reviewed={report.get('reviewed_count', 0)} approved={report.get('approved_count', 0)} rejected={report.get('rejected_count', 0)}",
                f"promoted={report.get('promoted_count', 0)} already_promoted={report.get('already_promoted_count', 0)} errors={report.get('error_count', 0)}",
            ]
        )
    )
    return report


async def build_video_once() -> dict[str, Any]:
    mode = os.getenv("TRUMPPLUS_DAILY_RUN_MODE", "local-auto")
    os.environ.setdefault("RENDER_TTS_PROVIDER", os.getenv("TRUMPPLUS_TTS_PROVIDER", "edge_tts"))
    os.environ.setdefault("TRUMPPLUS_TTS_VOICE", os.getenv("TRUMPPLUS_TTS_VOICE", "neutral_zh_male"))
    os.environ.setdefault("TRUMPPLUS_TOPIC_DATE_FILTER", os.getenv("TRUMPPLUS_TOPIC_DATE_FILTER", "target_date"))
    if not os.getenv("TRUMPPLUS_TARGET_DATE", "").strip():
        latest_source_date = _latest_promoted_truth_source_date()
        if latest_source_date:
            os.environ["TRUMPPLUS_TARGET_DATE"] = latest_source_date
            logging.info("daily-video target date resolved from latest promoted Truth source: %s", latest_source_date)
    report = await asyncio.to_thread(
        run_daily,
        "today",
        mode,
        "",
        None,
        feed_mode="none",
    )
    _write_json_report("daily_video_report.json", report)
    logging.info(
        "daily-video episodes=%s/%s brief_id=%s video=%s package=%s blockers=%s",
        report.get("episode_count", 0),
        report.get("episode_target", 2),
        report.get("brief_id"),
        report.get("final_video_path"),
        report.get("platform_package_path"),
        len(report.get("blockers", [])),
    )
    await send_message(_daily_video_message(report))
    return report


async def final_review_notice() -> None:
    latest = _latest_daily_report()
    if not latest:
        await send_message(f"TrumpPlus {_configured_time_label('TRUMPPLUS_REVIEW_HOUR', 'TRUMPPLUS_REVIEW_MINUTE', '07', '45')} review reminder: no daily run report found yet.")
        return
    await send_message(
        _daily_video_message(
            latest,
            prefix=f"TrumpPlus {_configured_time_label('TRUMPPLUS_REVIEW_HOUR', 'TRUMPPLUS_REVIEW_MINUTE', '07', '45')} review reminder",
        )
    )


async def _run_safely(name: str, func: Any) -> None:
    try:
        result = await func()
        logging.debug("%s result=%s", name, result)
    except Exception as exc:  # noqa: BLE001
        logging.exception("%s failed", name)
        await send_message(f"TrumpPlus automation job failed: {name}\n{exc}")


async def main() -> None:
    load_dotenv()
    configure_logging()
    timezone_name = os.getenv("TRUMPPLUS_AUTOMATION_TIMEZONE", "Asia/Shanghai")
    tz = ZoneInfo(timezone_name)
    enabled = os.getenv("TRUMPPLUS_AUTOMATION_ENABLED", "true").strip().lower() == "true"
    if not enabled:
        logging.info("TRUMPPLUS_AUTOMATION_ENABLED=false; exiting")
        return

    global scheduler
    scheduler = AsyncIOScheduler(timezone=tz)
    scheduler.add_job(
        _run_safely,
        "cron",
        hour=int(os.getenv("TRUMPPLUS_COLLECT_HOUR", "7")),
        minute=int(os.getenv("TRUMPPLUS_COLLECT_MINUTE", "0")),
        args=["collect", collect_once],
        id="truth_collect",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(_run_safely, "cron", hour=int(os.getenv("TRUMPPLUS_CUTOFF_HOUR", "7")), minute=int(os.getenv("TRUMPPLUS_CUTOFF_MINUTE", "1")), args=["cutoff_notice", cutoff_notice], id="cutoff_notice", replace_existing=True)
    scheduler.add_job(_run_safely, "cron", hour=int(os.getenv("TRUMPPLUS_AUTO_REVIEW_HOUR", "7")), minute=int(os.getenv("TRUMPPLUS_AUTO_REVIEW_MINUTE", "5")), args=["auto_review", auto_review_once], id="auto_review", replace_existing=True, max_instances=1)
    scheduler.add_job(_run_safely, "cron", hour=int(os.getenv("TRUMPPLUS_VIDEO_HOUR", "7")), minute=int(os.getenv("TRUMPPLUS_VIDEO_MINUTE", "30")), args=["daily_video", build_video_once], id="daily_video", replace_existing=True, max_instances=1)
    scheduler.add_job(_run_safely, "cron", hour=int(os.getenv("TRUMPPLUS_REVIEW_HOUR", "7")), minute=int(os.getenv("TRUMPPLUS_REVIEW_MINUTE", "45")), args=["review_notice", final_review_notice], id="review_notice", replace_existing=True)
    scheduler.start()
    logging.info(
        "TrumpPlus automation started timezone=%s schedule=%s jobs=%s",
        timezone_name,
        _schedule_summary(),
        [job.id for job in scheduler.get_jobs()],
    )

    if os.getenv("TRUMPPLUS_RUN_COLLECT_ON_START", "false").strip().lower() == "true":
        await _run_safely("collect_on_start", collect_once)
    while True:
        await asyncio.sleep(3600)


async def run_once(kind: str) -> dict[str, Any]:
    """Run one foreground automation action for server smoke tests and manual recovery."""
    load_dotenv()
    configure_logging()
    if kind == "collect":
        return await collect_once()
    if kind == "review":
        return await auto_review_once()
    if kind == "video":
        return await build_video_once()
    if kind == "daily":
        collect = await collect_once()
        review = await auto_review_once()
        video = await build_video_once()
        await final_review_notice()
        return {"collect": collect, "review": review, "video": video, "manual_publish_only": True}
    raise ValueError(f"unknown run-once kind: {kind}")


def _write_json_report(filename: str, payload: dict[str, Any]) -> None:
    target_date = os.getenv("TRUMPPLUS_TARGET_DATE", "").strip() or datetime.now(
        ZoneInfo(os.getenv("TRUMPPLUS_SOURCE_TIMEZONE", "America/New_York"))
    ).date().isoformat()
    root = Path("exports/automation") / target_date
    root.mkdir(parents=True, exist_ok=True)
    (root / filename).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _latest_promoted_truth_source_date() -> str | None:
    source_timezone = ZoneInfo(os.getenv("TRUMPPLUS_SOURCE_TIMEZONE", "America/New_York"))
    db = SessionLocal()
    try:
        posts = db.scalars(select(Post).order_by(Post.published_at.desc().nullslast()).limit(50)).all()
        for post in posts:
            policy = post.source_policy or {}
            if policy.get("adapter_name") != "truth_fetcher":
                continue
            if policy.get("human_source_review_status") != "promoted":
                continue
            if post.published_at is None:
                continue
            published_at = post.published_at
            if published_at.tzinfo is None:
                published_at = published_at.replace(tzinfo=timezone.utc)
            return published_at.astimezone(source_timezone).date().isoformat()
    finally:
        db.close()
    return None


def _latest_daily_report() -> dict[str, Any] | None:
    target_date = os.getenv("TRUMPPLUS_TARGET_DATE", "").strip() or datetime.now(
        ZoneInfo(os.getenv("TRUMPPLUS_SOURCE_TIMEZONE", "America/New_York"))
    ).date().isoformat()
    path = Path("exports/daily_runs") / target_date / "daily_run_report.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _daily_video_message(report: dict[str, Any], prefix: str = "TrumpPlus daily video done") -> str:
    lines = [
        prefix,
        f"date={report.get('date')} episodes={report.get('episode_count', 0)}/{report.get('episode_target', 2)}",
        "manual_publish_only=True; upload API not called.",
    ]
    episodes = report.get("episodes") or []
    for episode in episodes:
        lines.extend(
            [
                f"EP{episode.get('episode_number')} brief_id={episode.get('brief_id')}",
                f"video={episode.get('final_video_path')}",
                f"package={episode.get('platform_package_path')}",
            ]
        )
    if not episodes:
        lines.extend(
            [
                f"video={report.get('final_video_path')}",
                f"package={report.get('platform_package_path')}",
            ]
        )
    if report.get("blockers"):
        lines.append("blockers=" + "; ".join(str(item) for item in report["blockers"][:5]))
    if report.get("warnings"):
        lines.append("warnings=" + "; ".join(str(item) for item in report["warnings"][:5]))
    return "\n".join(lines)


def _configured_time_label(hour_key: str, minute_key: str, default_hour: str, default_minute: str) -> str:
    hour = int(os.getenv(hour_key, default_hour))
    minute = int(os.getenv(minute_key, default_minute))
    timezone_name = os.getenv("TRUMPPLUS_AUTOMATION_TIMEZONE", "Asia/Shanghai")
    return f"{hour:02d}:{minute:02d} {timezone_name}"


def _schedule_summary() -> dict[str, str]:
    return {
        "collect": _configured_time_label("TRUMPPLUS_COLLECT_HOUR", "TRUMPPLUS_COLLECT_MINUTE", "07", "00"),
        "cutoff": _configured_time_label("TRUMPPLUS_CUTOFF_HOUR", "TRUMPPLUS_CUTOFF_MINUTE", "07", "01"),
        "auto_review": _configured_time_label("TRUMPPLUS_AUTO_REVIEW_HOUR", "TRUMPPLUS_AUTO_REVIEW_MINUTE", "07", "05"),
        "video": _configured_time_label("TRUMPPLUS_VIDEO_HOUR", "TRUMPPLUS_VIDEO_MINUTE", "07", "30"),
        "review_notice": _configured_time_label("TRUMPPLUS_REVIEW_HOUR", "TRUMPPLUS_REVIEW_MINUTE", "07", "45"),
    }


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="TrumpPlus daily automation scheduler")
    parser.add_argument("--run-once", choices=["collect", "review", "video", "daily"], help="Run one foreground automation action and exit.")
    parser.add_argument("--print-schedule", action="store_true", help="Print the resolved default schedule and exit.")
    return parser.parse_args()


if __name__ == "__main__":
    args = _parse_args()
    if args.print_schedule:
        load_dotenv()
        print(json.dumps({"timezone": os.getenv("TRUMPPLUS_AUTOMATION_TIMEZONE", "Asia/Shanghai"), "schedule": _schedule_summary()}, ensure_ascii=False, indent=2))
    elif args.run_once:
        print(json.dumps(asyncio.run(run_once(args.run_once)), ensure_ascii=False, indent=2))
    else:
        asyncio.run(main())
