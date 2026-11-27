from __future__ import annotations

import argparse
from datetime import date as dt_date, datetime, timezone
import json
import os
from pathlib import Path
import sys
from typing import Any
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from app.core.environment import security_health
from app.main import app
from app.services.auto_topic_selector import AutoTopicSelector
from app.services.daily_run_index import DailyRunIndexService
from app.services.feed_readiness_validator import FeedReadinessValidator
from app.services.social_media_asset_catalog import SocialMediaAssetCatalog
from app.services.script_readability_qa import ScriptReadabilityQA
from app.services.video_template_config import load_video_template_config


ROLES = {
    "editor": {"X-User-Name": "DailyRunEditor", "X-User-Role": "editor"},
    "reviewer": {"X-User-Name": "DailyRunReviewer", "X-User-Role": "reviewer"},
    "producer": {"X-User-Name": "DailyRunProducer", "X-User-Role": "producer"},
    "admin": {"X-User-Name": "DailyRunAdmin", "X-User-Role": "admin"},
    "viewer": {"X-User-Name": "DailyRunViewer", "X-User-Role": "viewer"},
}


def main() -> None:
    parser = argparse.ArgumentParser(description="Daily Truth Brief near-automated daily run")
    parser.add_argument("--date", default="today")
    parser.add_argument("--mode", choices=["dry-run", "local-auto"], default="dry-run")
    parser.add_argument("--feed-mode", choices=["json", "remote", "none"], default="json")
    parser.add_argument("--feed", default="data/feeds/daily_truth_feed.json")
    parser.add_argument("--output-dir", default=None)
    parser.add_argument("--check-feed-readiness", action="store_true")
    args = parser.parse_args()
    if args.check_feed_readiness:
        if args.feed_mode != "remote":
            raise SystemExit("--check-feed-readiness requires --feed-mode remote")
        target_date = dt_date.today().isoformat() if args.date == "today" else args.date
        report = FeedReadinessValidator().validate_remote_feed_config(args.feed, target_date=target_date)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return
    report = run_daily(args.date, args.mode, args.feed, args.output_dir, feed_mode=args.feed_mode)
    print(json.dumps(report, ensure_ascii=False, indent=2))


def run_daily(
    run_date: str = "today",
    mode: str = "dry-run",
    feed_path: str = "data/feeds/daily_truth_feed.json",
    output_dir: str | None = None,
    *,
    feed_mode: str = "json",
) -> dict[str, Any]:
    source_timezone = ZoneInfo(os.getenv("TRUMPPLUS_SOURCE_TIMEZONE", "America/New_York"))
    configured_target_date = os.getenv("TRUMPPLUS_TARGET_DATE", "").strip()
    resolved_date = (
        configured_target_date or datetime.now(source_timezone).date().isoformat()
        if run_date == "today"
        else run_date
    )
    os.environ["TRUMPPLUS_TARGET_DATE"] = resolved_date
    if not os.getenv("TRUMPPLUS_TOPIC_DATE_FILTER", "").strip():
        os.environ["TRUMPPLUS_TOPIC_DATE_FILTER"] = "target_date"
    security = security_health()
    if mode == "local-auto" and security["app_env"] not in {"local", "test"}:
        raise SystemExit("local-auto mode is only allowed in APP_ENV local/test")
    if mode == "local-auto" and security.get("platform_publish_api_enabled"):
        raise SystemExit("Unsafe configuration: platform publish API must remain disabled")

    _setup_sqlite_memory_if_needed()
    client = TestClient(app)
    steps: list[dict[str, Any]] = []

    def request(name: str, method: str, path: str, role: str, body: dict | None = None, allow_error: bool = False) -> dict[str, Any]:
        response = client.request(method, path, json=body, headers={**ROLES[role], "X-Request-ID": f"daily-run-{name}-{int(datetime.now().timestamp() * 1000)}"})
        payload = response.json() if response.content else {}
        steps.append({"name": name, "method": method, "path": path, "role": role, "status_code": response.status_code, "request_id": response.headers.get("X-Request-ID")})
        if response.status_code >= 400 and not allow_error:
            raise SystemExit(json.dumps({"failed_step": name, "status_code": response.status_code, "payload": payload, "steps": steps}, ensure_ascii=False, indent=2))
        return payload

    feed_readiness = None
    if feed_mode == "none":
        ingest = {
            "created_count": 0,
            "skipped_count": 0,
            "items": [],
            "skipped_items": [],
            "filter_report": {"feed_mode": "none", "note": "Using existing promoted posts only."},
        }
    elif feed_mode == "remote":
        feed_readiness = FeedReadinessValidator().validate_remote_feed_config(feed_path, target_date=resolved_date)
        if feed_readiness.get("status") == "blocked":
            report = {
                "date": resolved_date,
                "mode": mode,
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "feed_path": feed_path,
                "feed_mode": feed_mode,
                "feed_readiness": feed_readiness,
                "feed_item_count": 0,
                "created_source_count": 0,
                "skipped_source_count": 0,
                "accepted_source_count": 0,
                "rejected_source_count": 0,
                "blocked_source_count": 0,
                "selected_topic": None,
                "brief_id": None,
                "evidence_coverage": [],
                "fact_check_quality_gate_status": None,
                "final_video_path": None,
                "platform_package_path": None,
                "manual_actions_required": ["Fix blocked remote feed readiness issues before source intake."],
                "manual_actions_snapshot": {},
                "final_packages_needing_human_publish_decision": [],
                "publish_readiness": "blocked",
                "blockers": feed_readiness.get("blocking_errors", []),
                "warnings": feed_readiness.get("warnings", []),
                "steps": steps,
                "manual_publish_only": True,
                "platform_publish_api_called": False,
                "truth_social_direct_scraper_used": False,
            }
            _write_report(report, output_dir)
            return report
        ingest = request("remote_feed_ingest", "POST", "/sources/ingest/remote-feed", "editor", {"config_path": feed_path, "run_date": resolved_date})
    else:
        ingest = request("daily_feed_ingest", "POST", "/sources/ingest/daily-feed-json", "editor", {"path": feed_path})
    source_items = list(ingest.get("items", []))
    if mode == "local-auto":
        source_items.extend(
            item
            for item in ingest.get("skipped_items", [])
            if item.get("human_status") in {"pending", "approved"}
        )
    promoted = []
    evidence_ids = []
    selected_topic = None
    brief = None
    gate = {}
    final_video = None
    platform_package = None
    subtitle_audio_sync = None
    episodes: list[dict[str, Any]] = []
    rejected_episode_candidates: list[dict[str, Any]] = []
    topic_media_coverage: list[dict[str, Any]] = []
    episode_target = max(1, int(os.getenv("TRUMPPLUS_EPISODES_PER_DAY", "1")))
    template_config = load_video_template_config()
    minimum_duration_seconds = float(template_config.get("minimum_duration_seconds", 120))
    maximum_duration_seconds = float(template_config.get("maximum_duration_seconds", 180))
    minimum_source_media = int(template_config.get("source_media_minimum", 3))
    manual_actions_required = []
    blockers = []
    warnings = []

    if mode == "dry-run":
        manual_actions_required.append("Review pending daily feed sources in /sources/review-page or /sources/review-queue.")
    else:
        run_post_ids: set[int] = set()
        for item in source_items:
            request("source_approve", "POST", f"/sources/review-queue/{item['id']}/approve", "reviewer", {"reviewer_name": "DailyRunReviewer", "reviewer_note": "local-auto source review for local/test daily run"})
            promoted_item = request(
                "source_promote_to_post_and_evidence",
                "POST",
                f"/sources/review-queue/{item['id']}/promote-to-post-and-evidence",
                "reviewer",
                {"reviewer_name": "DailyRunReviewer", "reviewer_note": "local-auto promote source to post and evidence"},
            )
            promoted.append(promoted_item)
            evidence_ids.append(promoted_item["evidence_item"]["id"])
            post_id = (promoted_item.get("post") or {}).get("id")
            if post_id is not None:
                run_post_ids.add(int(post_id))

        topics_payload = request("topics_generate", "POST", "/editorial/topics/generate", "editor", {})
        topics = topics_payload.get("topics", [])
        if feed_mode != "none" and run_post_ids:
            topics = [
                topic
                for topic in topics
                if run_post_ids & {int(post_id) for post_id in (topic.get("selected_post_ids") or [])}
            ]
        enforce_media_gate = feed_mode == "none"
        topic_media_coverage = _topic_media_coverage(topics) if enforce_media_gate else [
            {
                "topic_id": topic.get("id"),
                "title": topic.get("title"),
                "selected_post_ids": topic.get("selected_post_ids") or [],
                "sources": [],
                "passed": True,
                "status": "not_applicable_for_non_truth_fixture_feed",
            }
            for topic in topics
        ]
        eligible_topic_ids = {
            int(item["topic_id"])
            for item in topic_media_coverage
            if item["passed"] or not enforce_media_gate
        }
        topic_decision = AutoTopicSelector().select_many(
            topics,
            limit=episode_target,
            eligible_topic_ids=eligible_topic_ids,
        )
        ranked_topics = topic_decision.get("ranked_topics") or topic_decision.get("selected_topics") or []
        for candidate_number, candidate in enumerate(ranked_topics, start=1):
            if len(episodes) >= episode_target:
                break
            selected_topic = candidate
            topic_id = candidate["id"]
            prefix = f"episode_{len(episodes) + 1}_candidate_{candidate_number}"
            request(f"{prefix}_topic_select", "POST", f"/editorial/topics/{topic_id}/select", "editor", {"reviewer_name": "DailyRunEditor", "reviewer_note": "local-auto selected media-rich topic"})
            request(f"{prefix}_topic_schedule", "POST", "/editorial/calendar/schedule", "editor", {"topic_id": topic_id, "reviewer_name": "DailyRunEditor", "reviewer_note": "local-auto daily schedule"})
            candidate_brief = request(f"{prefix}_start_production", "POST", f"/editorial/topics/{topic_id}/start-production", "editor", {"reviewer_name": "DailyRunEditor", "reviewer_note": "local-auto start production"})
            evidence_ids.extend(_existing_evidence_ids_for_posts(candidate.get("selected_post_ids") or []))
            suggestions = request(f"{prefix}_evidence_link_suggestions", "GET", f"/briefs/{candidate_brief['id']}/evidence-link-suggestions", "viewer")
            linked_count = 0
            for suggestion in suggestions.get("suggestions", []):
                if suggestion.get("requires_manual_confirmation"):
                    warnings.append(f"Candidate brief {candidate_brief['id']} high-risk claim {suggestion.get('claim_id')} requires manual evidence confirmation.")
                    continue
                if suggestion.get("evidence_item_id") not in evidence_ids:
                    continue
                request(
                    f"{prefix}_claim_evidence_link_{linked_count + 1}",
                    "POST",
                    f"/claims/{suggestion['claim_id']}/evidence-links",
                    "editor",
                    {
                        "evidence_item_id": suggestion["evidence_item_id"],
                        "support_type": suggestion["support_type"],
                        "confidence": suggestion["confidence"],
                        "note": "local-auto daily run evidence suggestion",
                    },
                )
                linked_count += 1
            request(f"{prefix}_evidence_pack", "POST", f"/briefs/{candidate_brief['id']}/evidence-pack/generate", "reviewer", {})
            refreshed = request(f"{prefix}_brief_after_evidence", "GET", f"/briefs/{candidate_brief['id']}", "viewer")
            candidate_gate = refreshed.get("fact_check_quality_gate") or {}
            if candidate_gate.get("status") == "blocked":
                rejected_episode_candidates.append(
                    {"topic_id": topic_id, "brief_id": candidate_brief["id"], "reason": "fact_check_quality_gate_blocked"}
                )
                warnings.append(f"Candidate brief {candidate_brief['id']} was skipped because FactCheckQualityGate blocked it.")
                continue
            approved = request(f"{prefix}_brief_approve", "POST", f"/briefs/{candidate_brief['id']}/approve", "reviewer", {"reviewer_name": "DailyRunReviewer", "reviewer_note": "local-auto approve after gate passed"})
            render_package = request(f"{prefix}_render_package", "POST", f"/briefs/{candidate_brief['id']}/render-package", "producer", {})
            candidate_final_video = request(f"{prefix}_final_video", "POST", f"/briefs/{candidate_brief['id']}/final-video", "producer", {})
            render_report = candidate_final_video.get("render_report") or {}
            candidate_sync = render_report.get("subtitle_audio_sync") or {}
            source_media_gate = render_report.get("source_media_gate") or {}
            candidate_errors = []
            narration_path = (render_report.get("files") or {}).get("narration")
            narration_text = ""
            if narration_path and Path(narration_path).exists():
                narration_text = Path(narration_path).read_text(encoding="utf-8")
            script_quality = ScriptReadabilityQA().review(
                narration_text,
                refreshed.get("fact_checks") or [],
                target_min=int(minimum_duration_seconds),
                target_max=int(maximum_duration_seconds),
            )
            duration_seconds = float(render_report.get("duration_seconds") or 0)
            if enforce_media_gate and not minimum_duration_seconds <= duration_seconds <= maximum_duration_seconds:
                candidate_errors.append(
                    f"duration_outside_{minimum_duration_seconds:.0f}_{maximum_duration_seconds:.0f}:{duration_seconds:.3f}"
                )
            if enforce_media_gate and candidate_sync.get("status") != "passed":
                candidate_errors.append("subtitle_audio_sync_not_passed")
            if enforce_media_gate and source_media_gate.get("status") != "passed":
                candidate_errors.append("source_media_gate_not_passed")
            if script_quality.get("qa_status") == "blocked":
                candidate_errors.extend(
                    f"script_quality:{item}" for item in (script_quality.get("blocking_errors") or ["blocked"])
                )
            coverage = render_report.get("story_visual_coverage") or {}
            if enforce_media_gate and any(int(item.get("real_source_media_count") or 0) < minimum_source_media for item in coverage.values()):
                candidate_errors.append(f"story_visual_coverage_below_{minimum_source_media}_original_assets")
            if candidate_errors:
                rejected_episode_candidates.append(
                    {"topic_id": topic_id, "brief_id": candidate_brief["id"], "reason": ";".join(candidate_errors)}
                )
                warnings.append(f"Candidate brief {candidate_brief['id']} failed render QA: {'; '.join(candidate_errors)}")
                continue
            candidate_package = request(f"{prefix}_platform_package", "POST", f"/briefs/{candidate_brief['id']}/platform-package", "producer", {})
            if candidate_package.get("status") != "generated":
                rejected_episode_candidates.append(
                    {"topic_id": topic_id, "brief_id": candidate_brief["id"], "reason": "platform_package_qa_blocked"}
                )
                warnings.append(f"Candidate brief {candidate_brief['id']} failed platform package QA.")
                continue
            episode = {
                "episode_number": len(episodes) + 1,
                "topic": candidate,
                "brief_id": approved.get("id"),
                "evidence_coverage": candidate_gate.get("claim_coverage", []),
                "fact_check_quality_gate_status": candidate_gate.get("status"),
                "render_package_path": render_package.get("output_dir"),
                "final_video_path": candidate_final_video.get("video_path"),
                "platform_package_path": candidate_package.get("package_path"),
                "cover_path": (candidate_package.get("cover_assets") or {}).get("cover.png"),
                "duration_seconds": render_report.get("duration_seconds"),
                "subtitle_audio_sync": candidate_sync,
                "source_media_gate": source_media_gate,
                "story_visual_coverage": coverage,
                "render_report": render_report,
                "script_quality": script_quality,
                "publish_readiness": "manual_review_required",
            }
            episodes.append(episode)
            brief = approved
            gate = candidate_gate
            final_video = candidate_final_video
            platform_package = candidate_package
            subtitle_audio_sync = candidate_sync
            if linked_count == 0:
                warnings.append(f"Candidate brief {candidate_brief['id']} created no automatic evidence links.")
        if len(episodes) < episode_target:
            blockers.append(f"Daily output requires {episode_target} distinct publish-ready episodes; generated {len(episodes)}.")
        if episodes:
            manual_actions_required.append(
                f"Review daily platform package(s) ({len(episodes)}/{episode_target} ready) and make human publish decisions; no platform API was called."
            )

    manual_actions = request("manual_actions", "GET", f"/daily-runs/{resolved_date}/manual-actions", "viewer", allow_error=True)
    report = {
        "date": resolved_date,
        "mode": mode,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "feed_path": feed_path,
        "feed_mode": feed_mode,
        "feed_readiness": feed_readiness,
        "feed_filter_report": ingest.get("filter_report"),
        "feed_item_count": int(ingest.get("created_count", 0)) + int(ingest.get("skipped_count", 0)),
        "created_source_count": ingest.get("created_count", 0),
        "skipped_source_count": ingest.get("skipped_count", 0),
        "accepted_source_count": len(promoted),
        "rejected_source_count": 0,
        "blocked_source_count": 0,
        "selected_topic": selected_topic,
        "selected_topics": [episode["topic"] for episode in episodes],
        "episode_target": episode_target,
        "episode_count": len(episodes),
        "episodes": episodes,
        "topic_media_coverage": topic_media_coverage,
        "rejected_episode_candidates": rejected_episode_candidates,
        "brief_id": brief.get("id") if isinstance(brief, dict) else None,
        "evidence_coverage": gate.get("claim_coverage", []),
        "fact_check_quality_gate_status": gate.get("status"),
        "final_video_path": final_video.get("video_path") if final_video else None,
        "platform_package_path": platform_package.get("package_path") if platform_package else None,
        "cover_path": (platform_package.get("cover_assets") or {}).get("cover.png") if platform_package else None,
        "subtitle_audio_sync": subtitle_audio_sync,
        "manual_actions_required": manual_actions_required,
        "manual_actions_snapshot": manual_actions if isinstance(manual_actions, dict) else {},
        "final_packages_needing_human_publish_decision": [episode["platform_package_path"] for episode in episodes],
        "publish_readiness": "manual_review_required" if len(episodes) == episode_target and not blockers else "not_ready",
        "blockers": [item for item in blockers if item],
        "warnings": warnings,
        "steps": steps,
        "manual_publish_only": True,
        "platform_publish_api_called": False,
        "truth_social_direct_scraper_used": False,
    }
    _write_report(report, output_dir)
    return report


def _write_report(report: dict[str, Any], output_dir: str | None) -> None:
    root = Path(output_dir) if output_dir else Path("exports/daily_runs") / report["date"]
    root.mkdir(parents=True, exist_ok=True)
    (root / "daily_run_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    (root / "DAILY_RUN_REPORT.md").write_text(_markdown(report), encoding="utf-8")
    if output_dir is None:
        DailyRunIndexService().write_index()


def _existing_evidence_ids_for_posts(post_ids: list[int]) -> list[int]:
    if not post_ids:
        return []
    from sqlalchemy import select

    from app.db import SessionLocal
    from app.models import EvidenceItem

    db = SessionLocal()
    try:
        return list(
            db.scalars(
                select(EvidenceItem.id).where(
                    EvidenceItem.post_id.in_(post_ids),
                    EvidenceItem.human_status == "approved",
                )
            ).all()
        )
    except Exception:  # noqa: BLE001 - optional local-auto enhancement; keep base flow working.
        return []
    finally:
        db.close()


def _topic_media_coverage(topics: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from sqlalchemy import select

    from app.db import SessionLocal
    from app.models import Post

    catalog = SocialMediaAssetCatalog()
    template_config = load_video_template_config()
    minimum = int(template_config.get("source_media_minimum", 3))
    maximum = int(template_config.get("source_media_maximum", 4))
    db = SessionLocal()
    try:
        reports = []
        for topic in topics:
            post_ids = [int(post_id) for post_id in (topic.get("selected_post_ids") or [])]
            posts = list(db.scalars(select(Post).where(Post.id.in_(post_ids))).all()) if post_ids else []
            urls_by_id = {post.id: post.source_url for post in posts}
            source_urls = [urls_by_id[post_id] for post_id in post_ids if post_id in urls_by_id]
            coverage = catalog.coverage_for_sources(source_urls, minimum=minimum, maximum=maximum)
            reports.append(
                {
                    "topic_id": topic.get("id"),
                    "title": topic.get("title"),
                    "selected_post_ids": post_ids,
                    **coverage,
                }
            )
        return reports
    finally:
        db.close()


def _markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Daily Run Report",
        "",
        f"Date: {report['date']}",
        f"Mode: {report['mode']}",
        f"Feed mode: {report.get('feed_mode')}",
        f"Feed readiness: {(report.get('feed_readiness') or {}).get('status')}",
        f"Feed items: {report['feed_item_count']}",
        f"Selected topic: {(report.get('selected_topic') or {}).get('title')}",
        f"FactCheckQualityGate: {report.get('fact_check_quality_gate_status')}",
        f"Final video: {report.get('final_video_path')}",
        f"Platform package: {report.get('platform_package_path')}",
        "",
        "## Manual Actions Required",
    ]
    lines.extend([f"- {item}" for item in report.get("manual_actions_required", [])] or ["- Review queue for pending items."])
    lines.extend(["", "## Blockers"])
    lines.extend([f"- {item}" for item in report.get("blockers", [])] or ["- None recorded."])
    lines.extend(["", "## Warnings"])
    lines.extend([f"- {item}" for item in report.get("warnings", [])] or ["- None recorded."])
    lines.extend(["", "Manual publish only. No platform publishing API was called. No Truth Social direct scraper was used."])
    return "\n".join(lines) + "\n"


def _setup_sqlite_memory_if_needed() -> None:
    if os.getenv("DATABASE_URL") != "sqlite+pysqlite:///:memory:":
        return
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session, sessionmaker
    from sqlalchemy.pool import StaticPool

    from app.db import get_db
    from app.models import Base

    engine = create_engine("sqlite+pysqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    TestingSessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    Base.metadata.create_all(bind=engine)

    def override_get_db():
        db: Session = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db


if __name__ == "__main__":
    main()
