from __future__ import annotations

from datetime import date as dt_date, datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import BriefScript, FinalVideo, PlatformPackage, Post, SourceReviewItem
from app.services.daily_run_index import DailyRunIndexService
from app.services.bilibili_publisher import BilibiliPublisher
from app.services.ops_dashboard import OpsDashboardService
from storage import db as truth_storage


RUN_KINDS = {"collect", "review", "video", "daily"}


class TrumpPlusPipelineService:
    """Status and foreground controls for the TrumpPlus daily automation pipeline."""

    def status(self, db: Session) -> dict[str, Any]:
        ops = OpsDashboardService()
        latest_daily = DailyRunIndexService().latest()
        latest_automation = self._latest_automation_reports()
        return {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "schedule": self.schedule_summary(),
            "pipeline": [
                {
                    "key": "collect",
                    "label": "每日内容自动化提取与存储",
                    "description": "从已配置公开来源抓取最新帖文，下载可用媒体，写入本地 truth_posts SQLite，并注入 source review queue。",
                    "status": self._collect_status(),
                },
                {
                    "key": "review",
                    "label": "内容审核",
                    "description": "只在 local/test 中自动处理 truth_fetcher 队列：排除 mock/空文本，真实非空内容进入 approved/promoted。",
                    "status": self._review_status(db),
                },
                {
                    "key": "video",
                    "label": "生成视频",
                    "description": "选择当天 promoted 内容，生成 brief、证据包、渲染包、final_video.mp4 和平台发布包。",
                    "status": self._video_status(db, latest_daily),
                },
                {
                    "key": "manual_publish",
                    "label": "人工发布确认",
                    "description": "每日自动化只生成平台包；B站上传使用独立管理员接口，完整 QA 通过并明确确认后才执行。",
                    "status": {
                        "manual_publish_only": True,
                        "platform_publish_api_called": False,
                        "bilibili_publish": BilibiliPublisher().capability(),
                    },
                },
            ],
            "summary": ops.summary(db),
            "queues": ops.queue_status(db),
            "latest_daily_run": latest_daily,
            "latest_automation_reports": latest_automation,
            "artifact_links": self._artifact_links(latest_daily),
            "compliance_boundaries": {
                "manual_publish_only": True,
                "platform_publish_api_called": False,
                "truth_social_direct_scraper_used_by_daily_run": False,
                "no_voice_impersonation": True,
                "no_lip_sync": True,
                "no_fake_truth_social_screenshot": True,
            },
        }

    def run_once(self, kind: str) -> dict[str, Any]:
        if kind not in RUN_KINDS:
            raise ValueError(f"Unsupported pipeline action: {kind}")
        started_at = datetime.now(timezone.utc)
        completed = subprocess.run(
            [sys.executable, "-m", "app.jobs.trumpplus_automation", "--run-once", kind],
            text=True,
            capture_output=True,
            timeout=self._timeout_for(kind),
            check=False,
        )
        finished_at = datetime.now(timezone.utc)
        parsed = self._parse_last_json(completed.stdout)
        summarized = self._summarize_run_result(kind, parsed)
        return {
            "kind": kind,
            "status": "ok" if completed.returncode == 0 else "failed",
            "returncode": completed.returncode,
            "started_at": started_at.isoformat(),
            "finished_at": finished_at.isoformat(),
            "duration_seconds": round((finished_at - started_at).total_seconds(), 3),
            "summary": summarized,
            "result": parsed if self._is_small(parsed) else summarized,
            "stdout_tail": completed.stdout[-6000:],
            "stderr_tail": completed.stderr[-6000:],
            "manual_publish_only": True,
            "platform_publish_api_called": False,
        }

    def schedule_summary(self) -> dict[str, str]:
        return {
            "timezone": os.getenv("TRUMPPLUS_AUTOMATION_TIMEZONE", "Asia/Shanghai"),
            "collect": self._time_label("TRUMPPLUS_COLLECT_HOUR", "TRUMPPLUS_COLLECT_MINUTE", "07", "00"),
            "cutoff": self._time_label("TRUMPPLUS_CUTOFF_HOUR", "TRUMPPLUS_CUTOFF_MINUTE", "07", "01"),
            "auto_review": self._time_label("TRUMPPLUS_AUTO_REVIEW_HOUR", "TRUMPPLUS_AUTO_REVIEW_MINUTE", "07", "05"),
            "video": self._time_label("TRUMPPLUS_VIDEO_HOUR", "TRUMPPLUS_VIDEO_MINUTE", "07", "30"),
            "review_notice": self._time_label("TRUMPPLUS_REVIEW_HOUR", "TRUMPPLUS_REVIEW_MINUTE", "07", "45"),
        }

    def _collect_status(self) -> dict[str, Any]:
        db_path = truth_storage.DB_PATH
        total = injected = uninjected = 0
        latest_created_at = None
        exists = db_path.exists()
        if exists:
            try:
                connection = sqlite3.connect(db_path)
                try:
                    total = int(connection.execute("SELECT COUNT(*) FROM truth_posts").fetchone()[0])
                    injected = int(connection.execute("SELECT COUNT(*) FROM truth_posts WHERE injected = 1").fetchone()[0])
                    uninjected = int(connection.execute("SELECT COUNT(*) FROM truth_posts WHERE injected = 0").fetchone()[0])
                    latest_created_at = connection.execute("SELECT MAX(created_at) FROM truth_posts").fetchone()[0]
                finally:
                    connection.close()
            except sqlite3.Error:
                exists = False
        return {
            "truth_storage_db": str(db_path),
            "db_exists": exists,
            "truth_posts_total": total,
            "truth_posts_injected": injected,
            "truth_posts_uninjected": uninjected,
            "latest_truth_created_at": latest_created_at,
        }

    def _review_status(self, db: Session) -> dict[str, Any]:
        rows = list(db.scalars(select(SourceReviewItem).where(SourceReviewItem.adapter_name == "truth_fetcher")).all())
        return {
            "truth_fetcher_total": len(rows),
            "pending": sum(1 for item in rows if item.human_status == "pending"),
            "approved": sum(1 for item in rows if item.human_status == "approved"),
            "rejected": sum(1 for item in rows if item.human_status == "rejected"),
            "promoted_posts": len(
                [
                    post
                    for post in db.scalars(select(Post)).all()
                    if (post.source_policy or {}).get("adapter_name") == "truth_fetcher"
                    or (post.source_policy or {}).get("human_source_review_status") == "promoted"
                ]
            ),
        }

    def _video_status(self, db: Session, latest_daily: dict[str, Any] | None) -> dict[str, Any]:
        latest_video = db.scalars(select(FinalVideo).order_by(FinalVideo.id.desc())).first()
        latest_package = db.scalars(select(PlatformPackage).order_by(PlatformPackage.id.desc())).first()
        latest_brief = db.scalars(select(BriefScript).order_by(BriefScript.id.desc())).first()
        return {
            "latest_brief_id": latest_brief.id if latest_brief else None,
            "latest_brief_status": latest_brief.status if latest_brief else None,
            "latest_final_video_path": latest_video.video_path if latest_video else None,
            "latest_final_video_exists": bool(latest_video and latest_video.video_path and Path(latest_video.video_path).exists()),
            "latest_platform_package_path": latest_package.package_path if latest_package else None,
            "latest_platform_package_exists": bool(latest_package and latest_package.package_path and Path(latest_package.package_path).exists()),
            "latest_daily_brief_id": (latest_daily or {}).get("brief_id"),
            "latest_daily_video_path": (latest_daily or {}).get("final_video_path"),
            "latest_daily_video_exists": (latest_daily or {}).get("final_video_exists") is True,
        }

    def _latest_automation_reports(self) -> dict[str, Any]:
        root = Path("exports/automation") / dt_date.today().isoformat()
        reports = {}
        for filename in ["auto_review_report.json", "daily_video_report.json"]:
            path = root / filename
            if path.exists():
                try:
                    reports[filename] = json.loads(path.read_text(encoding="utf-8"))
                except json.JSONDecodeError:
                    reports[filename] = {"path": str(path), "error": "invalid_json"}
        return reports

    def _artifact_links(self, latest_daily: dict[str, Any] | None) -> dict[str, Any]:
        if not latest_daily:
            return {}
        brief_id = latest_daily.get("brief_id")
        links = {
            "daily_run_report": latest_daily.get("report_path"),
            "daily_run_markdown": latest_daily.get("markdown_path"),
            "final_video_path": latest_daily.get("final_video_path"),
            "platform_package_path": latest_daily.get("platform_package_path"),
        }
        if brief_id:
            links.update(
                {
                    "brief_json": f"/briefs/{brief_id}",
                    "production_console": f"/editorial/briefs/{brief_id}/production-console",
                    "final_video_download": f"/briefs/{brief_id}/final-video/download",
                    "platform_package_download": f"/briefs/{brief_id}/platform-package/download",
                }
            )
        return links

    def _summarize_run_result(self, kind: str, payload: Any) -> dict[str, Any]:
        if not isinstance(payload, dict):
            return {"kind": kind, "parsed_json": False}
        if kind == "collect":
            return {key: payload.get(key) for key in ["fetched", "new", "downloaded", "injected", "errors"]}
        if kind == "review":
            return {
                key: payload.get(key)
                for key in ["reviewed_count", "approved_count", "rejected_count", "promoted_count", "already_promoted_count", "error_count"]
            }
        if kind == "video":
            return {key: payload.get(key) for key in ["date", "brief_id", "final_video_path", "platform_package_path", "blockers", "warnings"]}
        if kind == "daily":
            return {
                "collect": self._summarize_run_result("collect", payload.get("collect")),
                "review": self._summarize_run_result("review", payload.get("review")),
                "video": self._summarize_run_result("video", payload.get("video")),
            }
        return payload

    def _parse_last_json(self, output: str) -> Any:
        text = output.strip()
        if not text:
            return None
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            start = text.rfind("\n{")
            if start >= 0:
                try:
                    return json.loads(text[start + 1 :])
                except json.JSONDecodeError:
                    return None
        return None

    def _time_label(self, hour_key: str, minute_key: str, default_hour: str, default_minute: str) -> str:
        hour = int(os.getenv(hour_key, default_hour))
        minute = int(os.getenv(minute_key, default_minute))
        return f"{hour:02d}:{minute:02d} {os.getenv('TRUMPPLUS_AUTOMATION_TIMEZONE', 'Asia/Shanghai')}"

    def _timeout_for(self, kind: str) -> int:
        return {"collect": 180, "review": 180, "video": 900, "daily": 1200}[kind]

    def _is_small(self, payload: Any) -> bool:
        try:
            return len(json.dumps(payload, ensure_ascii=False)) < 12000
        except TypeError:
            return True
