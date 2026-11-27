from __future__ import annotations

import re
from typing import Any


class AutoTopicSelector:
    def select(self, topics: list[dict[str, Any]]) -> dict[str, Any]:
        candidates = [self.score_topic(topic) for topic in topics]
        selectable = [item for item in candidates if item["auto_selection_status"] == "selectable"]
        if not selectable:
            return {
                "selected_topic": None,
                "candidates": candidates,
                "blocking_reason": "No selectable topic. Human review or stronger evidence required.",
            }
        cohesive_clusters = [
            item
            for item in selectable
            if (item.get("rationale") or {}).get("merge_key") != "trumpplus daily digest"
            and len(item.get("selected_post_ids") or []) >= 3
        ]
        if cohesive_clusters:
            selectable = cohesive_clusters
        selected = sorted(selectable, key=lambda item: item["auto_score"], reverse=True)[0]
        return {"selected_topic": selected, "candidates": candidates, "blocking_reason": None}

    def select_many(
        self,
        topics: list[dict[str, Any]],
        *,
        limit: int = 2,
        eligible_topic_ids: set[int] | None = None,
    ) -> dict[str, Any]:
        candidates = [self.score_topic(topic) for topic in topics]
        selectable = [
            item
            for item in candidates
            if item["auto_selection_status"] == "selectable"
            and (eligible_topic_ids is None or int(item["id"]) in eligible_topic_ids)
        ]
        digest_topics = [
            item
            for item in selectable
            if (item.get("rationale") or {}).get("merge_key") == "trumpplus daily digest"
        ]
        if digest_topics and limit == 1:
            ranked_digest = sorted(digest_topics, key=lambda item: item["auto_score"], reverse=True)
            return self._distinct_selection(ranked_digest, limit, candidates)
        non_digest = [
            item
            for item in selectable
            if (item.get("rationale") or {}).get("merge_key") != "trumpplus daily digest"
        ]
        if len(non_digest) >= limit:
            selectable = non_digest
        cohesive = [
            item
            for item in selectable
            if (item.get("rationale") or {}).get("merge_key") != "trumpplus daily digest"
            and len(item.get("selected_post_ids") or []) >= 3
        ]
        others = [item for item in selectable if item not in cohesive]
        ranked = sorted(cohesive, key=lambda item: item["auto_score"], reverse=True) + sorted(
            others, key=lambda item: item["auto_score"], reverse=True
        )
        return self._distinct_selection(ranked, limit, candidates)

    def _distinct_selection(self, ranked: list[dict[str, Any]], limit: int, candidates: list[dict[str, Any]]) -> dict[str, Any]:
        distinct_ranked: list[dict[str, Any]] = []
        used_post_ids: set[int] = set()
        for item in ranked:
            post_ids = {int(post_id) for post_id in (item.get("selected_post_ids") or [])}
            if post_ids & used_post_ids:
                continue
            distinct_ranked.append(item)
            used_post_ids.update(post_ids)
        selected = distinct_ranked[: max(1, limit)]
        blocking_reason = None
        if len(selected) < limit:
            blocking_reason = f"Need {limit} distinct selectable media-rich topics; found {len(selected)}."
        return {
            "selected_topics": selected,
            "ranked_topics": distinct_ranked,
            "candidates": candidates,
            "blocking_reason": blocking_reason,
        }

    def score_topic(self, topic: dict[str, Any]) -> dict[str, Any]:
        rationale = topic.get("rationale") or {}
        source_count = len(topic.get("selected_post_ids") or [])
        evidence_strength = float(topic.get("evidence_score") or rationale.get("evidence_readiness") or 0)
        public_importance = float(rationale.get("news_value") or topic.get("priority_score") or 0)
        scriptability = float(topic.get("platform_fit_score") or rationale.get("platform_fit") or 0)
        risk_level = float(topic.get("risk_score") or rationale.get("risk") or 0)
        novelty = float(rationale.get("freshness") or 0.6)
        auto_score = round(
            min(1.0, source_count / 3) * 0.15
            + evidence_strength * 0.25
            + public_importance * 0.20
            + scriptability * 0.20
            + novelty * 0.15
            - risk_level * 0.20,
            4,
        )
        if rationale.get("merge_key") == "trumpplus daily digest":
            auto_score = round(min(1.0, auto_score + 0.2), 4)
        elif source_count >= 3:
            auto_score = round(min(1.0, auto_score + 0.22), 4)
        status = "selectable"
        reasons = []
        if risk_level >= 0.65 and evidence_strength < 0.60:
            status = "blocked"
            reasons.append("high_risk_topic_has_weak_evidence")
        if evidence_strength < 0.20 and source_count <= 1 and risk_level > 0.30:
            status = "deprioritized"
            reasons.append("only_opinion_or_no_evidence")
        if risk_level >= 0.80 and evidence_strength < 0.75:
            status = "blocked"
            reasons.append("overly_disputed_weak_evidence")
        if self._is_low_signal_topic(topic):
            status = "deprioritized"
            reasons.append("low_signal_daily_greeting")
        return {
            **topic,
            "auto_score": auto_score,
            "auto_selection_status": status,
            "auto_selection_reasons": reasons,
            "score_breakdown": {
                "source_count": source_count,
                "evidence_strength": evidence_strength,
                "public_importance": public_importance,
                "scriptability": scriptability,
                "risk_level": risk_level,
                "novelty": novelty,
            },
        }

    def _is_low_signal_topic(self, topic: dict[str, Any]) -> bool:
        title = str(topic.get("title") or "")
        summary = str(topic.get("summary") or "")
        text = re.sub(r"\s+", " ", f"{title} {summary}").strip().lower()
        if "生日祝福" in title:
            return True
        if summary.strip().lower().startswith("happy birthday") and len(summary) < 160:
            return True
        return "happy birthday" in text and len(text) < 220
