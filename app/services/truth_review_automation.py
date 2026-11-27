from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db import SessionLocal
from app.main import app
from app.models import Post, SourceReviewItem, Workspace
from app.services.truth_content_filter import is_pure_repost


AUTO_REVIEWER_HEADERS = {"X-User-Name": "TrumpPlusAutomation", "X-User-Role": "reviewer"}
MOCK_IDS = {"mock-1", "mock-2", "mock-3"}


def run_truth_source_auto_review(
    *,
    workspace_id: str = "default",
    reviewer_name: str = "TrumpPlusAutomation",
    dry_run: bool = False,
) -> dict[str, Any]:
    """Approve/promote real truth_fetcher items and reject obvious non-content items.

    This is intentionally narrow: it only handles the existing source review queue,
    never fetches Truth Social directly, and never publishes.
    """
    db = SessionLocal()
    try:
        resolved_workspace_id = _resolve_workspace_id(db, workspace_id)
        query = (
            select(SourceReviewItem)
            .where(SourceReviewItem.adapter_name == "truth_fetcher")
            .where(SourceReviewItem.human_status.in_(["pending", "approved"]))
            .order_by(SourceReviewItem.retrieved_at.desc())
        )
        if resolved_workspace_id is not None:
            query = query.where(SourceReviewItem.workspace_id == resolved_workspace_id)
        items = list(db.scalars(query).all())
        decisions = [_decision_for_item(item) for item in items]
        if dry_run:
            return _report(decisions, promoted=[], errors=[], dry_run=True)

        for decision in decisions:
            item = decision["item"]
            if decision["action"] == "reject":
                item.human_status = "rejected"
                item.terms_status = "blocked"
                item.reviewer_name = reviewer_name
                item.reviewer_note = decision["reason"]
                item.rejection_reason = decision["reason"]
            elif decision["action"] == "approve":
                item.human_status = "approved"
                item.terms_status = "allowed"
                item.reviewer_name = reviewer_name
                item.reviewer_note = decision["reason"]
        db.commit()
    finally:
        db.close()

    promoted: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    client = TestClient(app)
    for decision in decisions:
        if decision["action"] != "approve":
            continue
        item_id = decision["item"].id
        if _post_exists_for_source(item_id):
            promoted.append({"item_id": item_id, "duplicate": True, "status": "already_promoted"})
            continue
        response = client.post(
            f"/sources/review-queue/{item_id}/promote-to-post-and-evidence",
            json={"reviewer_name": reviewer_name, "reviewer_note": "automated Truth Social daily review"},
            headers=AUTO_REVIEWER_HEADERS,
        )
        if response.status_code >= 400:
            errors.append({"item_id": item_id, "status_code": response.status_code, "payload": _safe_json(response)})
            continue
        payload = response.json()
        promoted.append(
            {
                "item_id": item_id,
                "post_id": payload.get("post", {}).get("id"),
                "evidence_item_id": payload.get("evidence_item", {}).get("id"),
                "duplicate": payload.get("duplicate", False),
                "status": "promoted",
            }
        )
    return _report(decisions, promoted=promoted, errors=errors, dry_run=False)


def _decision_for_item(item: SourceReviewItem) -> dict[str, Any]:
    text = (item.raw_excerpt or item.normalized_summary or "").strip()
    truth_id = str((item.metadata_json or {}).get("truth_post_id") or _id_from_url(item.source_url) or "")
    if truth_id in MOCK_IDS or "mock-" in item.source_url.lower():
        return {"item": item, "item_id": item.id, "action": "reject", "reason": "auto-block mock truth_fetcher item"}
    if not text:
        return {"item": item, "item_id": item.id, "action": "reject", "reason": "auto-block empty text truth_fetcher item"}
    if _looks_like_pure_repost(text):
        return {"item": item, "item_id": item.id, "action": "reject", "reason": "auto-block pure repost without original text"}
    return {"item": item, "item_id": item.id, "action": "approve", "reason": "auto-approve real non-empty truth_fetcher item"}


def _looks_like_pure_repost(text: str) -> bool:
    return is_pure_repost(text)


def _id_from_url(url: str) -> str | None:
    match = re.search(r"/([^/?#]+)(?:[?#].*)?$", url or "")
    return match.group(1) if match else None


def _post_exists_for_source(item_id: int) -> bool:
    db = SessionLocal()
    try:
        item = db.get(SourceReviewItem, item_id)
        if item is None:
            return False
        return db.scalar(select(Post.id).where(Post.source_url == item.source_url, Post.workspace_id == item.workspace_id)) is not None
    finally:
        db.close()


def _resolve_workspace_id(db: Any, workspace_id: str) -> int | None:
    if not workspace_id or workspace_id == "default":
        workspace = db.scalar(select(Workspace).where(Workspace.slug == "daily-truth-brief-dev"))
        if workspace is None:
            workspace = db.scalars(select(Workspace).where(Workspace.status == "active").order_by(Workspace.id.asc())).first()
        return workspace.id if workspace else None
    if str(workspace_id).isdigit():
        return int(workspace_id)
    workspace = db.scalar(select(Workspace).where((Workspace.slug == workspace_id) | (Workspace.name == workspace_id)))
    return workspace.id if workspace else None


def _report(decisions: list[dict[str, Any]], *, promoted: list[dict[str, Any]], errors: list[dict[str, Any]], dry_run: bool) -> dict[str, Any]:
    public_decisions = [
        {
            "item_id": decision["item_id"],
            "action": decision["action"],
            "reason": decision["reason"],
        }
        for decision in decisions
    ]
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "dry_run": dry_run,
        "reviewed_count": len(decisions),
        "approved_count": sum(1 for decision in decisions if decision["action"] == "approve"),
        "rejected_count": sum(1 for decision in decisions if decision["action"] == "reject"),
        "promoted_count": len([item for item in promoted if item.get("status") == "promoted"]),
        "already_promoted_count": len([item for item in promoted if item.get("status") == "already_promoted"]),
        "error_count": len(errors),
        "decisions": public_decisions,
        "promoted": promoted,
        "errors": errors,
        "manual_publish_only": True,
        "platform_publish_api_called": False,
    }


def _safe_json(response: Any) -> Any:
    try:
        return response.json()
    except Exception:  # noqa: BLE001
        return response.text
