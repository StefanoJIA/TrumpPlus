from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timezone
import json
import os
import re
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Claim, EditorialTopic, EvidencePack, Post
from app.services.truth_content_filter import is_pure_repost


class TopicSelector:
    risk_terms = {
        "accuse",
        "accusation",
        "fraud",
        "illegal",
        "crime",
        "criminal",
        "lawsuit",
        "corrupt",
        "指控",
        "违法",
        "犯罪",
        "腐败",
    }
    daily_digest_exclusion_terms = {
        "so cool",
    }

    def generate_topics(
        self,
        db: Session,
        *,
        topic_date: date | None = None,
        output_dir: Path | None = None,
        workspace_id: int | None = None,
    ) -> dict[str, Any]:
        configured_target = os.getenv("TRUMPPLUS_TARGET_DATE", "").strip()
        source_timezone = ZoneInfo(os.getenv("TRUMPPLUS_SOURCE_TIMEZONE", "America/New_York"))
        target_date = topic_date or (date.fromisoformat(configured_target) if configured_target else datetime.now(source_timezone).date())
        posts = [
            post
            for post in db.scalars(select(Post).order_by(Post.published_at.desc())).all()
            if post.source_policy.get("human_source_review_status") == "promoted"
            and (workspace_id is None or post.workspace_id == workspace_id)
            and not self._is_legacy_pure_truth_repost(post)
        ]
        if os.getenv("TRUMPPLUS_TOPIC_DATE_FILTER", "").strip().lower() in {"1", "true", "target_date", "daily"}:
            posts = [post for post in posts if self._matches_target_date(post, target_date)]
        groups = self._group_posts(posts)
        created_topics: list[EditorialTopic] = []
        recommendations = []
        digest_posts = self._daily_digest_posts(posts)
        if digest_posts:
            topic = self._build_topic(db, target_date, "trumpplus daily digest", digest_posts, workspace_id=workspace_id)
            db.add(topic)
            db.flush()
            created_topics.append(topic)
            recommendations.append(self.topic_payload(topic))
        for key, group_posts in groups.items():
            topic = self._build_topic(db, target_date, key, group_posts, workspace_id=workspace_id)
            db.add(topic)
            db.flush()
            created_topics.append(topic)
            recommendations.append(self.topic_payload(topic))
        report = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "date": target_date.isoformat(),
            "input_promoted_posts": len(posts),
            "topic_date_filter": os.getenv("TRUMPPLUS_TOPIC_DATE_FILTER", "").strip() or None,
            "topic_count": len(created_topics),
            "auto_selected": False,
            "automatic_brief_generation": False,
            "recommendations": recommendations,
            "blocking_reasons": [
                {
                    "topic_id": item["id"],
                    "status": item["status"],
                    "reasons": item["rationale"].get("blocking_reasons", []),
                }
                for item in recommendations
                if item["status"] == "needs_more_evidence"
            ],
        }
        report_path = self._write_report(report, output_dir)
        return {"topics": created_topics, "report": report, "report_path": str(report_path)}

    def _is_legacy_pure_truth_repost(self, post: Post) -> bool:
        if (post.source_policy or {}).get("adapter_name") != "truth_fetcher":
            return False
        text = max([(post.summary or ""), (post.short_excerpt or "")], key=len)
        return is_pure_repost(text)

    def _published_date(self, post: Post) -> date | None:
        published_at = post.published_at
        if published_at is None:
            return None
        if published_at.tzinfo is None:
            published_at = published_at.replace(tzinfo=timezone.utc)
        source_timezone = ZoneInfo(os.getenv("TRUMPPLUS_SOURCE_TIMEZONE", "America/New_York"))
        return published_at.astimezone(source_timezone).date()

    def _matches_target_date(self, post: Post, target_date: date) -> bool:
        """Match daily source windows across source, UTC, and automation timezones.

        Chinese morning publishing often uses the latest US evening posts. Those
        posts can be previous-day in America/New_York while already "today" in
        UTC or Asia/Shanghai, so strict source-timezone filtering can empty a
        real daily run.
        """
        published_at = post.published_at
        if published_at is None:
            return False
        if published_at.tzinfo is None:
            published_at = published_at.replace(tzinfo=timezone.utc)
        timezones = {
            timezone.utc,
            ZoneInfo(os.getenv("TRUMPPLUS_SOURCE_TIMEZONE", "America/New_York")),
            ZoneInfo(os.getenv("TRUMPPLUS_AUTOMATION_TIMEZONE", "Asia/Shanghai")),
        }
        return any(published_at.astimezone(tz).date() == target_date for tz in timezones)

    def topic_payload(self, topic: EditorialTopic) -> dict[str, Any]:
        return {
            "id": topic.id,
            "date": topic.date.isoformat(),
            "title": topic.title,
            "summary": topic.summary,
            "topic_type": topic.topic_type,
            "status": topic.status,
            "priority_score": topic.priority_score,
            "risk_score": topic.risk_score,
            "evidence_score": topic.evidence_score,
            "platform_fit_score": topic.platform_fit_score,
            "selected_post_ids": topic.selected_post_ids,
            "selected_claim_ids": topic.selected_claim_ids,
            "rationale": topic.rationale,
            "editor_note": topic.editor_note,
            "created_at": topic.created_at.isoformat() if topic.created_at else None,
            "updated_at": topic.updated_at.isoformat() if topic.updated_at else None,
        }

    def _group_posts(self, posts: list[Post]) -> dict[str, list[Post]]:
        groups: dict[str, list[Post]] = defaultdict(list)
        for post in posts:
            key = self._topic_key(post)
            groups[key].append(post)
        return dict(groups)

    def _daily_digest_posts(self, posts: list[Post]) -> list[Post]:
        if os.getenv("TRUMPPLUS_TOPIC_DATE_FILTER", "").strip().lower() not in {"1", "true", "target_date", "daily"}:
            return []
        safe_posts = [
            post
            for post in posts
            if (post.source_policy or {}).get("adapter_name") == "truth_fetcher"
            and self._is_safe_daily_digest_post(post)
        ]
        selected: list[Post] = []
        seen_keys: set[str] = set()
        for post in safe_posts:
            key = self._daily_digest_key(post)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            selected.append(post)
            if len(selected) >= 5:
                break
        return selected if len(selected) >= 2 else []

    def _is_safe_daily_digest_post(self, post: Post) -> bool:
        primary_text = max([(post.summary or ""), (post.short_excerpt or "")], key=len).lower()
        source_text = primary_text
        content = re.sub(r"https?\s*:\s*//\S+", "", source_text).strip()
        if len(content) < 40:
            return False
        if self._is_low_signal_daily_greeting(content):
            return False
        if self._looks_like_media_headline_share(content) and not self._is_substantive_daily_digest_headline_share(content):
            return False
        text = f"{content} {post.topic or ''}".lower()
        if self._risk_score([post], []) >= 0.85:
            return False
        return not any(term in text for term in self.daily_digest_exclusion_terms)

    def _is_low_signal_daily_greeting(self, text: str) -> bool:
        lowered = re.sub(r"\s+", " ", text or "").strip().lower()
        greeting_prefixes = (
            "happy birthday",
            "happy anniversary",
            "congratulations",
            "congrats",
        )
        return any(lowered.startswith(prefix) for prefix in greeting_prefixes) and len(lowered) < 120

    def _looks_like_media_headline_share(self, text: str) -> bool:
        normalized = re.sub(r"\s+", " ", text or "").strip()
        lowered = normalized.lower()
        if normalized.endswith(":") and len(normalized) < 180:
            return True
        headline_prefixes = (
            "exclusive:",
            "s&p global:",
            "secretary ",
            "trump to the rescue",
            "gavin newsom hails",
            "america must put ai",
        )
        return any(lowered.startswith(prefix) for prefix in headline_prefixes)

    def _is_substantive_daily_digest_headline_share(self, text: str) -> bool:
        lowered = re.sub(r"\s+", " ", text or "").strip().lower()
        substantive_terms = (
            "holy sepulchre",
            "orthodox patriarch",
            "producer prices",
            "inflation risks",
            "southern district of new york",
            "defense industrial base",
            "prescription drug",
            "daylight saving",
            "world cup",
            "nato",
            "iranians are running out of gas",
            "economic squeeze takes hold",
            "phil flynn",
            "oil and energy analyst",
            "declassified fbi notes",
            "flynn interview",
            "official fbi records",
        )
        return any(term in lowered for term in substantive_terms)

    def _daily_digest_key(self, post: Post) -> str:
        text = self._digest_text(post)
        if "phil flynn" in text or "oil and energy analyst" in text:
            return "energy_price_commentary"
        if "declassified fbi notes" in text or ("flynn interview" in text and "official fbi records" in text):
            return "flynn_fbi_records"
        if "generic drug" in text or "pharmaceutical" in text or "reshore" in text:
            return "drug_tariff"
        if "noncitizen voting" in text or "proof of citizenship" in text or "elizabeth warren" in text:
            return "save_america_non_citizen_voting"
        if "save america act" in text or "budget bill" in text or "mike johnson" in text:
            return "budget_bill"
        if "afghanistan war" in text and ("venezuela war" in text or "iran military conflict" in text):
            return "war_cost_comparison"
        if "president of lebanon" in text or "joseph aoun" in text or "airline carriers" in text:
            return "lebanon_air_routes"
        if "daylight saving" in text or "daylight savings" in text:
            return "daylight_saving_time"
        if "iranians are running out of gas" in text or "economic squeeze takes hold" in text:
            return "iran_gas_squeeze"
        if "grassley" in text or "blanche" in text or "good ag pick" in text:
            return "doj_personnel"
        if "defense industrial base" in text or "defense industrial" in text:
            return "defense_investment"
        if "prescription drug" in text or "drug costs" in text:
            return "drug_price_policy"
        words = re.findall(r"[a-z0-9\u4e00-\u9fff]+", text)
        return " ".join(words[:10]) or f"post-{post.id}"

    def _digest_text(self, post: Post) -> str:
        text = " ".join([post.topic or "", post.summary or "", post.short_excerpt or ""]).lower()
        text = re.sub(r"\brt\b\s*:?", "", text)
        text = re.sub(r"https?\s*:\s*//\S+", "", text)
        return re.sub(r"\s+", " ", text).strip()

    def _topic_key(self, post: Post) -> str:
        generic_topics = {
            "source-reviewed public item",
            "real truth social low risk updates",
            "公开发帖",
        }
        post_topic = (post.topic or "").strip()
        base = post.summary or post.short_excerpt if post_topic.lower() in generic_topics else post_topic or post.summary or post.short_excerpt
        lowered_base = base.lower()
        if "official" in lowered_base and "figures" in lowered_base:
            return "official figures"
        words = re.findall(r"[a-z0-9\u4e00-\u9fff]+", base.lower())
        return " ".join(words[:6]) or f"post-{post.id}"

    def _build_topic(self, db: Session, target_date: date, key: str, posts: list[Post], workspace_id: int | None = None) -> EditorialTopic:
        post_ids = [post.id for post in posts]
        claims = list(db.scalars(select(Claim).where(Claim.post_id.in_(post_ids))).all()) if post_ids else []
        selected_claim_ids = [claim.id for claim in claims]
        evidence_score = self._evidence_score(db, claims)
        risk_score = self._risk_score(posts, claims)
        platform_fit_score = self._platform_fit(posts)
        news_value = self._news_value(posts)
        freshness = self._freshness(posts)
        priority_score = round(
            news_value * 0.35 + evidence_score * 0.25 + platform_fit_score * 0.20 + freshness * 0.20 - risk_score * 0.15,
            4,
        )
        blocking_reasons = []
        status = "pending"
        if risk_score >= 0.65 and evidence_score < 0.60:
            status = "needs_more_evidence"
            blocking_reasons.append("high_risk_topic_requires_stronger_evidence_before_brief")
        title = self._title(posts, key)
        return EditorialTopic(
            workspace_id=workspace_id,
            date=target_date,
            title=title,
            summary=self._summary(posts),
            topic_type="public_post_cluster",
            status=status,
            priority_score=priority_score,
            risk_score=risk_score,
            evidence_score=evidence_score,
            platform_fit_score=platform_fit_score,
            selected_post_ids=post_ids,
            selected_claim_ids=selected_claim_ids,
            rationale={
                "news_value": news_value,
                "evidence_readiness": evidence_score,
                "risk": risk_score,
                "platform_fit": platform_fit_score,
                "freshness": freshness,
                "merged_post_count": len(posts),
                "merge_key": key,
                "blocking_reasons": blocking_reasons,
                "manual_selection_required": True,
            },
        )

    def _title(self, posts: list[Post], key: str) -> str:
        if key == "trumpplus daily digest":
            return "特朗普日更：今日 Truth Social 更新"
        topic = posts[0].topic.strip() if posts and posts[0].topic else key
        if topic.lower() in {"source-reviewed public item", "real truth social low risk updates"}:
            topic = key
        return f"公开发帖议题：{topic[:80]}"

    def _summary(self, posts: list[Post]) -> str:
        excerpts = [post.summary or post.short_excerpt for post in posts]
        return "；".join(excerpts)[:1000]

    def _news_value(self, posts: list[Post]) -> float:
        scores = [post.ranking_score for post in posts if post.ranking_score is not None]
        if scores:
            return round(min(1.0, sum(scores) / len(scores)), 4)
        return 0.7 if len(posts) > 1 else 0.6

    def _evidence_score(self, db: Session, claims: list[Claim]) -> float:
        if not claims:
            return 0.45
        packs = list(db.scalars(select(EvidencePack).where(EvidencePack.claim_id.in_([claim.id for claim in claims]))).all())
        if not packs:
            return 0.35
        reviewed = [pack for pack in packs if pack.evidence_count > 0 and pack.status in {"ready", "reviewed"}]
        return round(len(reviewed) / max(1, len(packs)), 4)

    def _risk_score(self, posts: list[Post], claims: list[Claim]) -> float:
        text = " ".join([post.summary + " " + post.short_excerpt for post in posts] + [claim.claim_text for claim in claims]).lower()
        hits = sum(1 for term in self.risk_terms if term in text)
        accusation_claims = sum(1 for claim in claims if claim.claim_type == "accusation")
        explicit_fraud_risk = 0.15 if "fraud" in text else 0.0
        return min(1.0, 0.15 + hits * 0.15 + accusation_claims * 0.25 + explicit_fraud_risk)

    def _platform_fit(self, posts: list[Post]) -> float:
        text_len = sum(len(post.summary or post.short_excerpt) for post in posts)
        if 80 <= text_len <= 900:
            return 0.85
        return 0.65

    def _freshness(self, posts: list[Post]) -> float:
        if not posts:
            return 0.0
        now = datetime.now(timezone.utc)
        latest = max(post.published_at for post in posts)
        if latest.tzinfo is None:
            latest = latest.replace(tzinfo=timezone.utc)
        age_hours = max(0.0, (now - latest).total_seconds() / 3600)
        if age_hours <= 24:
            return 1.0
        if age_hours <= 72:
            return 0.75
        return 0.45

    def _write_report(self, report: dict[str, Any], output_dir: Path | None) -> Path:
        root = output_dir or Path("exports/editorial_topics") / report["date"]
        root.mkdir(parents=True, exist_ok=True)
        path = root / "topic_selection_report.json"
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        return path
