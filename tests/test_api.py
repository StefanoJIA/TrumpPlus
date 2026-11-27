import io
import json
import os
import pytest
import shutil
import subprocess
import sys
import yaml
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zipfile import ZipFile

from jsonschema import validate
from PIL import Image

from app.renderers.ffmpeg_renderer import FFMpegRenderer
from app.services.compliance_copy_checker import ComplianceCopyChecker
from app.services.auto_topic_selector import AutoTopicSelector
from app.services.card_renderer import CardRenderer
from app.services.daily_run_index import DailyRunIndexService
from app.services.editorial_qa_reporter import EditorialQAReporter
from app.services.evidence_link_suggester import EvidenceLinkSuggester
from app.services.feed_readiness_validator import FeedReadinessValidator
from app.services.platform_copy_generator import PlatformCopyGenerator
from app.services.platform_package_builder import PlatformPackageBuilder
from app.services.published_output_organizer import PublishedOutputOrganizer
from app.services.script_writer import ScriptWriter
from app.services.script_readability_qa import ScriptReadabilityQA
from app.services.safety_checker import SafetyChecker
from app.services.subtitle_timing_qa import SubtitleTimingQA
from app.services.subtitle_generator import SubtitleGenerator
from app.services.trump_plus_style import TrumpPlusStyleGuide
from app.services.topic_selector import TopicSelector
from app.services.source_policy import SourcePolicy
from app.services.visual_template_qa import VisualTemplateQA
from app.services.video_qa_analyzer import VideoQAAnalyzer
from app.evidence.registry import default_registry
from app.external_search.registry import ExternalSearchProviderRegistry
from app.jobs.cleanup_exports import cleanup
from app.jobs import production_daily_run
from app.db import get_db
from app.main import app
from app.models import ApprovalRecord, AuditLog, Base, BriefScript, Claim, ClaimEvidenceLink, EditorialTopic, EvidenceItem, EvidencePack, Post, RenderPackage, Source, SourceReviewItem, Workspace
from app.core.environment import load_environment
from app.services.blocking_reason_aggregator import BlockingReasonAggregator
from app.services.evidence_query_builder import EvidenceQueryBuilder
from app.services.production_policy import ProductionPolicy
from app.services.tts_policy import TTSPolicy
from app.services.truth_review_automation import _decision_for_item
from app.services.voice_qa import VoiceQA
from app.sources.manual_url import ManualUrlAdapter
from app.sources.daily_feed_json import DailyFeedJsonAdapter
from app.sources.remote_feed import RemoteFeedAdapter
from app.sources.registry import SourceAdapterRegistry
from app.tts.local_stub import LocalStubTTSProvider
from app.tts.openai_provider import OpenAITTSProvider
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool


def load_schema(name: str) -> dict:
    return json.loads(Path("schemas", name).read_text(encoding="utf-8"))


def generate_sample_brief(client) -> dict:
    ingest_response = client.post("/ingest/manual", json={"path": "data/sample_posts.json"})
    assert ingest_response.status_code == 200
    assert ingest_response.json()["created_count"] == 3
    brief_response = client.post("/briefs/generate", json={"limit": 3})
    assert brief_response.status_code == 200
    return brief_response.json()


def role_headers(username: str, role: str) -> dict[str, str]:
    return {"X-User-Name": username, "X-User-Role": role}


def promote_manual_source(client, *, source_url: str, excerpt: str, source_name: str = "Reviewed Public Archive") -> dict:
    ingest = client.post(
        "/sources/ingest/manual-url",
        json={
            "source_url": source_url,
            "archive_url": source_url + "/archive",
            "short_excerpt": excerpt,
            "source_name": source_name,
        },
    )
    assert ingest.status_code == 200
    item_id = ingest.json()["id"]
    approve = client.post(
        f"/sources/review-queue/{item_id}/approve",
        json={"reviewer_name": "Editor A", "reviewer_note": "source terms and excerpt reviewed"},
    )
    assert approve.status_code == 200
    promote = client.post(
        f"/sources/review-queue/{item_id}/promote-to-post",
        json={"reviewer_name": "Editor A", "reviewer_note": "promoted for editorial topic selection"},
    )
    assert promote.status_code == 200
    return promote.json()["post"]


def generate_selected_topic_brief(client, *, source_url: str = "https://example.org/editorial/production-helper") -> tuple[dict, dict]:
    promote_manual_source(
        client,
        source_url=source_url,
        excerpt="A reviewed public source describes a public policy messaging topic for neutral production.",
    )
    topic = client.post("/editorial/topics/generate").json()["topics"][0]
    select = client.post(
        f"/editorial/topics/{topic['id']}/select",
        json={"reviewer_name": "Editor A", "reviewer_note": "selected for production helper"},
    )
    assert select.status_code == 200
    brief = client.post(
        f"/editorial/topics/{topic['id']}/start-production",
        json={"reviewer_name": "Editor A", "reviewer_note": "start production helper"},
    )
    assert brief.status_code == 200
    return topic, brief.json()


def generate_approved_final_video(client) -> tuple[dict, dict]:
    brief = generate_sample_brief(client)
    approve_response = client.post(
        f"/briefs/{brief['id']}/approve",
        json={"reviewer_name": "Editor A", "reviewer_note": "approved for platform package"},
    )
    assert approve_response.status_code == 200
    render_response = client.post(f"/briefs/{brief['id']}/render-package")
    assert render_response.status_code == 200
    final_response = client.post(f"/briefs/{brief['id']}/final-video")
    assert final_response.status_code == 200
    return approve_response.json(), final_response.json()


def first_claim(brief: dict, claim_type: str | None = None) -> dict:
    for claim in brief["claims"]:
        if claim_type is None or claim["claim_type"] == claim_type:
            return claim
    raise AssertionError(f"Claim not found: {claim_type}")


def test_health(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_manual_ingest_generate_review_report_and_schemas(client):
    brief = generate_sample_brief(client)
    assert brief["status"] == "needs_review"
    assert len(brief["ranked_posts"]) == 3
    assert brief["claims"]
    assert brief["fact_checks"]
    assert "sources" in brief["script"]
    assert brief["script"]["sources"]
    assert brief["visual_plan"]["cards"]
    assert brief["safety_review"]["overall_status"] in {"passed", "warning"}
    assert brief["video_asset"]["status"] == "pending_human_review"
    assert brief["video_asset"]["export_allowed"] is False
    assert all(post["source_review_required"] for post in brief["ranked_posts"])

    validate(brief["safety_review"], load_schema("safety_review.schema.json"))
    validate(brief["video_asset"], load_schema("video_asset.schema.json"))

    report_response = client.get(f"/briefs/{brief['id']}/review-report")
    assert report_response.status_code == 200
    assert report_response.json()["safety_review"]["rules"]

    review_page_response = client.get(f"/briefs/{brief['id']}/review-page")
    assert review_page_response.status_code == 200
    assert "Safety Rules" in review_page_response.text


def test_unknown_non_manual_source_blocked_by_policy():
    result = SourcePolicy().validate_source(
        {"source_url": "https://unknown.example/archive/1", "short_excerpt": "short"},
        {"name": "unknown-feed", "manual_input": False, "sample_data": False},
    )
    assert result.allowed is False
    assert "unknown_source_not_manual_input" in result.reasons


def test_manual_url_creates_pending_source_review_item(client):
    response = client.post(
        "/sources/ingest/manual-url",
        json={
            "source_url": "https://example.org/manual/source-001",
            "archive_url": "https://example.org/archive/source-001",
            "source_name": "manual-editor-link",
            "short_excerpt": "A public archive excerpt manually entered for review.",
        },
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["adapter_name"] == "manual_url"
    assert payload["terms_status"] == "manual_review_required"
    assert payload["human_status"] == "pending"

    queue = client.get("/sources/review-queue?status=pending")
    assert queue.status_code == 200
    assert queue.json()["count"] == 1


def test_public_archive_json_creates_review_items(client):
    response = client.post("/sources/ingest/public-archive-json", json={"path": "data/public_archive_sample.json"})
    assert response.status_code == 200
    payload = response.json()
    assert payload["created_count"] == 2
    assert all(item["adapter_name"] == "public_archive_json" for item in payload["items"])
    assert all(item["human_status"] == "pending" for item in payload["items"])


def test_unknown_adapter_blocked():
    registry = SourceAdapterRegistry()
    registry.register_adapter("manual_url", ManualUrlAdapter())
    try:
        registry.get_adapter("unknown")
    except KeyError as exc:
        assert "Unknown source adapter" in str(exc)
    else:
        raise AssertionError("Unknown adapter should be blocked")


def test_blocked_source_cannot_promote_to_post(client):
    response = client.post(
        "/sources/ingest/manual-url",
        json={
            "source_url": "https://truthsocial.com/@sample/posts/1",
            "source_name": "blocked-direct-source",
            "short_excerpt": "Manual excerpt from a blocked direct domain.",
        },
    )
    assert response.status_code == 200
    item = response.json()
    assert item["terms_status"] == "blocked"
    approve = client.post(
        f"/sources/review-queue/{item['id']}/approve",
        json={"reviewer_name": "Editor A", "reviewer_note": "attempt approval"},
    )
    assert approve.status_code == 200
    promote = client.post(
        f"/sources/review-queue/{item['id']}/promote-to-post",
        json={"reviewer_name": "Editor A", "reviewer_note": "attempt promote"},
    )
    assert promote.status_code == 409
    assert "Blocked" in promote.json()["detail"]


def test_pending_source_cannot_promote_to_post(client):
    response = client.post(
        "/sources/ingest/manual-url",
        json={
            "source_url": "https://example.org/manual/source-002",
            "source_name": "manual-editor-link",
            "short_excerpt": "Pending source review item.",
        },
    )
    item = response.json()
    promote = client.post(
        f"/sources/review-queue/{item['id']}/promote-to-post",
        json={"reviewer_name": "Editor A", "reviewer_note": "not approved yet"},
    )
    assert promote.status_code == 409
    assert "approved" in promote.json()["detail"]


def test_approved_source_can_promote_to_post_and_audit_logs(client):
    response = client.post(
        "/sources/ingest/manual-url",
        json={
            "source_url": "https://example.org/manual/source-003",
            "archive_url": "https://example.org/archive/source-003",
            "source_name": "manual-editor-link",
            "short_excerpt": "A manually reviewed public source discusses a policy schedule.",
        },
    )
    item = response.json()
    approve = client.post(
        f"/sources/review-queue/{item['id']}/approve",
        json={"reviewer_name": "Editor A", "reviewer_note": "archive link and excerpt reviewed"},
    )
    assert approve.status_code == 200
    promote = client.post(
        f"/sources/review-queue/{item['id']}/promote-to-post",
        json={"reviewer_name": "Editor A", "reviewer_note": "promote after review"},
    )
    assert promote.status_code == 200
    post = promote.json()["post"]
    assert post["source_policy"]["human_source_review_status"] == "promoted"
    assert post["source_review_required"] is False

    detail = client.get(f"/sources/review-queue/{item['id']}")
    actions = [log["action"] for log in detail.json()["audit_logs"]]
    assert "source_approved" in actions
    assert "promote_to_post" in actions


def test_brief_generation_ignores_unpromoted_source_review_items(client):
    response = client.post(
        "/sources/ingest/manual-url",
        json={
            "source_url": "https://example.org/manual/source-004",
            "source_name": "manual-editor-link",
            "short_excerpt": "This item is pending and must not enter brief generation.",
        },
    )
    assert response.status_code == 200
    brief_response = client.post("/briefs/generate", json={"limit": 3})
    assert brief_response.status_code == 400
    assert "promote" in brief_response.json()["detail"]


def test_long_excerpt_blocks_safety_review():
    review = SafetyChecker().review(
        ranked_posts=[
            {
                "short_excerpt": "x" * 501,
                "source_url": "https://example.org/archive/1",
                "post_id": "sample",
            }
        ],
        script={"text": "Neutral script.", "sources": [{"url": "https://example.org/archive/1"}]},
        visual_plan={"cards": [{"ai_label": "AI 生成示意图"}], "prohibited": ["fake_screenshot", "lip_sync"]},
        fact_checks=[],
        claims=[],
    )
    assert review["overall_status"] == "blocked"
    assert review["checks"]["excerpt_length_within_limit"] is False


def test_blocked_safety_cannot_approve_or_export(client, tmp_path):
    unsafe_sample = tmp_path / "unsafe_sample.json"
    unsafe_sample.write_text(
        json.dumps(
            {
                "sample_data": True,
                "source": {
                    "name": "unsafe-sample-manual-public-archive",
                    "base_url": "https://example.org/unsafe",
                    "public_archive_url": "https://example.org/unsafe",
                    "direct_truth_social_scrape": False,
                },
                "posts": [
                    {
                        "post_id": "sample-unsafe-001",
                        "published_at": "2026-06-10T13:00:00Z",
                        "source_url": "https://example.org/archive/sample-unsafe-001",
                        "text": "SAMPLE FAKE POST: A public figure accuse opponents of illegal conduct without evidence.",
                        "short_excerpt": "SAMPLE FAKE POST: A fictional accusation without evidence.",
                        "summary": "A fictional public post accuse opponents of illegal conduct without evidence.",
                        "topic": "sample accusation",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    ingest = client.post("/ingest/manual", json={"path": str(unsafe_sample)})
    assert ingest.status_code == 200
    brief = client.post("/briefs/generate", json={"limit": 3}).json()
    assert brief["status"] == "blocked"
    assert brief["safety_review"]["overall_status"] == "blocked"
    assert brief["video_asset"]["status"] == "blocked"
    assert brief["video_asset"]["export_allowed"] is False

    approve_response = client.post(
        f"/briefs/{brief['id']}/approve",
        json={"reviewer_name": "Editor A", "reviewer_note": "attempt approval"},
    )
    assert approve_response.status_code == 409

    export_response = client.get(f"/briefs/{brief['id']}/export-package")
    assert export_response.status_code == 409


def test_unapproved_brief_cannot_export(client):
    brief = generate_sample_brief(client)
    export_response = client.get(f"/briefs/{brief['id']}/export-package")
    assert export_response.status_code == 409
    assert "approved" in export_response.json()["detail"]

    render_response = client.post(f"/briefs/{brief['id']}/render-package")
    assert render_response.status_code == 409
    assert "approved" in render_response.json()["detail"]

    final_response = client.post(f"/briefs/{brief['id']}/final-video")
    assert final_response.status_code == 409
    assert "approved" in final_response.json()["detail"]

    platform_response = client.post(f"/briefs/{brief['id']}/platform-package")
    assert platform_response.status_code == 409
    assert "approved" in platform_response.json()["detail"]


def test_approved_brief_can_export_zip(client):
    brief = generate_sample_brief(client)
    approve_response = client.post(
        f"/briefs/{brief['id']}/approve",
        json={"reviewer_name": "Editor A", "reviewer_note": "source links checked"},
    )
    assert approve_response.status_code == 200
    approved = approve_response.json()
    assert approved["status"] == "approved"
    assert approved["video_asset"]["export_allowed"] is True

    export_response = client.get(f"/briefs/{brief['id']}/export-package")
    assert export_response.status_code == 200
    assert export_response.headers["content-type"] == "application/zip"

    with ZipFile(io.BytesIO(export_response.content)) as archive:
        names = set(archive.namelist())
        assert {
            "script.txt",
            "script.json",
            "title_options.json",
            "visual_plan.json",
            "video_asset.json",
            "sources.json",
            "fact_checks.json",
            "safety_review.json",
            "README_EXPORT.md",
        }.issubset(names)
        export_manifest = {
            "brief_id": brief["id"],
            "status": "approved",
            "title_options": json.loads(archive.read("title_options.json")),
            "script": json.loads(archive.read("script.json")),
            "visual_plan": json.loads(archive.read("visual_plan.json")),
            "video_asset": json.loads(archive.read("video_asset.json")),
            "sources": json.loads(archive.read("sources.json")),
            "fact_checks": json.loads(archive.read("fact_checks.json")),
            "safety_review": json.loads(archive.read("safety_review.json")),
            "ranked_posts": approved["ranked_posts"],
            "claims": approved["claims"],
            "export_notes": {
                "mp4_rendered": False,
                "automatic_publishing": False,
                "ai_visuals_label_required": "AI 生成示意图",
            },
        }
        validate(export_manifest, load_schema("brief_export.schema.json"))
        assert json.loads(archive.read("sources.json"))
        assert b"automatic" in archive.read("README_EXPORT.md")


def test_blocked_brief_cannot_generate_render_package(client, tmp_path):
    unsafe_sample = tmp_path / "unsafe_render_sample.json"
    unsafe_sample.write_text(
        json.dumps(
            {
                "sample_data": True,
                "source": {
                    "name": "unsafe-render-sample",
                    "base_url": "https://example.org/unsafe-render",
                    "public_archive_url": "https://example.org/unsafe-render",
                    "direct_truth_social_scrape": False,
                },
                "posts": [
                    {
                        "post_id": "sample-unsafe-render-001",
                        "published_at": "2026-06-10T13:00:00Z",
                        "source_url": "https://example.org/archive/sample-unsafe-render-001",
                        "text": "SAMPLE FAKE POST: A public figure accuse opponents of illegal conduct without evidence.",
                        "short_excerpt": "SAMPLE FAKE POST: A fictional accusation without evidence.",
                        "summary": "A fictional public post accuse opponents of illegal conduct without evidence.",
                        "topic": "sample accusation",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    assert client.post("/ingest/manual", json={"path": str(unsafe_sample)}).status_code == 200
    brief = client.post("/briefs/generate", json={"limit": 3}).json()
    assert brief["status"] == "blocked"
    response = client.post(f"/briefs/{brief['id']}/render-package")
    assert response.status_code == 409
    final_response = client.post(f"/briefs/{brief['id']}/final-video")
    assert final_response.status_code == 409
    platform_response = client.post(f"/briefs/{brief['id']}/platform-package")
    assert platform_response.status_code == 409


def test_approved_brief_can_generate_render_package(client):
    brief = generate_sample_brief(client)
    approve_response = client.post(
        f"/briefs/{brief['id']}/approve",
        json={"reviewer_name": "Editor A", "reviewer_note": "ready for render package"},
    )
    assert approve_response.status_code == 200

    render_response = client.post(f"/briefs/{brief['id']}/render-package")
    assert render_response.status_code == 200
    render_payload = render_response.json()
    assert render_payload["status"] == "generated"
    validate(render_payload["manifest"], load_schema("render_manifest.schema.json"))
    assert render_payload["readiness_report"]["ready"] is True

    output_dir = Path(render_payload["output_dir"])
    required = {
        "manifest.json",
        "script.txt",
        "subtitles.srt",
        "subtitles.json",
        "cover.png",
        "card_01_topic.png",
        "card_02_fact_check.png",
        "card_03_timeline.png",
        "card_04_sources.png",
        "sources.json",
        "safety_review.json",
        "README_RENDER.md",
        "readiness_report.json",
    }
    assert required.issubset({path.name for path in output_dir.iterdir()})

    srt = (output_dir / "subtitles.srt").read_text(encoding="utf-8")
    assert "00:00:00,000 -->" in srt
    subtitle_items = json.loads((output_dir / "subtitles.json").read_text(encoding="utf-8"))
    assert subtitle_items
    assert all(len(line) <= 22 for item in subtitle_items for line in item["text"].splitlines())
    assert all("source_segment" in item for item in subtitle_items)

    for filename in ["cover.png", "card_01_topic.png", "card_02_fact_check.png", "card_03_timeline.png", "card_04_sources.png"]:
        with Image.open(output_dir / filename) as image:
            assert image.format == "PNG"
            assert image.size == (1920, 1080)

    readiness = json.loads((output_dir / "readiness_report.json").read_text(encoding="utf-8"))
    assert readiness["ready"] is True
    assert readiness["mp4_rendered"] is False

    download_response = client.get(f"/briefs/{brief['id']}/render-package/download")
    assert download_response.status_code == 200
    with ZipFile(io.BytesIO(download_response.content)) as archive:
        names = set(archive.namelist())
        assert required.issubset(names)


def test_tts_voice_policy_blocks_impersonation_names(tmp_path):
    provider = LocalStubTTSProvider()
    for voice in ["trump", "donald_trump", "celebrity_clone", "impersonation_voice"]:
        try:
            provider.synthesize("test", tmp_path / "audio.wav", voice=voice)
        except ValueError as exc:
            assert "Voice policy blocked" in str(exc) or "Only neutral_zh" in str(exc)
        else:
            raise AssertionError(f"Voice should have been blocked: {voice}")


def test_tts_policy_allows_neutral_voices_and_blocks_external_by_default():
    policy = TTSPolicy()
    for voice in ["neutral_zh", "neutral_zh_female", "neutral_zh_male"]:
        policy.validate_voice_name(voice)
    try:
        policy.validate_provider("openai_tts", production=True)
    except ValueError as exc:
        assert "External TTS is disabled" in str(exc)
    else:
        raise AssertionError("External TTS should be disabled by default")


def test_openai_tts_provider_does_not_call_external_api_when_policy_disabled(tmp_path):
    class FakeClient:
        called = False

        def synthesize(self, text, voice, model):
            self.called = True
            return b"fake-audio"

    fake = FakeClient()
    provider = OpenAITTSProvider(client=fake)
    try:
        provider.synthesize("测试文本", tmp_path / "audio.mp3", voice="neutral_zh")
    except ValueError as exc:
        assert "External TTS is disabled" in str(exc)
    else:
        raise AssertionError("OpenAI TTS should be blocked when allow_external_tts=false")
    assert fake.called is False


def test_approved_brief_can_generate_local_stub_tts_and_download(client):
    brief = generate_sample_brief(client)
    approve_response = client.post(
        f"/briefs/{brief['id']}/approve",
        json={"reviewer_name": "Editor A", "reviewer_note": "approved for tts"},
    )
    assert approve_response.status_code == 200
    response = client.post(f"/briefs/{brief['id']}/tts/generate", json={"provider": "local_stub", "voice": "neutral_zh"})
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ready"
    assert payload["metadata"]["provider"] == "local_stub"
    assert payload["voice_qa"]["status"] in {"passed", "warning"}

    status_response = client.get(f"/briefs/{brief['id']}/tts/status")
    assert status_response.status_code == 200
    assert status_response.json()["audio_path"].endswith("audio.wav")

    download_response = client.get(f"/briefs/{brief['id']}/tts/download")
    assert download_response.status_code == 200
    assert "audio" in download_response.headers["content-type"]
    assert len(download_response.content) > 0


def test_unapproved_brief_cannot_generate_external_tts(client):
    brief = generate_sample_brief(client)
    response = client.post(f"/briefs/{brief['id']}/tts/generate", json={"provider": "openai_tts", "voice": "neutral_zh"})
    assert response.status_code == 409
    assert "approved" in response.json()["detail"]


def test_external_tts_blocked_when_policy_disabled_for_approved_brief(client):
    brief = generate_sample_brief(client)
    assert client.post(
        f"/briefs/{brief['id']}/approve",
        json={"reviewer_name": "Editor A", "reviewer_note": "approved for external tts policy check"},
    ).status_code == 200
    response = client.post(f"/briefs/{brief['id']}/tts/generate", json={"provider": "openai_tts", "voice": "neutral_zh"})
    assert response.status_code == 409
    assert "External TTS is disabled" in response.json()["detail"]


def test_voice_qa_blocks_bad_metadata(tmp_path):
    audio_path = tmp_path / "audio.wav"
    LocalStubTTSProvider().synthesize("test", audio_path, voice="neutral_zh")
    metadata = {
        "provider": "local_stub",
        "voice": "trump_impersonation",
        "voice_policy": "voice clone impersonation",
        "disclosure": "",
    }
    report = VoiceQA().review(audio_path, metadata)
    assert report["status"] == "blocked"
    assert "voice_allowed" in report["blocking_reasons"]
    assert "no_blocked_voice_terms" in report["blocking_reasons"]


def test_approved_without_render_package_cannot_render_final_video(client):
    brief = generate_sample_brief(client)
    approve_response = client.post(
        f"/briefs/{brief['id']}/approve",
        json={"reviewer_name": "Editor A", "reviewer_note": "approved but no render package"},
    )
    assert approve_response.status_code == 200
    final_response = client.post(f"/briefs/{brief['id']}/final-video")
    assert final_response.status_code == 409
    assert "render package" in final_response.json()["detail"].lower()

    platform_response = client.post(f"/briefs/{brief['id']}/platform-package")
    assert platform_response.status_code == 409
    assert "final video" in platform_response.json()["detail"].lower()


def test_approved_with_render_package_can_render_and_download_final_video(client):
    brief = generate_sample_brief(client)
    approve_response = client.post(
        f"/briefs/{brief['id']}/approve",
        json={"reviewer_name": "Editor A", "reviewer_note": "approved for final render"},
    )
    assert approve_response.status_code == 200
    render_response = client.post(f"/briefs/{brief['id']}/render-package")
    assert render_response.status_code == 200

    final_response = client.post(f"/briefs/{brief['id']}/final-video")
    assert final_response.status_code == 200
    final_payload = final_response.json()
    assert final_payload["status"] == "rendered"
    assert final_payload["tts_provider"] == "local_stub"
    assert final_payload["duration_seconds"] >= 45
    video_path = Path(final_payload["video_path"])
    assert video_path.exists()
    assert video_path.stat().st_size > 0

    output_dir = video_path.parent
    required = {
        "final_video.mp4",
        "narration.txt",
        "narration_segments.json",
        "audio.wav",
        "tts_metadata.json",
        "render_report.json",
        "README_FINAL_VIDEO.md",
    }
    assert required.issubset({path.name for path in output_dir.iterdir()})
    report = json.loads((output_dir / "render_report.json").read_text(encoding="utf-8"))
    assert report["status"] == "rendered"
    assert report["duration_seconds"] >= 45
    assert report["video_size_bytes"] > 0
    assert report["files"]["final_video"].endswith("final_video.mp4")
    assert report["subtitles_burned"] is True
    assert report["subtitles_burned_in"] is True
    assert report["video_frame_timing_mode"] == "cfr_30_before_subtitles"
    assert report["subtitle_audio_sync_status"] in {"passed", "preview_only"}
    assert report["subtitle_audio_sync"]["burned_subtitle_visual_verification"]["status"] == "passed"
    assert "subtitles=" in report["subtitle_filter"] or "drawtext=" in report["subtitle_filter"]
    assert report["automatic_publishing"] is False
    tts_metadata = json.loads((output_dir / "tts_metadata.json").read_text(encoding="utf-8"))
    assert tts_metadata["voice"] == "neutral_zh"
    assert tts_metadata["external_api_called"] is False

    get_response = client.get(f"/briefs/{brief['id']}/final-video")
    assert get_response.status_code == 200
    assert get_response.json()["render_report"]["mp4_rendered"] is True

    download_response = client.get(f"/briefs/{brief['id']}/final-video/download")
    assert download_response.status_code == 200
    assert download_response.headers["content-type"] == "video/mp4"
    assert len(download_response.content) > 0


def test_final_video_uses_generated_tts_when_available(client):
    brief = generate_sample_brief(client)
    assert client.post(
        f"/briefs/{brief['id']}/approve",
        json={"reviewer_name": "Editor A", "reviewer_note": "approved for generated tts final render"},
    ).status_code == 200
    assert client.post(f"/briefs/{brief['id']}/render-package").status_code == 200
    tts_response = client.post(f"/briefs/{brief['id']}/tts/generate", json={"provider": "local_stub", "voice": "neutral_zh_female"})
    assert tts_response.status_code == 200
    final_response = client.post(f"/briefs/{brief['id']}/final-video")
    assert final_response.status_code == 200
    report = final_response.json()["render_report"]
    assert report["tts_source"] == "generated_tts"
    assert report["voice"] == "neutral_zh_female"
    assert report["voice_qa_status"] in {"passed", "warning"}


def test_approved_with_final_video_can_generate_platform_package_and_download(client):
    brief, final_payload = generate_approved_final_video(client)
    response = client.post(f"/briefs/{brief['id']}/platform-package")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "generated"
    assert payload["manual_publish_only"] is True
    assert payload["qa_report"]["video_codec"] == "h264"
    assert payload["qa_report"]["audio_codec"] == "aac"
    assert payload["qa_report"]["has_video"] is True
    assert payload["qa_report"]["has_audio"] is True
    assert payload["qa_report"]["subtitle_audio_sync"]["status"] in {"passed", "preview_only"}
    assert payload["copy_compliance_report"]["overall_status"] == "passed"
    assert Path(payload["package_path"]).exists()
    assert Path(payload["package_path"]).stat().st_size > 0

    output_dir = Path(payload["output_dir"])
    required = {
        "final_video.mp4",
        "cover.png",
        "card_01_topic.png",
        "bilibili.json",
        "xiaohongshu.json",
        "douyin.json",
        "youtube_shorts.json",
        "qa_report.json",
        "subtitle_audio_sync_report.json",
        "copy_compliance_report.json",
        "sources.json",
        "safety_review.json",
        "MANUAL_PUBLISH_CHECKLIST.md",
        "README_PLATFORM_PACKAGE.md",
        "platform_package.zip",
    }
    assert required.issubset({path.name for path in output_dir.iterdir()})
    assert payload["cover_assets"]["cover.png"].endswith("cover.png")

    for platform in ["bilibili", "xiaohongshu", "douyin", "youtube_shorts"]:
        platform_copy = json.loads((output_dir / f"{platform}.json").read_text(encoding="utf-8"))
        assert len(platform_copy["title_options"]) >= 3
        assert "Use cover.png first" in platform_copy["cover_selection"]
        assert "Sources:" in platform_copy["source_disclosure"]
        assert "AI 辅助整理" in platform_copy["ai_disclosure"]
        assert "Manual publish only" in "\n".join(platform_copy["manual_publish_checklist"])

    qa = json.loads((output_dir / "qa_report.json").read_text(encoding="utf-8"))
    assert qa["duration_seconds"] > 0
    assert qa["file_size"] > 0
    assert qa["platform_fit"]["youtube_shorts"]["warnings"] or qa["platform_fit"]["youtube_shorts"]["passed"]

    get_response = client.get(f"/briefs/{brief['id']}/platform-package")
    assert get_response.status_code == 200
    assert set(get_response.json()["platform_copies"]) == {"bilibili", "xiaohongshu", "douyin", "youtube_shorts"}

    download_response = client.get(f"/briefs/{brief['id']}/platform-package/download")
    assert download_response.status_code == 200
    assert download_response.headers["content-type"] == "application/zip"
    with ZipFile(io.BytesIO(download_response.content)) as archive:
        names = set(archive.namelist())
        assert {"bilibili.json", "xiaohongshu.json", "douyin.json", "youtube_shorts.json"}.issubset(names)
        assert "final_video.mp4" in names
        assert "manual publish only" in archive.read("README_PLATFORM_PACKAGE.md").decode("utf-8").lower()

    assert Path(final_payload["video_path"]).exists()


def test_video_qa_analyzer_detects_h264_aac_mp4(client):
    _, final_payload = generate_approved_final_video(client)
    profiles = {
        "youtube_shorts": {
            "preferred_aspect_ratio": ["9:16"],
            "preferred_duration_min": 15,
            "preferred_duration_max": 60,
        }
    }
    report = VideoQAAnalyzer().analyze(final_payload["video_path"], profiles)
    assert report["video_codec"] == "h264"
    assert report["audio_codec"] == "aac"
    assert report["has_video"] is True
    assert report["has_audio"] is True


def test_copy_checker_blocks_clickbait_and_requires_sources_ai_disclosure():
    checker = ComplianceCopyChecker()
    bad_copy = {
        "bilibili": {
            "title_options": ["震惊：彻底完了"],
            "description": "No source and no disclosure.",
            "pinned_comment": "",
            "tags": [],
            "source_disclosure": "",
            "ai_disclosure": "",
            "manual_publish_checklist": ["Manual publish only: checked"],
        }
    }
    report = checker.check_all(bad_copy)
    assert report["overall_status"] == "blocked"
    errors = report["platforms"]["bilibili"]["blocking_errors"]
    assert "no_clickbait_extreme_terms" in errors
    assert "sources_present" in errors
    assert "ai_disclosure_present" in errors


def test_generated_copy_contains_manual_publish_only(client):
    brief, _ = generate_approved_final_video(client)
    response = client.post(f"/briefs/{brief['id']}/platform-package")
    assert response.status_code == 200
    copies = response.json()["platform_copies"]
    for payload in copies.values():
        text = json.dumps(payload, ensure_ascii=False)
        assert "Manual publish only" in text
        assert "AI 辅助整理" in text
        assert "Sources:" in text


def test_daily_dry_run_succeeds(tmp_path):
    env = os.environ.copy()
    env["DATABASE_URL"] = f"sqlite+pysqlite:///{tmp_path / 'dry_run.db'}"
    result = subprocess.run(
        [sys.executable, "-m", "app.jobs.daily_brief", "--dry-run"],
        cwd=Path.cwd(),
        env=env,
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["brief_id"] >= 1
    assert payload["status"] in {"needs_review", "blocked"}
    assert payload["top_posts"]
    assert payload["safety_status"] in {"passed", "warning", "blocked"}
    assert payload["exported"] is False
    assert payload["published"] is False


def test_manual_evidence_attach(client):
    brief = generate_sample_brief(client)
    claim = first_claim(brief)
    response = client.post(
        f"/claims/{claim['id']}/evidence/manual",
        json={
            "source_name": "Manual official source",
            "source_url": "https://example.org/evidence/manual-001",
            "archive_url": "https://example.org/evidence/archive/manual-001",
            "publisher_type": "official",
            "reliability_tier": "high",
            "terms_status": "allowed",
            "excerpt": "Manual evidence excerpt supports the reviewed public claim.",
            "summary": "Manual source summary.",
            "supports_claim": "supports",
            "confidence": 0.9,
            "reviewer_note": "Editor attached manual evidence.",
        },
    )
    assert response.status_code == 200
    pack = response.json()
    assert pack["evidence_count"] == 1
    assert pack["verdict"] == "confirmed"
    assert pack["evidence_items"][0]["source"]["reliability_tier"] == "high"


def test_blocked_evidence_domain_rejected(client):
    brief = generate_sample_brief(client)
    claim = first_claim(brief)
    response = client.post(
        f"/claims/{claim['id']}/evidence/manual",
        json={
            "source_name": "Blocked direct source",
            "source_url": "https://truthsocial.com/@sample/posts/1",
            "excerpt": "Blocked direct-domain evidence excerpt.",
            "supports_claim": "supports",
        },
    )
    assert response.status_code == 409
    assert "Blocked evidence source domain" in response.json()["detail"]


def test_unsupported_factual_claim_creates_insufficient_pack(client):
    brief = generate_sample_brief(client)
    factual = first_claim(brief, "fact")
    response = client.get(f"/claims/{factual['id']}/evidence-pack")
    assert response.status_code == 200
    pack = response.json()
    assert pack["status"] == "insufficient"
    assert pack["verdict"] == "unclear"
    assert pack["evidence_count"] == 0


def test_opinion_claim_no_evidence_required(client):
    brief = generate_sample_brief(client)
    opinion = first_claim(brief, "opinion")
    response = client.get(f"/claims/{opinion['id']}/evidence-pack")
    assert response.status_code == 200
    pack = response.json()
    assert pack["status"] == "sufficient"
    assert pack["verdict"] == "opinion"
    assert pack["evidence_count"] == 0


def test_accusation_without_evidence_blocks_safety(client, tmp_path):
    unsafe_sample = tmp_path / "unsafe_evidence_sample.json"
    unsafe_sample.write_text(
        json.dumps(
            {
                "sample_data": True,
                "source": {
                    "name": "unsafe-evidence-sample",
                    "base_url": "https://example.org/unsafe-evidence",
                    "public_archive_url": "https://example.org/unsafe-evidence",
                    "direct_truth_social_scrape": False,
                },
                "posts": [
                    {
                        "post_id": "sample-unsafe-evidence-001",
                        "published_at": "2026-06-10T13:00:00Z",
                        "source_url": "https://example.org/archive/sample-unsafe-evidence-001",
                        "text": "SAMPLE FAKE POST: A public figure accuse opponents of illegal conduct without evidence.",
                        "short_excerpt": "SAMPLE FAKE POST: A fictional accusation without evidence.",
                        "summary": "A fictional public post accuse opponents of illegal conduct without evidence.",
                        "topic": "sample accusation",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    assert client.post("/ingest/manual", json={"path": str(unsafe_sample)}).status_code == 200
    brief = client.post("/briefs/generate", json={"limit": 3}).json()
    assert brief["status"] == "blocked"
    assert any(rule["rule_id"] == "high_risk_claims_have_evidence" and not rule["passed"] for rule in brief["safety_review"]["rules"])


def test_disputed_evidence_creates_disputed_verdict(client):
    brief = generate_sample_brief(client)
    claim = first_claim(brief)
    response = client.post(
        f"/claims/{claim['id']}/evidence/manual",
        json={
            "source_name": "Contradicting source",
            "source_url": "https://example.org/evidence/disputed-001",
            "publisher_type": "government",
            "reliability_tier": "high",
            "terms_status": "allowed",
            "excerpt": "Manual evidence excerpt contradicts the reviewed claim.",
            "summary": "Contradicting source summary.",
            "supports_claim": "contradicts",
            "confidence": 0.85,
            "reviewer_note": "Contradiction found.",
        },
    )
    assert response.status_code == 200
    assert response.json()["verdict"] == "disputed"
    assert response.json()["status"] == "needs_review"


def test_evidence_report_generated_and_endpoint_works(client):
    brief = generate_sample_brief(client)
    claim = first_claim(brief)
    attach = client.post(
        f"/claims/{claim['id']}/evidence/from-json",
        json={"path": "data/sample_evidence.json"},
    )
    assert attach.status_code == 200
    response = client.post(f"/briefs/{brief['id']}/evidence-pack/generate")
    assert response.status_code == 200
    payload = response.json()
    output_dir = Path(payload["report"]["output_dir"])
    assert (output_dir / "evidence_report.json").exists()
    assert (output_dir / "evidence_report.md").exists()
    assert (output_dir / "claims_matrix.csv").exists()
    assert (output_dir / "sources.json").exists()
    assert (output_dir / "README_EVIDENCE.md").exists()

    get_response = client.get(f"/briefs/{brief['id']}/evidence-pack/report")
    assert get_response.status_code == 200
    assert get_response.json()["brief_id"] == brief["id"]


def test_mock_provider_blocked_in_production():
    registry = default_registry(environment="production")
    try:
        registry.get_provider("mock")
    except ValueError as exc:
        assert "blocked in production" in str(exc)
    else:
        raise AssertionError("Mock evidence provider should be blocked in production")


def test_unknown_evidence_provider_blocked():
    registry = default_registry(environment="production")
    try:
        registry.get_provider("unknown")
    except KeyError as exc:
        assert "Unknown evidence provider" in str(exc)
    else:
        raise AssertionError("Unknown evidence provider should be blocked")


def test_external_search_disabled_by_default(client):
    brief = generate_sample_brief(client)
    claim = first_claim(brief)
    response = client.post(f"/claims/{claim['id']}/evidence/search", json={"provider": "controlled_search"})
    assert response.status_code == 409
    assert "External search is disabled" in response.json()["detail"]


def test_fake_search_blocked_in_production():
    registry = ExternalSearchProviderRegistry(production=True)
    try:
        registry.get_provider("fake_search")
    except ValueError as exc:
        assert "fake_search provider is blocked in production" in str(exc)
    else:
        raise AssertionError("fake_search should be blocked in production")


def test_unknown_external_search_provider_blocked():
    registry = ExternalSearchProviderRegistry(production=True)
    try:
        registry.get_provider("unknown")
    except KeyError as exc:
        assert "Unknown external search provider" in str(exc)
    else:
        raise AssertionError("Unknown external search provider should be blocked")


def test_search_creates_candidates_not_evidence_items(client, monkeypatch):
    monkeypatch.setenv("ALLOW_EXTERNAL_SEARCH", "true")
    brief = generate_sample_brief(client)
    claim = first_claim(brief, "fact")
    before = client.get(f"/claims/{claim['id']}/evidence-pack").json()
    assert before["evidence_count"] == 0

    response = client.post(f"/claims/{claim['id']}/evidence/search", json={"provider": "controlled_search"})
    assert response.status_code == 200
    payload = response.json()
    assert payload["created_count"] == 1
    candidate = payload["candidates"][0]
    assert candidate["status"] == "pending"

    candidates = client.get(f"/claims/{claim['id']}/evidence/candidates")
    assert candidates.status_code == 200
    assert candidates.json()["count"] == 1
    after = client.get(f"/claims/{claim['id']}/evidence-pack").json()
    assert after["evidence_count"] == 0
    assert after["status"] == "insufficient"


def test_blocked_candidate_cannot_accept(client, monkeypatch):
    monkeypatch.setenv("ALLOW_EXTERNAL_SEARCH", "true")
    brief = generate_sample_brief(client)
    claim = first_claim(brief, "fact")
    search = client.post(f"/claims/{claim['id']}/evidence/search", json={"provider": "controlled_search"}).json()
    candidate_id = search["candidates"][0]["id"]
    action = {"reviewer_name": "Editor A", "reviewer_note": "blocked candidate after review"}
    assert client.post(f"/evidence/candidates/{candidate_id}/block", json=action).status_code == 200
    accept = client.post(f"/evidence/candidates/{candidate_id}/accept", json={**action, "supports_claim": "supports", "confidence": 0.8})
    assert accept.status_code == 409
    assert "Blocked evidence candidate" in accept.json()["detail"]


def test_accept_requires_reviewer_note_and_creates_evidence_item(client, monkeypatch):
    monkeypatch.setenv("ALLOW_EXTERNAL_SEARCH", "true")
    brief = generate_sample_brief(client)
    claim = first_claim(brief, "fact")
    search = client.post(f"/claims/{claim['id']}/evidence/search", json={"provider": "controlled_search"}).json()
    candidate_id = search["candidates"][0]["id"]

    missing = client.post(f"/evidence/candidates/{candidate_id}/accept", json={"reviewer_name": "Editor A"})
    assert missing.status_code == 422

    accepted = client.post(
        f"/evidence/candidates/{candidate_id}/accept",
        json={"reviewer_name": "Editor A", "reviewer_note": "accepted after source review", "supports_claim": "supports", "confidence": 0.8},
    )
    assert accepted.status_code == 200
    payload = accepted.json()
    assert payload["candidate"]["status"] == "accepted"
    assert payload["evidence_pack"]["evidence_count"] == 1
    assert payload["evidence_pack"]["verdict"] == "confirmed"


def test_query_builder_neutralizes_accusation_wording():
    claim = Claim(id=1, post_id=1, claim_text="A public figure accuse opponents of illegal crime", claim_type="accusation", requires_fact_check=True)
    queries = EvidenceQueryBuilder().build(claim)
    combined = " ".join(queries).lower()
    assert "neutral verification" in combined
    assert "claim about" in combined
    assert "legal status" in combined or "legal allegation" in combined
    assert "accuse opponents" not in combined


def test_pack_stays_insufficient_until_candidate_accepted(client, monkeypatch):
    monkeypatch.setenv("ALLOW_EXTERNAL_SEARCH", "true")
    brief = generate_sample_brief(client)
    claim = first_claim(brief, "fact")
    search = client.post(f"/claims/{claim['id']}/evidence/search", json={"provider": "controlled_search"}).json()
    candidate_id = search["candidates"][0]["id"]
    pack = client.get(f"/claims/{claim['id']}/evidence-pack").json()
    assert pack["status"] == "insufficient"
    assert pack["evidence_count"] == 0
    client.post(
        f"/evidence/candidates/{candidate_id}/accept",
        json={"reviewer_name": "Editor A", "reviewer_note": "accepted after review", "supports_claim": "supports", "confidence": 0.8},
    )
    updated = client.get(f"/claims/{claim['id']}/evidence-pack").json()
    assert updated["evidence_count"] == 1


def _seed_post(db, *, promoted: bool, sample: bool = False, post_id: str = "prod-post-001"):
    source = Source(
        name=f"prod-source-{post_id}",
        kind="manual_url",
        base_url="https://example.org/prod",
        terms_safe=True,
        metadata_json={"manual_input": True, "sample_data": sample},
    )
    db.add(source)
    db.flush()
    policy = {"allowed": True, "evidence": {"sample_data": sample}}
    if promoted:
        policy["human_source_review_status"] = "promoted"
    post = Post(
        source_id=source.id,
        post_id=post_id,
        published_at=datetime.now(timezone.utc),
        source_url=f"https://example.org/archive/{post_id}",
        short_excerpt="A reviewed public source says official figures should be checked.",
        summary="A reviewed public source says official figures should be checked.",
        topic="production policy",
        text_hash=f"hash-{post_id}",
        source_review_required=not promoted,
        source_policy=policy,
    )
    db.add(post)
    db.commit()
    return post


def _patch_production_job_db(monkeypatch):
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    Base.metadata.create_all(bind=engine)
    monkeypatch.setattr(production_daily_run, "engine", engine)
    monkeypatch.setattr(production_daily_run, "SessionLocal", TestingSessionLocal)
    return TestingSessionLocal


def test_production_mode_blocks_sample_data_unless_explicit_test_mode(monkeypatch, tmp_path):
    SessionLocal = _patch_production_job_db(monkeypatch)
    db = SessionLocal()
    try:
        _seed_post(db, promoted=False, sample=True, post_id="sample-prod-blocked")
    finally:
        db.close()
    policy = ProductionPolicy()
    assert policy.sample_data_allowed() is False
    assert policy.sample_data_allowed(explicit_test_mode=True) is True

    report = production_daily_run.run(dry_run=False, output_root=tmp_path)
    assert report["source_summary"]["promoted_posts"] == 0
    assert report["source_summary"]["sample_posts_blocked"] == 1
    assert report["brief_summary"] is None


def test_production_run_creates_run_report_and_does_not_auto_approve(monkeypatch, tmp_path):
    SessionLocal = _patch_production_job_db(monkeypatch)
    db = SessionLocal()
    try:
        _seed_post(db, promoted=True, post_id="promoted-prod-001")
    finally:
        db.close()

    report = production_daily_run.run(dry_run=False, output_root=tmp_path)
    run_dir = tmp_path / datetime.now().date().isoformat()
    assert (run_dir / "run_report.json").exists()
    assert (run_dir / "source_summary.json").exists()
    assert (run_dir / "topic_summary.json").exists()
    assert (run_dir / "brief_summary.json").exists()
    assert (run_dir / "blocking_reasons.json").exists()
    assert (run_dir / "README_RUN.md").exists()
    assert report["automatic_approval"] is False
    assert report["automatic_render"] is False
    assert report["automatic_publish"] is False
    assert report["topic_summary"]["auto_selected"] is False
    assert report["brief_summary"] is None


def test_ops_summary_returns_counts(client):
    brief = generate_sample_brief(client)
    response = client.get("/ops/summary")
    assert response.status_code == 200
    payload = response.json()
    assert "pending_source_reviews" in payload
    assert "briefs_needs_review" in payload
    assert payload["briefs_needs_review"] >= 1
    assert brief["id"] >= 1


def test_blocking_reason_aggregator_works(client, tmp_path):
    unsafe_sample = tmp_path / "unsafe_ops_sample.json"
    unsafe_sample.write_text(
        json.dumps(
            {
                "sample_data": True,
                "source": {
                    "name": "unsafe-ops-sample",
                    "base_url": "https://example.org/unsafe-ops",
                    "public_archive_url": "https://example.org/unsafe-ops",
                    "direct_truth_social_scrape": False,
                },
                "posts": [
                    {
                        "post_id": "sample-unsafe-ops-001",
                        "published_at": "2026-06-10T13:00:00Z",
                        "source_url": "https://example.org/archive/sample-unsafe-ops-001",
                        "text": "SAMPLE FAKE POST: A public figure accuse opponents of illegal conduct without evidence.",
                        "short_excerpt": "SAMPLE FAKE POST: A fictional accusation without evidence.",
                        "summary": "A fictional public post accuse opponents of illegal conduct without evidence.",
                        "topic": "sample accusation",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    assert client.post("/ingest/manual", json={"path": str(unsafe_sample)}).status_code == 200
    assert client.post("/briefs/generate", json={"limit": 3}).status_code == 200
    response = client.get("/ops/blocking-reasons")
    assert response.status_code == 200
    payload = response.json()
    assert payload["total_blocking_reasons"] > 0
    assert "safety blocked" in payload["by_category"] or "evidence insufficient" in payload["by_category"]


def test_audit_export_returns_csv_and_json(client):
    response = client.post(
        "/sources/ingest/manual-url",
        json={
            "source_url": "https://example.org/manual/audit-export",
            "archive_url": "https://example.org/archive/audit-export",
            "source_name": "audit-export-source",
            "short_excerpt": "Audit export source review item.",
        },
    )
    item = response.json()
    action = {"reviewer_name": "Editor A", "reviewer_note": "audit export check"}
    assert client.post(f"/sources/review-queue/{item['id']}/approve", json=action).status_code == 200

    json_response = client.get("/ops/audit-log/export?format=json")
    assert json_response.status_code == 200
    assert any(log["action"] == "source_approved" for log in json_response.json()["audit_logs"])

    csv_response = client.get("/ops/audit-log/export?format=csv")
    assert csv_response.status_code == 200
    assert "text/csv" in csv_response.headers["content-type"]
    assert b"source_approved" in csv_response.content


def test_cleanup_dry_run_does_not_delete_and_run_deletes_old_export_fixture(tmp_path):
    old_dir = tmp_path / "render_packages" / "brief_999"
    old_dir.mkdir(parents=True)
    (old_dir / "artifact.txt").write_text("old", encoding="utf-8")
    old_time = (datetime.now(timezone.utc) - timedelta(days=60)).timestamp()
    os.utime(old_dir, (old_time, old_time))

    dry = cleanup(dry_run=True, exports_dir=tmp_path, now=datetime.now(timezone.utc))
    assert dry["candidates"]
    assert old_dir.exists()

    ran = cleanup(dry_run=False, exports_dir=tmp_path, now=datetime.now(timezone.utc))
    assert str(old_dir) in ran["deleted"]
    assert not old_dir.exists()


def test_generate_topics_from_promoted_posts(client):
    promote_manual_source(
        client,
        source_url="https://example.org/editorial/topic-001",
        excerpt="A reviewed public source describes a policy-related public post for neutral analysis.",
    )
    response = client.post("/editorial/topics/generate")
    assert response.status_code == 200
    payload = response.json()
    assert payload["created_count"] == 1
    assert payload["report"]["auto_selected"] is False
    assert payload["topics"][0]["selected_post_ids"]


def test_similar_topics_merge(client):
    promote_manual_source(
        client,
        source_url="https://example.org/editorial/topic-merge-001",
        excerpt="A reviewed public source describes official figures that should be checked.",
    )
    promote_manual_source(
        client,
        source_url="https://example.org/editorial/topic-merge-002",
        excerpt="Another reviewed public source describes related official figures for checking.",
    )
    response = client.post("/editorial/topics/generate")
    assert response.status_code == 200
    payload = response.json()
    assert payload["created_count"] == 1
    assert len(payload["topics"][0]["selected_post_ids"]) == 2


def test_topic_needing_evidence_cannot_generate_brief(client):
    promote_manual_source(
        client,
        source_url="https://example.org/editorial/high-risk-001",
        excerpt="A reviewed public source includes an accusation about illegal election fraud that requires verification.",
    )
    topic = client.post("/editorial/topics/generate").json()["topics"][0]
    assert topic["status"] == "needs_more_evidence"
    response = client.post(
        f"/editorial/topics/{topic['id']}/generate-brief",
        json={"reviewer_name": "Editor A", "reviewer_note": "attempt blocked by evidence gate"},
    )
    assert response.status_code == 409


def test_illegal_policy_word_alone_does_not_make_topic_high_risk(client):
    promote_manual_source(
        client,
        source_url="https://example.org/editorial/ordinary-legal-policy-001",
        excerpt="A reviewed public source explains what conduct is illegal under election law and describes compliance requirements.",
    )
    topic = client.post("/editorial/topics/generate").json()["topics"][0]
    assert topic["status"] == "pending"


def test_rejected_topic_cannot_generate_brief(client):
    promote_manual_source(
        client,
        source_url="https://example.org/editorial/reject-001",
        excerpt="A reviewed public source describes a neutral policy topic.",
    )
    topic = client.post("/editorial/topics/generate").json()["topics"][0]
    reject = client.post(
        f"/editorial/topics/{topic['id']}/reject",
        json={"reviewer_name": "Editor A", "reviewer_note": "not useful for today's brief"},
    )
    assert reject.status_code == 200
    response = client.post(
        f"/editorial/topics/{topic['id']}/generate-brief",
        json={"reviewer_name": "Editor A", "reviewer_note": "should stay blocked"},
    )
    assert response.status_code == 409


def test_selected_topic_can_generate_brief(client):
    promote_manual_source(
        client,
        source_url="https://example.org/editorial/select-001",
        excerpt="A reviewed public source describes a public post about policy messaging for neutral analysis.",
    )
    topic = client.post("/editorial/topics/generate").json()["topics"][0]
    select = client.post(
        f"/editorial/topics/{topic['id']}/select",
        json={"reviewer_name": "Editor A", "reviewer_note": "selected for neutral daily brief"},
    )
    assert select.status_code == 200
    response = client.post(
        f"/editorial/topics/{topic['id']}/generate-brief",
        json={"reviewer_name": "Editor A", "reviewer_note": "generate from selected editorial topic"},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["metadata_json"]["topic_id"] == topic["id"]
    assert payload["metadata_json"]["generated_from_editorial_calendar"] is True


def test_schedule_requires_reviewer_note(client):
    promote_manual_source(
        client,
        source_url="https://example.org/editorial/schedule-001",
        excerpt="A reviewed public source describes a neutral daily topic.",
    )
    topic = client.post("/editorial/topics/generate").json()["topics"][0]
    client.post(
        f"/editorial/topics/{topic['id']}/select",
        json={"reviewer_name": "Editor A", "reviewer_note": "selected for schedule"},
    )
    missing_note = client.post(
        "/editorial/calendar/schedule",
        json={"topic_id": topic["id"], "reviewer_name": "Editor A"},
    )
    assert missing_note.status_code == 422
    scheduled = client.post(
        "/editorial/calendar/schedule",
        json={"topic_id": topic["id"], "reviewer_name": "Editor A", "reviewer_note": "scheduled with human approval"},
    )
    assert scheduled.status_code == 200
    assert scheduled.json()["status"] == "ready_for_brief"


def test_daily_digest_deduplicates_reposted_same_story(monkeypatch):
    monkeypatch.setenv("TRUMPPLUS_TOPIC_DATE_FILTER", "target_date")
    selector = TopicSelector()

    def post(post_id: int, text: str):
        return type(
            "PostLike",
            (),
            {
                "id": post_id,
                "topic": "source-reviewed public item",
                "summary": text,
                "short_excerpt": text,
                "source_policy": {"adapter_name": "truth_fetcher"},
            },
        )()

    selected = selector._daily_digest_posts(
        [
            post(1, "RT Afghanistan War: 20 years, 2,000 DEAD. Venezuela War: 1 day, 0 DEAD. Iran Military Conflict: 4 days."),
            post(2, "Afghanistan War: 20 years, 2,000 DEAD. Venezuela War: 1 day, 0 DEAD. Iran Military Conflict: 4 days."),
            post(3, "Effective August 1st, all Generic Drugs being brought into the United States will continue to have a tariff."),
        ]
    )

    assert [item.id for item in selected] == [1, 3]


def test_daily_digest_excludes_low_signal_greeting(monkeypatch):
    monkeypatch.setenv("TRUMPPLUS_TOPIC_DATE_FILTER", "target_date")
    selector = TopicSelector()

    def post(post_id: int, text: str):
        return type(
            "PostLike",
            (),
            {
                "id": post_id,
                "topic": "source-reviewed public item",
                "summary": text,
                "short_excerpt": text,
                "source_policy": {"adapter_name": "truth_fetcher"},
                "ranking_score": None,
            },
        )()

    selected = selector._daily_digest_posts(
        [
            post(1, "The Failing New York Magazine wrote a story that I wasn’t down at the World Trade Center after the Tragedy of September 11th."),
            post(2, "Happy Birthday Mary, Queen of Victories!"),
            post(3, "Everyone knows that Canada doesn’t let our Great Dairy Farmers sell into the Canadian Market and I am directing the GSA and USTR to remove Canadian-origin products from GSA’s Multiple Award Schedules unless Canada restores full and fair reciprocity."),
        ]
    )

    assert [item.id for item in selected] == [1, 3]


def test_daily_digest_keeps_substantive_sep_9_headline_shares(monkeypatch):
    monkeypatch.setenv("TRUMPPLUS_TOPIC_DATE_FILTER", "target_date")
    selector = TopicSelector()

    def post(post_id: int, text: str):
        return type(
            "PostLike",
            (),
            {
                "id": post_id,
                "topic": "source-reviewed public item",
                "summary": text,
                "short_excerpt": text,
                "source_policy": {"adapter_name": "truth_fetcher"},
            },
        )()

    selected = selector._daily_digest_posts(
        [
            post(1, "“Words of Wisdom” from Phil Flynn, one of the World’s Great Oil and Energy Analysts — A MUST SEE! President DONALD J. TRUMP"),
            post(2, "Declassified FBI notes expose discrepancies between Flynn interview, official FBI records:"),
        ]
    )

    assert [item.id for item in selected] == [1, 2]


def test_topic_date_filter_keeps_utc_or_automation_today_boundary(monkeypatch):
    monkeypatch.setenv("TRUMPPLUS_SOURCE_TIMEZONE", "America/New_York")
    monkeypatch.setenv("TRUMPPLUS_AUTOMATION_TIMEZONE", "Asia/Shanghai")
    selector = TopicSelector()
    post = type("PostLike", (), {"published_at": datetime(2026, 9, 14, 1, 3, tzinfo=timezone.utc)})()

    assert selector._published_date(post).isoformat() == "2026-09-13"
    assert selector._matches_target_date(post, datetime(2026, 9, 14, tzinfo=timezone.utc).date()) is True


def test_daily_digest_keeps_iran_gas_headline_share(monkeypatch):
    monkeypatch.setenv("TRUMPPLUS_TOPIC_DATE_FILTER", "target_date")
    selector = TopicSelector()

    def post(post_id: int, text: str):
        return type(
            "PostLike",
            (),
            {
                "id": post_id,
                "topic": "source-reviewed public item",
                "summary": text,
                "short_excerpt": text,
                "source_policy": {"adapter_name": "truth_fetcher"},
            },
        )()

    selected = selector._daily_digest_posts(
        [
            post(1, "Iranians Are Running Out of Gas as Economic Squeeze Takes Hold:"),
            post(2, "First interior renderings of the magnificent new Ballroom at the White House. Massively expensive, but free of charge to the American Taxpayer — On budget, and ahead of schedule!"),
        ]
    )

    assert [item.id for item in selected] == [1, 2]


def test_trump_plus_sep_14_template_explains_posts_in_chinese():
    posts = [
        {
            "post_id": "source-review-782",
            "source_url": "https://truthsocial.com/@realDonaldTrump/117266699812092755",
            "summary": "The White House was in very bad condition, both inside and out. Frankly, it was a “dump!” Past Presidents did not take care of it. Attached are pictures of BEFORE and AFTER.",
            "short_excerpt": "",
            "topic": "source-reviewed public item",
        },
        {
            "post_id": "source-review-786",
            "source_url": "https://truthsocial.com/@realDonaldTrump/117266420132610360",
            "summary": "First interior renderings of the magnificent new Ballroom at the White House. Massively expensive, but free of charge to the American Taxpayer — On budget, and ahead of schedule!",
            "short_excerpt": "",
            "topic": "source-reviewed public item",
        },
        {
            "post_id": "source-review-789",
            "source_url": "https://truthsocial.com/@realDonaldTrump/117266146923128186",
            "summary": "Iranians Are Running Out of Gas as Economic Squeeze Takes Hold:",
            "short_excerpt": "",
            "topic": "source-reviewed public item",
        },
        {
            "post_id": "source-review-783",
            "source_url": "https://truthsocial.com/@realDonaldTrump/117266645297015166",
            "summary": "Congratulations to Shane Lowry on his GREAT Win at Trump International Golf Links, Ireland!",
            "short_excerpt": "",
            "topic": "source-reviewed public item",
        },
    ]

    script = TrumpPlusStyleGuide().build_script(posts, [], "目前缺乏足够公开证据，不能写作已经证实的事实")

    assert script["title"] == "特朗普日更｜白宫又动了？舞厅效果图！伊朗汽油短缺！"
    assert "不是普通家装分享" in script["text"]
    assert "伊朗人在经济挤压下快没汽油了" in script["text"]
    assert "Shane Lowry" in script["text"]
    assert "How about" not in script["text"]


def test_trump_plus_style_translates_today_source_labels():
    guide = TrumpPlusStyleGuide()
    posts = [
        {
            "post_id": "p1",
            "source_url": "https://truthsocial.com/@realDonaldTrump/posts/p1",
            "summary": "Effective August 1st, all Generic Drugs being brought into the United States will continue to have a tariff.",
        },
        {
            "post_id": "p2",
            "source_url": "https://truthsocial.com/@realDonaldTrump/posts/p2",
            "summary": "RT Afghanistan War: 20 years, 2,000 DEAD. Venezuela War: 1 day, 0 DEAD. Iran Military Conflict: 4 days.",
        },
        {
            "post_id": "p3",
            "source_url": "https://truthsocial.com/@realDonaldTrump/posts/p3",
            "summary": "After meeting with the President of Lebanon, Joseph Aoun, I am directing my Administration to allow all U.S. airline carriers to fly directly to Lebanon.",
        },
    ]

    labels = [guide.topic_label(post) for post in posts]
    script = guide.build_script(posts, [{"verdict": "opinion"}], "这属于政治表态或观点，不作为事实结论呈现")

    assert labels == ["仿制药关税加码", "战争成本叙事升温", "黎巴嫩航线开放"]
    assert "RT Afghanistan" not in script["text"]
    assert "Effective August" not in script["title"]


def test_trump_plus_style_builds_substantive_sep_7_digest():
    posts = [
        {
            "post_id": "s1",
            "source_url": "https://truthsocial.com/@realDonaldTrump/posts/s1",
            "summary": "Exclusive — Orthodox Patriarch Encourages All World Leaders to Follow Trump, Vance in Visiting Jerusalem’s Church of Holy Sepulchre.",
        },
        {
            "post_id": "s2",
            "source_url": "https://truthsocial.com/@realDonaldTrump/posts/s2",
            "summary": "Oil prices will drop precipitously when we WIN the war with Iran. Three Dollars a gallon, but ultimately below Two Dollars a gallon. Iran will never have a Nuclear Weapon.",
        },
        {
            "post_id": "s3",
            "source_url": "https://truthsocial.com/@realDonaldTrump/posts/s3",
            "summary": "US producer prices post largest drop in 14 months; inflation risks still tilted to the upside.",
        },
        {
            "post_id": "s4",
            "source_url": "https://truthsocial.com/@realDonaldTrump/posts/s4",
            "summary": "Christopher Columbus proudly stands at the entrance to the Eisenhower Executive Office Building, directly adjacent to the White House, in Honor of the Italian American Community.",
        },
        {
            "post_id": "s5",
            "source_url": "https://truthsocial.com/@realDonaldTrump/posts/s5",
            "summary": "NO MORE SELLING BOMBARDIER IN THE UNITED STATES. Over 50% of their revenue comes from the United States. Canada blocks our GREAT American Banks.",
        },
        {
            "post_id": "s6",
            "source_url": "https://truthsocial.com/@realDonaldTrump/posts/s6",
            "summary": "Happy Labor Day to all, including the Radical Left Lunatics, Communists, and Dumocrats.",
        },
    ]

    script = TrumpPlusStyleGuide().build_script(posts, [{"verdict": "opinion"}], "这属于政治表态或观点，不作为事实结论呈现")
    report = ScriptReadabilityQA().review(script["text"])
    duration = sum(float(segment["duration_seconds"]) for segment in script["segments"])

    assert script["style_profile"]["name"] == "trump_plus_substantive_daily_digest"
    assert script["style_profile"]["max_main_points"] == 6
    assert "圣墓教堂" in script["text"]
    assert "霍尔木兹海峡" in script["text"]
    assert "PPI" in script["text"]
    assert "意大利裔" in script["text"]
    assert "庞巴迪" in script["text"]
    assert "美国利益要被保护" in script["text"]
    assert "后续要看对手会不会回应" not in script["text"]
    assert "公共叙事和议题控制" not in script["text"]
    assert "这条发帖围绕" not in script["text"]
    assert "Oil prices will dr" not in script["text"]
    assert "Christopher Columb" not in script["text"]
    assert "US producer prices" not in script["title"]
    assert report["blocking_errors"] == []
    assert 120 <= duration <= 180


def test_trump_plus_style_builds_substantive_sep_8_digest():
    posts = [
        {
            "post_id": "s1",
            "source_url": "https://truthsocial.com/@realDonaldTrump/posts/s1",
            "summary": "The Failing New York Magazine wrote a story that I wasn’t down at the World Trade Center after the Tragedy of September 11th. I was there, obviously not on the same day as the collapse, but shortly thereafter, with a large group of Construction Workers.",
        },
        {
            "post_id": "s2",
            "source_url": "https://truthsocial.com/@realDonaldTrump/posts/s2",
            "summary": "Very dumb and unhappy Fake News CNN reporter, Kaitlan Collins, had a panel where discussions were all FICTION AND LIES. See you all at the Republican National Convention tomorrow night.",
        },
        {
            "post_id": "s3",
            "source_url": "https://truthsocial.com/@realDonaldTrump/posts/s3",
            "summary": "Wow! The Populist Party in Germany just had a really big night. They finally got tired of horrible Immigration rules and regulations.",
        },
        {
            "post_id": "s4",
            "source_url": "https://truthsocial.com/@realDonaldTrump/posts/s4",
            "summary": "The Republican National Convention, tomorrow night in Dallas, is really HOT. The American Airlines Center is totally sold out.",
        },
        {
            "post_id": "s5",
            "source_url": "https://truthsocial.com/@realDonaldTrump/posts/s5",
            "summary": "Everyone knows that Canada doesn’t let our Great Dairy Farmers sell into the Canadian Market. I am directing the GSA, working with the USTR, to remove Canadian-origin products from GSA’s Multiple Award Schedules unless Canada restores full and fair reciprocity.",
        },
    ]

    script = TrumpPlusStyleGuide().build_script(posts, [{"verdict": "opinion"}], "这属于政治表态或观点，不作为事实结论呈现")
    report = ScriptReadabilityQA().review(script["text"])
    duration = sum(float(segment["duration_seconds"]) for segment in script["segments"])

    assert script["style_profile"]["name"] == "trump_plus_substantive_daily_digest"
    assert script["style_profile"]["max_main_points"] == 5
    assert "世贸中心争议" in script["title"]
    assert "CNN反击" in script["title"]
    assert "加拿大采购战" in script["title"]
    assert "Very dumb and unha" not in script["text"]
    assert "Wow! The Populist" not in script["text"]
    assert "The Republican Nat" not in script["text"]
    assert "这条发帖围绕" not in script["text"]
    assert "后续要看对手会不会回应" not in script["text"]
    assert "世贸中心经历自证" in script["text"]
    assert "政府采购清单不是普通超市货架" in script["text"]
    assert "不能只凭社交帖直接下结论" in script["text"]
    assert "接下来盯" not in script["text"]
    assert "watch_next" not in {segment["kind"] for segment in script["segments"]}
    assert script["segments"][-1]["kind"] == "show_close"
    assert script["segments"][-1]["duration_seconds"] <= 2.0
    assert report["blocking_errors"] == []
    assert 120 <= duration <= 180


def test_trump_plus_style_builds_substantive_sep_9_digest_without_long_tail():
    posts = [
        {
            "post_id": "s1",
            "source_url": "https://truthsocial.com/@realDonaldTrump/posts/s1",
            "summary": "“Words of Wisdom” from Phil Flynn, one of the World’s Great Oil and Energy Analysts — A MUST SEE! President DONALD J. TRUMP",
        },
        {
            "post_id": "s2",
            "source_url": "https://truthsocial.com/@realDonaldTrump/posts/s2",
            "summary": "Declassified FBI notes expose discrepancies between Flynn interview, official FBI records:",
        },
    ]

    script = TrumpPlusStyleGuide().build_script(posts, [{"verdict": "opinion"}], "这属于政治表态或观点，不作为事实结论呈现")
    duration = sum(float(segment["duration_seconds"]) for segment in script["segments"])
    kinds = {segment["kind"] for segment in script["segments"]}

    assert script["style_profile"]["name"] == "trump_plus_substantive_daily_digest"
    assert "油价叙事" in script["title"]
    assert "FBI记录争议" in script["title"]
    assert "Words of Wisdom" not in script["text"]
    assert "能源价格怎么归因" in script["text"]
    assert "Michael Flynn" in script["text"]
    assert "接下来盯" not in script["text"]
    assert "watch_next" not in kinds
    assert script["segments"][-1]["kind"] == "show_close"
    assert script["segments"][-1]["duration_seconds"] <= 2.0
    assert 120 <= duration <= 180


def test_trump_plus_style_trims_unnecessary_closing_tail():
    posts = [
        {
            "post_id": "p1",
            "source_url": "https://truthsocial.com/@realDonaldTrump/posts/p1",
            "summary": "The all Republican Senators! Terminate the Filibuster, and PASS THE SAVE AMERICA ACT, including the Budget, and upcoming Debt Ceiling.",
        },
        {
            "post_id": "p2",
            "source_url": "https://truthsocial.com/@realDonaldTrump/posts/p2",
            "summary": "Congratulations to Alexander Kolodin for his great win in Arizona’s race for Secretary of State.",
        },
        {
            "post_id": "p3",
            "source_url": "https://truthsocial.com/@realDonaldTrump/posts/p3",
            "summary": "Effective August 1st, all Generic Drugs being brought into the United States will continue to have a tariff.",
        },
    ]

    script = TrumpPlusStyleGuide().build_script(posts, [{"verdict": "opinion"}], "目前缺乏足够公开证据")
    tail_duration = sum(
        float(segment["duration_seconds"])
        for segment in script["segments"]
        if segment["kind"] in {"safety", "show_close", "watch_next"}
    )

    assert "watch_next" not in {segment["kind"] for segment in script["segments"]}
    assert "接下来盯" not in script["text"]
    assert tail_duration <= 7.0
    assert script["segments"][-1]["kind"] == "show_close"


def test_trump_plus_style_handles_single_bessent_interview_without_truncated_english():
    post = {
        "post_id": "117041037772264187",
        "source_url": "https://truthsocial.com/@realDonaldTrump/117041037772264187",
        "summary": "Scott Bessent interviewed by Joe Kernen!",
        "topic": "source-reviewed public item",
    }

    script = TrumpPlusStyleGuide().build_script([post], [], "目前缺乏足够公开证据")
    total_duration = sum(float(segment["duration_seconds"]) for segment in script["segments"])

    assert script["title"] == "特朗普日更｜贝森特接受财经专访！"
    assert "Scott Bessent inte" not in script["text"]
    assert "司法、行政权" not in script["text"]
    assert "完整视频、文字稿" in script["text"]
    assert "不能靠标题补全" in script["text"]
    assert 120 <= total_duration <= 180
    assert any(source["type"] == "official_background" for source in script["sources"])


def test_trump_plus_style_handles_single_golf_video_without_truncated_english():
    post = {
        "post_id": "117257273512193853",
        "source_url": "https://truthsocial.com/@realDonaldTrump/117257273512193853",
        "summary": "Such a great golfer. Too bad I have very little time to play!!!",
        "topic": "source-reviewed public item",
    }

    script = TrumpPlusStyleGuide().build_script([post], [], "目前缺乏足够公开证据")
    report = ScriptReadabilityQA().review(script["text"])

    assert script["title"] == "特朗普日更｜今天只发高尔夫！"
    assert "高尔夫视频帖" in script["text"]
    assert "Such a great golfe" not in script["text"]
    assert "Such a great" not in script["title"]
    assert "不把轻内容解读成政策动作" in script["text"]
    assert report["blocking_errors"] == []


def test_platform_package_sources_include_evidence_archive_url():
    payload = {
        "script": {
            "sources": [
                {
                    "url": "https://truthsocial.com/@realDonaldTrump/123",
                    "post_id": "123",
                    "type": "post_or_archive",
                }
            ]
        },
        "evidence_packs": [
            {
                "evidence_items": [
                    {
                        "source_url": "https://truthsocial.com/@realDonaldTrump/123",
                        "archive_url": "https://trumpstruth.org/statuses/456",
                    }
                ]
            }
        ],
    }

    sources = PlatformPackageBuilder()._sources_with_archives(payload)

    assert sources[0]["archive_url"] == "https://trumpstruth.org/statuses/456"


def test_production_run_generates_topics_without_auto_select(monkeypatch, tmp_path):
    SessionLocal = _patch_production_job_db(monkeypatch)
    db = SessionLocal()
    try:
        _seed_post(db, promoted=True, post_id="promoted-topic-001")
    finally:
        db.close()

    report = production_daily_run.run(dry_run=False, output_root=tmp_path)
    run_dir = tmp_path / datetime.now().date().isoformat()
    assert (run_dir / "topic_selection_report.json").exists()
    assert (run_dir / "topic_summary.json").exists()
    assert report["brief_summary"] is None
    assert report["topic_summary"]["topic_count"] == 1
    assert report["topic_summary"]["auto_selected"] is False
    db = SessionLocal()
    try:
        topics = list(db.query(EditorialTopic).all())
        assert len(topics) == 1
        assert topics[0].status in {"pending", "needs_more_evidence"}
    finally:
        db.close()


def test_ops_summary_includes_editorial_counts(client):
    promote_manual_source(
        client,
        source_url="https://example.org/editorial/ops-001",
        excerpt="A reviewed public source describes a neutral ops dashboard topic.",
    )
    client.post("/editorial/topics/generate")
    response = client.get("/ops/summary")
    assert response.status_code == 200
    payload = response.json()
    assert "pending_topics" in payload
    assert "scheduled_topics_today" in payload
    assert "briefs_generated_from_calendar" in payload


def test_audit_log_records_topic_actions(client):
    promote_manual_source(
        client,
        source_url="https://example.org/editorial/audit-001",
        excerpt="A reviewed public source describes a neutral audit topic.",
    )
    topic = client.post("/editorial/topics/generate").json()["topics"][0]
    client.post(
        f"/editorial/topics/{topic['id']}/select",
        json={"reviewer_name": "Editor A", "reviewer_note": "selected for audit"},
    )
    client.post(
        "/editorial/calendar/schedule",
        json={"topic_id": topic["id"], "reviewer_name": "Editor A", "reviewer_note": "calendar audit"},
    )
    response = client.get("/ops/audit-log/export?format=json")
    actions = {log["action"] for log in response.json()["audit_logs"]}
    assert {"topic_generated", "topic_selected", "calendar_scheduled"}.issubset(actions)


def test_next_action_blocks_render_before_approval(client):
    brief = generate_sample_brief(client)
    response = client.get(f"/editorial/briefs/{brief['id']}/next-action")
    assert response.status_code == 200
    payload = response.json()
    assert payload["next_action"] == "await_human_approval"
    assert "generate_render_package" in payload["blocked_actions"]


def test_next_action_blocks_final_video_when_voice_qa_blocked(client):
    brief = generate_sample_brief(client)
    assert client.post(
        f"/briefs/{brief['id']}/approve",
        json={"reviewer_name": "Editor A", "reviewer_note": "approved before voice qa block test"},
    ).status_code == 200
    assert client.post(f"/briefs/{brief['id']}/render-package").status_code == 200
    assert client.post(f"/briefs/{brief['id']}/tts/generate", json={"provider": "local_stub", "voice": "neutral_zh"}).status_code == 200
    qa_path = Path("exports/tts") / f"brief_{brief['id']}" / "voice_qa_report.json"
    qa_path.write_text(json.dumps({"status": "blocked", "blocking_reasons": ["test_voice_policy_block"]}, ensure_ascii=False), encoding="utf-8")
    response = client.get(f"/editorial/briefs/{brief['id']}/next-action")
    assert response.status_code == 200
    payload = response.json()
    assert payload["next_action"] == "blocked"
    assert "voice_qa_blocked" in payload["blocking_reasons"]
    assert "generate_final_video" in payload["blocked_actions"]


def test_run_next_step_cannot_skip_evidence_gate(client):
    _, brief = generate_selected_topic_brief(client, source_url="https://example.org/editorial/evidence-gate")
    override = app.dependency_overrides[get_db]
    db_gen = override()
    db = next(db_gen)
    try:
        for claim in brief["claims"]:
            for pack in db.query(EvidencePack).filter(EvidencePack.claim_id == claim["id"]).all():
                db.delete(pack)
        db.commit()
    finally:
        db.close()
        db_gen.close()
    response = client.post(f"/editorial/briefs/{brief['id']}/run-next-step", json={})
    assert response.status_code == 200
    payload = response.json()
    assert payload["executed_action"] == "generate_evidence_pack"
    assert payload["next_action"]["next_action"] == "await_human_approval"


def test_run_next_step_cannot_auto_approve(client):
    _, brief = generate_selected_topic_brief(client, source_url="https://example.org/editorial/no-auto-approve")
    response = client.post(
        f"/editorial/briefs/{brief['id']}/run-next-step",
        json={"reviewer_name": "Editor A", "reviewer_note": "should not auto approve"},
    )
    assert response.status_code == 409
    assert "cannot auto approve" in str(response.json()["detail"])


def test_production_console_summary_returns_queues(client):
    _, brief = generate_selected_topic_brief(client, source_url="https://example.org/editorial/console-summary")
    response = client.get("/editorial/console/summary")
    assert response.status_code == 200
    payload = response.json()
    assert "source_review_queue" in payload["queues"]
    assert "editorial_topics" in payload["queues"]
    assert "briefs_awaiting_approval" in payload["queues"]
    assert str(brief["id"]) in payload["brief_next_actions"]
    page = client.get(f"/editorial/briefs/{brief['id']}/production-console")
    assert page.status_code == 200
    assert "Manual publish only" in page.text


def test_timeline_includes_audit_events(client):
    topic, brief = generate_selected_topic_brief(client, source_url="https://example.org/editorial/timeline")
    brief_timeline = client.get(f"/editorial/briefs/{brief['id']}/timeline")
    assert brief_timeline.status_code == 200
    brief_events = {event["event_type"] for event in brief_timeline.json()["timeline"]}
    assert "brief_generated_from_topic" in brief_events
    topic_timeline = client.get(f"/editorial/topics/{topic['id']}/timeline")
    assert topic_timeline.status_code == 200
    topic_events = {event["event_type"] for event in topic_timeline.json()["timeline"]}
    assert {"topic_generated", "topic_selected", "brief_generated_from_topic"} & topic_events


def test_start_production_creates_brief_only_for_selected_or_scheduled_topic(client):
    promote_manual_source(
        client,
        source_url="https://example.org/editorial/start-production",
        excerpt="A reviewed public source describes a neutral start production topic.",
    )
    topic = client.post("/editorial/topics/generate").json()["topics"][0]
    pending = client.post(
        f"/editorial/topics/{topic['id']}/start-production",
        json={"reviewer_name": "Editor A", "reviewer_note": "should be blocked while pending"},
    )
    assert pending.status_code == 409
    client.post(
        f"/editorial/topics/{topic['id']}/select",
        json={"reviewer_name": "Editor A", "reviewer_note": "selected for start production"},
    )
    started = client.post(
        f"/editorial/topics/{topic['id']}/start-production",
        json={"reviewer_name": "Editor A", "reviewer_note": "start selected production"},
    )
    assert started.status_code == 200
    assert started.json()["metadata_json"]["topic_id"] == topic["id"]


def test_rejected_topic_cannot_start_production(client):
    promote_manual_source(
        client,
        source_url="https://example.org/editorial/rejected-start",
        excerpt="A reviewed public source describes a neutral rejected production topic.",
    )
    topic = client.post("/editorial/topics/generate").json()["topics"][0]
    client.post(
        f"/editorial/topics/{topic['id']}/reject",
        json={"reviewer_name": "Editor A", "reviewer_note": "reject before start production"},
    )
    response = client.post(
        f"/editorial/topics/{topic['id']}/start-production",
        json={"reviewer_name": "Editor A", "reviewer_note": "should not start rejected topic"},
    )
    assert response.status_code == 409


def test_manual_publish_only_remains_enforced(client):
    brief, _ = generate_approved_final_video(client)
    platform = client.post(f"/briefs/{brief['id']}/platform-package")
    assert platform.status_code == 200
    response = client.post(f"/editorial/briefs/{brief['id']}/run-next-step", json={})
    assert response.status_code == 409
    assert "Manual publish only" in str(response.json()["detail"])


def test_viewer_cannot_mutate(client):
    response = client.post(
        "/sources/ingest/manual-url",
        json={
            "source_url": "https://example.org/roles/viewer-source",
            "archive_url": "https://example.org/roles/viewer-source/archive",
            "source_name": "viewer-source",
            "short_excerpt": "Viewer should not be able to mutate.",
        },
        headers=role_headers("view-only", "viewer"),
    )
    assert response.status_code == 403
    assert "not allowed" in response.json()["detail"]


def test_editor_can_select_topic_but_cannot_approve_brief(client):
    promote_manual_source(
        client,
        source_url="https://example.org/roles/editor-topic",
        excerpt="A reviewed public source describes an editor-selectable topic.",
    )
    topic = client.post("/editorial/topics/generate", headers=role_headers("ed", "editor")).json()["topics"][0]
    selected = client.post(
        f"/editorial/topics/{topic['id']}/select",
        json={"reviewer_name": "Editor", "reviewer_note": "editor selection allowed"},
        headers=role_headers("ed", "editor"),
    )
    assert selected.status_code == 200
    brief = generate_sample_brief(client)
    denied = client.post(
        f"/briefs/{brief['id']}/approve",
        json={"reviewer_name": "Editor", "reviewer_note": "editor cannot approve"},
        headers=role_headers("ed", "editor"),
    )
    assert denied.status_code == 403


def test_reviewer_can_approve_source_evidence_and_brief(client):
    ingest = client.post(
        "/sources/ingest/manual-url",
        json={
            "source_url": "https://example.org/roles/reviewer-source",
            "archive_url": "https://example.org/roles/reviewer-source/archive",
            "source_name": "reviewer-source",
            "short_excerpt": "Reviewer source approval target.",
        },
    )
    item_id = ingest.json()["id"]
    approved_source = client.post(
        f"/sources/review-queue/{item_id}/approve",
        json={"reviewer_name": "Reviewer", "reviewer_note": "reviewer can approve source"},
        headers=role_headers("rev", "reviewer"),
    )
    assert approved_source.status_code == 200

    brief = generate_sample_brief(client)
    claim = first_claim(brief, "fact")
    evidence = client.post(
        f"/claims/{claim['id']}/evidence/manual",
        json={
            "source_name": "Reviewer evidence",
            "source_url": "https://example.org/roles/evidence",
            "publisher_type": "official",
            "reliability_tier": "high",
            "terms_status": "allowed",
            "excerpt": "Short reviewed evidence excerpt.",
            "supports_claim": "supports",
            "confidence": 0.8,
            "reviewer_note": "reviewer attached evidence",
        },
        headers=role_headers("rev", "reviewer"),
    )
    assert evidence.status_code == 200
    approved_brief = client.post(
        f"/briefs/{brief['id']}/approve",
        json={"reviewer_name": "Reviewer", "reviewer_note": "reviewer can approve brief"},
        headers=role_headers("rev", "reviewer"),
    )
    assert approved_brief.status_code == 200


def test_producer_can_render_after_approval_but_cannot_approve(client):
    brief = generate_sample_brief(client)
    denied = client.post(
        f"/briefs/{brief['id']}/approve",
        json={"reviewer_name": "Producer", "reviewer_note": "producer cannot approve"},
        headers=role_headers("prod", "producer"),
    )
    assert denied.status_code == 403
    assert client.post(
        f"/briefs/{brief['id']}/approve",
        json={"reviewer_name": "Reviewer", "reviewer_note": "approved for producer render"},
        headers=role_headers("rev", "reviewer"),
    ).status_code == 200
    rendered = client.post(f"/briefs/{brief['id']}/render-package", headers=role_headers("prod", "producer"))
    assert rendered.status_code == 200


def test_admin_can_export_audit(client):
    response = client.get("/ops/audit-log/export?format=json", headers=role_headers("admin", "admin"))
    assert response.status_code == 200
    denied = client.get("/ops/audit-log/export?format=json", headers=role_headers("viewer", "viewer"))
    assert denied.status_code == 403


def test_same_user_cannot_create_and_approve_brief_when_policy_enabled(client):
    assert client.post("/ingest/manual", json={"path": "data/sample_posts.json"}, headers=role_headers("sam", "editor")).status_code == 200
    brief = client.post("/briefs/generate", json={"limit": 3}, headers=role_headers("sam", "editor")).json()
    denied = client.post(
        f"/briefs/{brief['id']}/approve",
        json={"reviewer_name": "Sam", "reviewer_note": "same user should be blocked"},
        headers=role_headers("sam", "reviewer"),
    )
    assert denied.status_code == 403
    assert "same_user" in denied.json()["detail"]


def test_run_next_step_respects_producer_role(client):
    brief = generate_sample_brief(client)
    assert client.post(
        f"/briefs/{brief['id']}/approve",
        json={"reviewer_name": "Reviewer", "reviewer_note": "approved for producer next step"},
        headers=role_headers("rev", "reviewer"),
    ).status_code == 200
    denied = client.post(f"/editorial/briefs/{brief['id']}/run-next-step", json={}, headers=role_headers("ed", "editor"))
    assert denied.status_code == 403
    allowed = client.post(f"/editorial/briefs/{brief['id']}/run-next-step", json={}, headers=role_headers("prod", "producer"))
    assert allowed.status_code == 200
    assert allowed.json()["executed_action"] == "generate_render_package"


def test_denied_action_returns_403(client):
    response = client.post("/editorial/topics/generate", headers=role_headers("viewer", "viewer"))
    assert response.status_code == 403


def test_approval_record_created(client):
    brief = generate_sample_brief(client)
    approved = client.post(
        f"/briefs/{brief['id']}/approve",
        json={"reviewer_name": "Reviewer", "reviewer_note": "approval record expected"},
        headers=role_headers("record-reviewer", "reviewer"),
    )
    assert approved.status_code == 200
    override = app.dependency_overrides[get_db]
    db_gen = override()
    db = next(db_gen)
    try:
        records = db.query(ApprovalRecord).filter(ApprovalRecord.entity_type == "brief", ApprovalRecord.entity_id == brief["id"]).all()
        assert any(record.action == "brief_approved" and record.actor == "record-reviewer" for record in records)
    finally:
        db.close()
        db_gen.close()


def test_production_cannot_start_with_header_stub(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("AUTH_MODE", "header_stub")
    monkeypatch.delenv("ALLOW_INSECURE_AUTH_STUB", raising=False)
    try:
        load_environment()
    except RuntimeError as exc:
        assert "header_stub" in str(exc)
    else:
        raise AssertionError("production header_stub should be rejected")


def test_staging_warns_or_blocks_insecure_header_stub(monkeypatch):
    monkeypatch.setenv("APP_ENV", "staging")
    monkeypatch.setenv("AUTH_MODE", "header_stub")
    monkeypatch.setenv("ALLOW_INSECURE_AUTH_STUB", "true")
    try:
        load_environment()
    except RuntimeError as exc:
        assert "local/test" in str(exc)
    else:
        raise AssertionError("staging header_stub should be rejected in Phase 2.4")


def test_health_security_reports_manual_publish_only(client):
    response = client.get("/health/security")
    assert response.status_code == 200
    payload = response.json()
    assert payload["manual_publish_only"] is True
    assert payload["platform_publish_api_enabled"] is False
    assert payload["truth_social_direct_scraper_enabled"] is False


def test_viewer_cannot_access_permissions_matrix(client):
    response = client.get("/admin/permissions/matrix", headers=role_headers("viewer", "viewer"))
    assert response.status_code == 403


def test_admin_can_access_permissions_matrix(client):
    response = client.get("/admin/permissions/matrix", headers=role_headers("admin", "admin"))
    assert response.status_code == 200
    matrix = response.json()["matrix"]
    assert matrix["admin"]["approve_brief"] is True
    assert matrix["editor"]["select_topic"] is True
    assert matrix["editor"]["approve_brief"] is False
    assert matrix["reviewer"]["approve_brief"] is True
    assert matrix["producer"]["render"] is True
    assert matrix["producer"]["approve_brief"] is False
    assert matrix["viewer"]["generate_brief"] is False
    assert Path(response.json()["docs_path"]).exists()


def test_request_id_appears_in_write_response_and_audit_log(client):
    request_id = "test-request-id-phase-23"
    response = client.post(
        "/sources/ingest/manual-url",
        json={
            "source_url": "https://example.org/phase23/request-id",
            "archive_url": "https://example.org/phase23/request-id/archive",
            "source_name": "phase23-request",
            "short_excerpt": "Request id audit test.",
        },
        headers={**role_headers("editor", "editor"), "X-Request-ID": request_id},
    )
    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == request_id
    audit = client.get("/ops/audit-log/export?format=json", headers=role_headers("admin", "admin")).json()["audit_logs"]
    assert any(log["request_id"] == request_id and log["after_state_hash"] for log in audit)


def test_audit_log_cannot_be_modified_or_deleted_through_api(client):
    response = client.post(
        "/sources/ingest/manual-url",
        json={
            "source_url": "https://example.org/phase23/audit-immutable",
            "archive_url": "https://example.org/phase23/audit-immutable/archive",
            "source_name": "phase23-audit",
            "short_excerpt": "Audit immutable test.",
        },
        headers=role_headers("editor", "editor"),
    )
    assert response.status_code == 200
    audit = client.get("/ops/audit-log/export?format=json", headers=role_headers("admin", "admin")).json()["audit_logs"][0]
    assert client.get(f"/admin/audit/{audit['id']}", headers=role_headers("admin", "admin")).status_code == 200
    assert client.put(f"/admin/audit/{audit['id']}", json={}, headers=role_headers("admin", "admin")).status_code == 405
    assert client.delete(f"/admin/audit/{audit['id']}", headers=role_headers("admin", "admin")).status_code == 405


def test_trace_manifest_exists_in_export_render_final_platform_packages(client):
    brief, _ = generate_approved_final_video(client)
    brief_id = brief["id"]
    render = client.get(f"/briefs/{brief_id}/render-package").json()
    assert (Path(render["output_dir"]) / "trace_manifest.json").exists()
    final = client.get(f"/briefs/{brief_id}/final-video").json()
    assert (Path(final["report_path"]).parent / "trace_manifest.json").exists()
    platform = client.post(f"/briefs/{brief_id}/platform-package")
    assert platform.status_code == 200
    platform_payload = platform.json()
    assert (Path(platform_payload["output_dir"]) / "trace_manifest.json").exists()
    with ZipFile(platform_payload["package_path"]) as archive:
        assert "trace_manifest.json" in archive.namelist()
    export_response = client.get(f"/briefs/{brief_id}/export-package")
    assert export_response.status_code == 200
    with ZipFile(io.BytesIO(export_response.content)) as archive:
        assert "trace_manifest.json" in archive.namelist()
        trace = json.loads(archive.read("trace_manifest.json"))
        assert trace["brief_id"] == brief_id
        assert trace["manual_publish_only"] is True


def test_invariant_checker_passes_normal_flow(client):
    brief, _ = generate_approved_final_video(client)
    assert client.post(f"/briefs/{brief['id']}/platform-package").status_code == 200
    response = client.get("/admin/invariants", headers=role_headers("admin", "admin"))
    assert response.status_code == 200
    assert response.json()["overall_status"] == "passed"


def test_invariant_checker_catches_unsafe_mocked_state(client):
    brief = generate_sample_brief(client)
    override = app.dependency_overrides[get_db]
    db_gen = override()
    db = next(db_gen)
    try:
        db.add(RenderPackage(brief_id=brief["id"], status="generated", output_dir="unsafe", manifest_path="unsafe/manifest.json"))
        db.commit()
    finally:
        db.close()
        db_gen.close()
    response = client.get("/admin/invariants", headers=role_headers("admin", "admin"))
    assert response.status_code == 200
    payload = response.json()
    assert payload["overall_status"] == "failed"
    assert any(item["id"] == "unapproved_brief_cannot_render" and not item["passed"] for item in payload["checks"])


def test_staging_smoke_runs_successfully_in_test_mode(tmp_path):
    output = tmp_path / "staging_smoke_report.json"
    result = subprocess.run(
        [sys.executable, "scripts/staging_smoke.py", "--base-url", "testclient://local", "--test-mode", "--output", str(output)],
        cwd=Path.cwd(),
        text=True,
        capture_output=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["status"] == "passed"
    assert report["manual_publish_only"] is True
    assert report["platform_action"] == "generate_platform_package"


def test_header_stub_creates_current_user_context_in_local_test(client):
    response = client.get("/workspaces/current", headers=role_headers("phase24-editor", "editor"))
    assert response.status_code == 200
    payload = response.json()
    assert payload["current_user"]["username"] == "phase24-editor"
    assert payload["current_user"]["role"] == "editor"
    assert payload["current_user"]["auth_mode"] == "header_stub"
    assert payload["current_user"]["is_stub"] is True
    assert payload["workspace"]["slug"] == "daily-truth-brief-dev"


def test_default_workspace_exists(client):
    response = client.get("/workspaces/current")
    assert response.status_code == 200
    workspace = response.json()["workspace"]
    assert workspace["slug"] == "daily-truth-brief-dev"
    override = app.dependency_overrides[get_db]
    db_gen = override()
    db = next(db_gen)
    try:
        stored = db.query(Workspace).filter(Workspace.slug == "daily-truth-brief-dev").one()
        assert stored.status == "active"
    finally:
        db.close()
        db_gen.close()


def test_write_operation_records_workspace_id_in_audit(client):
    response = client.post(
        "/sources/ingest/manual-url",
        json={
            "source_url": "https://example.org/phase24/workspace-audit",
            "archive_url": "https://example.org/phase24/workspace-audit/archive",
            "source_name": "phase24-workspace-audit",
            "short_excerpt": "Workspace id audit test.",
        },
        headers={**role_headers("phase24-editor", "editor"), "X-Request-ID": "phase24-request"},
    )
    assert response.status_code == 200
    audit = client.get("/ops/audit-log/export?format=json", headers=role_headers("phase24-admin", "admin")).json()["audit_logs"]
    assert any(log["action"] == "ingest_manual_url" and log["workspace_id"] and log["request_id"] == "phase24-request" for log in audit)


def test_current_workspace_endpoint_works(client):
    response = client.get("/workspaces/current", headers=role_headers("workspace-viewer", "viewer"))
    assert response.status_code == 200
    assert response.json()["workspace"]["status"] == "active"


def test_viewer_cannot_create_invite(client):
    response = client.post(
        "/workspaces/current/invites",
        json={"email_or_name": "viewer-attempt", "role": "editor"},
        headers=role_headers("viewer", "viewer"),
    )
    assert response.status_code == 403


def test_admin_can_create_and_revoke_invite(client):
    create = client.post(
        "/workspaces/current/invites",
        json={"email_or_name": "new-reviewer@example.test", "role": "reviewer"},
        headers=role_headers("workspace-admin", "admin"),
    )
    assert create.status_code == 200
    payload = create.json()
    assert payload["status"] == "pending"
    assert payload["role"] == "reviewer"
    revoke = client.post(
        f"/workspaces/current/invites/{payload['id']}/revoke",
        headers=role_headers("workspace-admin", "admin"),
    )
    assert revoke.status_code == 200
    assert revoke.json()["status"] == "revoked"


def test_admin_can_create_and_revoke_api_token(client):
    create = client.post(
        "/workspaces/current/api-tokens",
        json={"name": "staging-placeholder", "scopes": ["audit:read"]},
        headers=role_headers("workspace-admin", "admin"),
    )
    assert create.status_code == 200
    payload = create.json()
    assert payload["status"] == "active"
    assert payload["token_auth_active"] is False
    revoke = client.post(
        f"/workspaces/current/api-tokens/{payload['id']}/revoke",
        headers=role_headers("workspace-admin", "admin"),
    )
    assert revoke.status_code == 200
    assert revoke.json()["status"] == "revoked"


def test_workspace_isolation_prevents_reading_other_workspace_resources(client):
    default_brief = generate_sample_brief(client)
    other_workspace_id = 999
    response = client.get(
        f"/briefs/{default_brief['id']}",
        headers={**role_headers("other-admin", "admin"), "X-Workspace-ID": str(other_workspace_id)},
    )
    assert response.status_code == 404


def test_trace_manifest_includes_workspace_id(client):
    brief, _ = generate_approved_final_video(client)
    export_response = client.get(f"/briefs/{brief['id']}/export-package")
    assert export_response.status_code == 200
    with ZipFile(io.BytesIO(export_response.content)) as archive:
        trace = json.loads(archive.read("trace_manifest.json"))
    assert trace["workspace_id"] == brief["metadata_json"]["workspace_id"]
    assert trace["workspace_slug"] == "daily-truth-brief-dev"


def test_approved_source_can_promote_to_evidence(client):
    response = client.post(
        "/sources/ingest/manual-url",
        json={
            "source_url": "https://example.org/phase25/evidence-source",
            "archive_url": "https://example.org/phase25/evidence-source/archive",
            "source_name": "phase25-evidence-source",
            "short_excerpt": "Reviewed source excerpt for evidence promotion.",
        },
    )
    item = response.json()
    assert client.post(
        f"/sources/review-queue/{item['id']}/approve",
        json={"reviewer_name": "Reviewer", "reviewer_note": "approved source"},
    ).status_code == 200
    promoted = client.post(
        f"/sources/review-queue/{item['id']}/promote-to-evidence",
        json={"reviewer_name": "Reviewer", "reviewer_note": "promote evidence"},
    )
    assert promoted.status_code == 200
    evidence = promoted.json()["evidence_item"]
    assert evidence["source_review_item_id"] == item["id"]
    assert evidence["human_status"] == "approved"
    assert evidence["workspace_id"]


def test_pending_rejected_blocked_source_cannot_promote_to_evidence(client):
    pending = client.post(
        "/sources/ingest/manual-url",
        json={"source_url": "https://example.org/phase25/pending", "source_name": "pending", "short_excerpt": "Pending source."},
    ).json()
    denied = client.post(
        f"/sources/review-queue/{pending['id']}/promote-to-evidence",
        json={"reviewer_name": "Reviewer", "reviewer_note": "not approved"},
    )
    assert denied.status_code == 409

    rejected = client.post(
        "/sources/ingest/manual-url",
        json={"source_url": "https://example.org/phase25/rejected", "source_name": "rejected", "short_excerpt": "Rejected source."},
    ).json()
    assert client.post(
        f"/sources/review-queue/{rejected['id']}/reject",
        json={"reviewer_name": "Reviewer", "reviewer_note": "reject"},
    ).status_code == 200
    denied = client.post(
        f"/sources/review-queue/{rejected['id']}/promote-to-evidence",
        json={"reviewer_name": "Reviewer", "reviewer_note": "rejected"},
    )
    assert denied.status_code == 409

    blocked = client.post(
        "/sources/ingest/manual-url",
        json={"source_url": "https://truthsocial.com/@sample/posts/phase25", "source_name": "blocked", "short_excerpt": "Blocked direct source."},
    ).json()
    assert client.post(
        f"/sources/review-queue/{blocked['id']}/approve",
        json={"reviewer_name": "Reviewer", "reviewer_note": "attempt"},
    ).status_code == 200
    denied = client.post(
        f"/sources/review-queue/{blocked['id']}/promote-to-evidence",
        json={"reviewer_name": "Reviewer", "reviewer_note": "blocked"},
    )
    assert denied.status_code == 409


def test_only_approved_evidence_can_link_to_claim(client):
    brief = generate_sample_brief(client)
    claim = first_claim(brief, "fact")
    item = client.post(
        "/sources/ingest/manual-url",
        json={
            "source_url": "https://example.org/phase25/link-rejected",
            "archive_url": "https://example.org/phase25/link-rejected/archive",
            "source_name": "link-rejected",
            "short_excerpt": "Evidence that will be rejected.",
        },
    ).json()
    assert client.post(f"/sources/review-queue/{item['id']}/approve", json={"reviewer_name": "Reviewer", "reviewer_note": "approve"}).status_code == 200
    evidence = client.post(f"/sources/review-queue/{item['id']}/promote-to-evidence", json={"reviewer_name": "Reviewer", "reviewer_note": "promote"}).json()["evidence_item"]
    assert client.post(f"/evidence/{evidence['id']}/reject", json={"reviewer_name": "Reviewer", "reviewer_note": "reject evidence"}).status_code == 200
    link = client.post(
        f"/claims/{claim['id']}/evidence-links",
        json={"evidence_item_id": evidence["id"], "support_type": "supports", "confidence": "high"},
    )
    assert link.status_code == 409


def test_cross_workspace_evidence_link_blocked(client):
    brief = generate_sample_brief(client)
    claim = first_claim(brief, "fact")
    override = app.dependency_overrides[get_db]
    db_gen = override()
    db = next(db_gen)
    try:
        other = Workspace(name="Other Workspace", slug="other-phase25", status="active")
        db.add(other)
        db.flush()
        evidence = EvidenceItem(
            workspace_id=other.id,
            evidence_type="manual_note",
            title="Other workspace evidence",
            source_name="other",
            source_url="https://example.org/other",
            excerpt="Other workspace excerpt.",
            summary="Other workspace summary.",
            reliability_score=80,
            terms_status="allowed",
            human_status="approved",
            created_by="other",
        )
        db.add(evidence)
        db.commit()
        evidence_id = evidence.id
    finally:
        db.close()
        db_gen.close()
    link = client.post(
        f"/claims/{claim['id']}/evidence-links",
        json={"evidence_item_id": evidence_id, "support_type": "supports", "confidence": "high"},
    )
    assert link.status_code == 404


def test_fact_claim_without_evidence_blocks_approval(client):
    post = promote_manual_source(
        client,
        source_url="https://example.org/phase25/no-evidence-fact",
        excerpt="A reviewed public source states a factual policy claim for gate testing.",
        source_name="phase25-no-evidence",
    )
    brief = client.post("/briefs/generate", json={"limit": 2, "post_ids": [post["id"]], "production_only": True}).json()
    assert brief["fact_check_quality_gate"]["status"] == "blocked"
    approval = client.post(f"/briefs/{brief['id']}/approve", json={"reviewer_name": "Reviewer", "reviewer_note": "should block"})
    assert approval.status_code == 409
    assert "Fact-check quality gate" in str(approval.json()["detail"])


def test_high_risk_claim_with_insufficient_evidence_blocks_approval(client):
    item = client.post(
        "/sources/ingest/manual-url",
        json={
            "source_url": "https://example.org/phase25/high-risk",
            "archive_url": "https://example.org/phase25/high-risk/archive",
            "source_name": "phase25-high-risk",
            "short_excerpt": "A public source accuse opponents of illegal election conduct.",
        },
    ).json()
    assert client.post(f"/sources/review-queue/{item['id']}/approve", json={"reviewer_name": "Reviewer", "reviewer_note": "approve"}).status_code == 200
    promoted = client.post(f"/sources/review-queue/{item['id']}/promote-to-post-and-evidence", json={"reviewer_name": "Reviewer", "reviewer_note": "promote"}).json()
    brief = client.post("/briefs/generate", json={"limit": 2, "post_ids": [promoted["post"]["id"]], "production_only": True}).json()
    claim = first_claim(brief, "accusation")
    link = client.post(
        f"/claims/{claim['id']}/evidence-links",
        json={"evidence_item_id": promoted["evidence_item"]["id"], "support_type": "supports", "confidence": "medium"},
    )
    assert link.status_code == 200
    refreshed = client.post(f"/briefs/{brief['id']}/evidence-pack/generate")
    assert refreshed.status_code == 200
    approval = client.post(f"/briefs/{brief['id']}/approve", json={"reviewer_name": "Reviewer", "reviewer_note": "insufficient high risk evidence"})
    assert approval.status_code == 409
    assert approval.json()["detail"]["fact_check_quality_gate"]["status"] == "blocked"


def test_opinion_claim_can_pass_without_evidence(client):
    post = promote_manual_source(
        client,
        source_url="https://example.org/phase25/opinion",
        excerpt="A reviewed public source says a court decision is important for public discussion.",
        source_name="phase25-opinion",
    )
    brief = client.post("/briefs/generate", json={"limit": 2, "post_ids": [post["id"]], "production_only": True}).json()
    assert first_claim(brief, "opinion")
    approval = client.post(f"/briefs/{brief['id']}/approve", json={"reviewer_name": "Reviewer", "reviewer_note": "opinion can pass"})
    assert approval.status_code == 200


def test_script_writer_does_not_assert_unsupported_claim_as_fact():
    script = ScriptWriter().write(
        [{"source_url": "https://example.org/source", "post_id": "p1", "topic": "test", "summary": "A factual claim."}],
        [{"claim_id": 1, "verdict": "unsupported"}],
    )
    assert "缺乏足够公开证据" in script["text"]
    assert "公开资料显示" not in script["text"]


def test_platform_package_includes_evidence_summary_and_gate_report(client):
    brief, _ = generate_approved_final_video(client)
    platform = client.post(f"/briefs/{brief['id']}/platform-package")
    assert platform.status_code == 200
    payload = platform.json()
    assert payload["evidence_summary"] is not None
    assert payload["fact_check_quality_gate"]["status"] in {"passed", "warning"}
    output_dir = Path(payload["output_dir"])
    assert (output_dir / "evidence_summary.json").exists()
    assert (output_dir / "fact_check_quality_gate.json").exists()
    with ZipFile(payload["package_path"]) as archive:
        assert "evidence_summary.json" in archive.namelist()
        assert "fact_check_quality_gate.json" in archive.namelist()


def test_trace_manifest_includes_evidence_ids_and_gate_status(client):
    brief, _ = generate_approved_final_video(client)
    export_response = client.get(f"/briefs/{brief['id']}/export-package")
    assert export_response.status_code == 200
    with ZipFile(io.BytesIO(export_response.content)) as archive:
        trace = json.loads(archive.read("trace_manifest.json"))
    assert "evidence_item_ids" in trace
    assert "claim_evidence_link_ids" in trace
    assert trace["fact_check_quality_gate_status"] in {"passed", "warning"}


def test_pilot_input_template_validates():
    payload = json.loads(Path("data/pilot/pilot_input_template.json").read_text(encoding="utf-8"))
    assert payload["sources"]
    required = {
        "source_name",
        "source_url",
        "archive_url",
        "retrieved_at",
        "short_excerpt",
        "source_type",
        "topic_hint",
        "why_it_matters",
        "operator_note",
    }
    assert required.issubset(payload["sources"][0])
    assert len(payload["sources"][0]["short_excerpt"]) <= 500


def test_pilot_runner_refuses_auto_approve_in_staging(monkeypatch, tmp_path):
    from scripts import pilot_run

    input_path = tmp_path / "pilot_input.json"
    input_path.write_text(
        json.dumps(
            {
                "sources": [
                    {
                        "source_name": "real-source",
                        "source_url": "https://example.org/pilot/source",
                        "archive_url": "https://example.org/pilot/archive",
                        "retrieved_at": "2026-06-12T12:00:00Z",
                        "short_excerpt": "Short reviewed source excerpt.",
                        "source_type": "manual_note",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    def fake_request_json(base_url, method, path, *, role, user, workspace=None, body=None):
        return {
            "status_code": 200,
            "body": {"app_env": "staging", "manual_publish_only": True, "platform_publish_api_enabled": False},
            "request_id": "pilot-test",
        }

    monkeypatch.setattr(pilot_run, "request_json", fake_request_json)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "pilot_run.py",
            "--base-url",
            "http://testserver",
            "--input",
            str(input_path),
            "--auto-approve-sources-for-local-test",
        ],
    )
    with pytest.raises(SystemExit) as exc:
        pilot_run.main()
    assert "only allowed" in str(exc.value)


def test_evidence_link_suggester_returns_suggestions_without_auto_approval(client):
    _, brief = generate_selected_topic_brief(client, source_url="https://example.org/pilot/suggestion-brief")
    claim = first_claim(brief)
    with next(app.dependency_overrides[get_db]()) as db:
        evidence = EvidenceItem(
            workspace_id=1,
            post_id=claim["post_id"] if "post_id" in claim else None,
            evidence_type="public_archive",
            title="Infrastructure coordination source",
            source_name="pilot-suggestion-source",
            source_url="https://example.org/pilot/suggestion-source",
            archive_url="https://example.org/pilot/suggestion-source/archive",
            excerpt="A reviewed public source describes infrastructure coordination.",
            summary="A reviewed public source describes infrastructure coordination.",
            reliability_score=80,
            terms_status="manual_review_required",
            human_status="approved",
            created_by="test",
            reviewed_by="test",
        )
        db.add(evidence)
        db.commit()
        db.refresh(evidence)
        brief_obj = db.get(BriefScript, brief["id"])
        suggestions = EvidenceLinkSuggester().suggest_for_brief(db, brief_obj)
    assert suggestions["auto_approved"] is False
    assert suggestions["suggestions"]
    assert all("requires_manual_confirmation" in item for item in suggestions["suggestions"])


def test_editorial_qa_report_includes_coverage_and_risk_notes(client, tmp_path):
    brief, _ = generate_approved_final_video(client)
    platform = client.post(f"/briefs/{brief['id']}/platform-package").json()
    report = EditorialQAReporter(base_dir=tmp_path).build(client.get(f"/briefs/{brief['id']}").json(), platform)
    qa = report["editorial_qa_report"]
    assert "evidence_coverage_rate" in qa
    assert "script_risk_notes" in qa
    assert qa["manual_publish_checklist_status"] == "required"


def test_pilot_report_markdown_generated(client, tmp_path):
    brief, _ = generate_approved_final_video(client)
    report = EditorialQAReporter(base_dir=tmp_path).build(client.get(f"/briefs/{brief['id']}").json(), None)
    assert Path(report["pilot_report_path"]).exists()
    assert "Pilot Production Report" in Path(report["pilot_report_path"]).read_text(encoding="utf-8")


def test_pilot_flow_can_produce_final_video_and_platform_package_in_local_test(tmp_path):
    input_path = tmp_path / "pilot_input.json"
    output_path = tmp_path / "pilot_run_report.json"
    input_path.write_text(
        json.dumps(
            {
                "sources": [
                    {
                        "source_name": "pilot-official-note",
                        "source_url": "https://example.org/pilot/official-note",
                        "archive_url": "https://example.org/pilot/official-note/archive",
                        "retrieved_at": "2026-06-12T12:00:00Z",
                        "short_excerpt": "A reviewed public note describes infrastructure coordination for neutral coverage.",
                        "source_type": "official_doc",
                        "topic_hint": "Infrastructure coordination",
                        "why_it_matters": "Useful for a neutral pilot brief.",
                        "operator_note": "Prepared for local pilot test.",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            sys.executable,
            "scripts/pilot_run.py",
            "--base-url",
            "testclient://local",
            "--input",
            str(input_path),
            "--output",
            str(output_path),
            "--auto-approve-sources-for-local-test",
            "--auto-link-evidence-for-local-test",
        ],
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stderr or result.stdout
    report = json.loads(output_path.read_text(encoding="utf-8"))
    assert report["status"] == "passed"
    assert Path(report["final_video"]["video_path"]).exists()
    assert Path(report["platform_package"]["package_path"]).exists()
    assert Path(report["editorial_qa_report_path"]).exists()
    assert Path(report["pilot_report_path"]).exists()
    assert report["manual_publish_only"] is True


def test_fact_check_quality_gate_blocked_pilot_cannot_approve(client):
    _, brief = generate_selected_topic_brief(client, source_url="https://example.org/pilot/blocked-gate")
    client.post(f"/briefs/{brief['id']}/evidence-pack/generate")
    approval = client.post(
        f"/briefs/{brief['id']}/approve",
        json={"reviewer_name": "Reviewer", "reviewer_note": "should fail missing evidence"},
    )
    assert approval.status_code == 409
    assert "quality gate" in json.dumps(approval.json(), ensure_ascii=False)
    assert client.post(f"/briefs/{brief['id']}/platform-package").status_code == 409


def test_manual_publish_only_remains_true(client):
    response = client.get("/health/security")
    assert response.status_code == 200
    payload = response.json()
    assert payload["manual_publish_only"] is True
    assert payload["platform_publish_api_enabled"] is False


def test_create_pilot_input_validates_required_fields(tmp_path):
    from scripts.create_pilot_input import validate_source

    with pytest.raises(ValueError):
        validate_source({"source_name": "", "source_url": "https://example.org/source", "short_excerpt": "short", "source_type": "manual_note"})
    with pytest.raises(ValueError):
        validate_source(
            {
                "source_name": "real source",
                "source_url": "https://example.org/source",
                "short_excerpt": "x" * 501,
                "source_type": "manual_note",
            }
        )
    output = tmp_path / "pilot_input.json"
    result = subprocess.run(
        [
            sys.executable,
            "scripts/create_pilot_input.py",
            "--output",
            str(output),
            "--source-name",
            "real source",
            "--source-url",
            "https://example.org/source",
            "--archive-url",
            "https://example.org/archive/source",
            "--short-excerpt",
            "Short human-entered excerpt.",
            "--source-type",
            "manual_note",
            "--topic-hint",
            "Topic",
            "--why-it-matters",
            "Neutral relevance.",
            "--operator-note",
            "Operator reviewed.",
            "--yes",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["sources"][0]["source_name"] == "real source"
    assert payload["operator_checklist"]


def test_video_template_yaml_loads():
    config = yaml.safe_load(Path("app/config/video_template.yaml").read_text(encoding="utf-8"))
    assert config["aspect_ratio"] == "16:9"
    assert config["resolution"]["width"] == 1920
    assert config["resolution"]["height"] == 1080
    assert config["subtitle_max_chars"] > 0
    assert config["timing_mode"] == "speech_boundary_locked"
    assert config["tts_rate"] == "+15%"
    assert config["subtitle_audio_sync_tolerance_seconds"] <= 0.2
    assert config["require_word_boundaries_for_edge_tts"] is True
    assert config["show_ai_label"] is True
    assert config["show_corner_compliance_label"] is False
    assert config["show_corner_source_label"] is False
    assert config["show_source_on_final_card"] is True
    assert config["show_compliance_on_final_card"] is True
    assert config["show_lower_caption_text"] is False


def test_card_renderer_does_not_emit_corner_labels_on_main_cards(tmp_path):
    payload = {
        "title": "特朗普日更｜测试",
        "script": {"sources": [{"url": "https://example.org/source-1"}, {"url": "https://example.org/source-2"}]},
        "ranked_posts": [{"summary": "测试主线"}],
        "fact_checks": [{"verdict": "unclear"}],
    }
    cards = CardRenderer(
        template_config={
            "show_source_numbers": True,
            "show_corner_compliance_label": False,
            "show_corner_source_label": False,
        }
    ).render_cards(payload, tmp_path)
    main_cards = [card for card in cards if not card["is_sources_card"]]
    assert main_cards
    assert all(card["corner_label_text"] is None for card in main_cards)


def test_card_renderer_creates_ai_trump_portrait_cover(tmp_path):
    payload = {
        "title": "特朗普日更｜预算法案继续施压！亚利桑那州务卿背书！",
        "script": {"sources": [{"url": "https://truthsocial.com/@realDonaldTrump/116984230117651831"}]},
        "ranked_posts": [
            {
                "summary": "Terminate the Filibuster and PASS THE SAVE AMERICA ACT including the Budget. Congratulations to Alexander Kolodin for his great win and proven winner status.",
                "topic": "source-reviewed public item",
                "published_at": "2026-07-26T03:48:11+00:00",
            }
        ],
        "fact_checks": [{"verdict": "unclear"}],
    }
    cards = CardRenderer().render_cards(payload, tmp_path)
    cover = next(card for card in cards if card["filename"] == "cover.png")
    cover_path = Path(cover["path"])

    assert cover["scene_type"] == "ai_portrait_cover"
    assert cover["cover_mood"] == "conflict"
    assert CardRenderer()._cover_headline_lines(payload["title"]) == ["预算法案继续施压", "亚利桑那州务卿背书"]
    assert cover_path.exists()
    with Image.open(cover_path) as image:
        assert image.size == (1920, 1080)
        assert image.getbbox() is not None


def test_platform_copy_prefers_ai_cover_and_hot_title_options():
    payload = {
        "title": "特朗普日更｜预算法案继续施压！亚利桑那州务卿背书！",
        "script": {
            "title": "特朗普日更｜预算法案继续施压！亚利桑那州务卿背书！",
            "sources": [{"url": "https://truthsocial.com/@realDonaldTrump/116984230117651831", "type": "post_or_archive"}],
        },
        "ranked_posts": [{"summary": "预算与州级选举背书", "topic": "source-reviewed public item"}],
        "fact_checks": [{"verdict": "unclear"}],
    }
    profile = {"title_max_chars": 80, "description_max_chars": 1000, "tag_max_count": 8}
    copy = PlatformCopyGenerator().generate("bilibili", profile, payload, {"video_path": "final_video.mp4"})

    assert copy["title_options"][0].startswith("特朗普日更｜预算法案继续施压")
    assert any("特朗普不只是发帖" in title for title in copy["title_options"])
    assert any("别分开看" in title or "味道就变了" in title for title in copy["title_options"])
    assert copy["traffic_strategy"]["recommended_title"]
    assert "反差" in copy["traffic_strategy"]["positioning"]
    assert "Use cover.png first" in copy["cover_selection"]
    assert "not a real photo" in copy["cover_selection"]


def test_platform_copy_and_published_title_fallback_to_chinese_narration():
    payload = {
        "title": "A reviewed public item",
        "script": {
            "title": "",
            "text": "特朗普每日更新。先看这条，预算法案继续施压。他感谢众议院共和党人。",
            "segments": [
                {"text": "特朗普每日更新。"},
                {"text": "先看这条，预算法案继续施压。他感谢众议院共和党人。"},
            ],
            "sources": [{"url": "https://truthsocial.com/@realDonaldTrump/116984230117651831", "type": "post_or_archive"}],
        },
        "metadata_json": {"target_date": "2026-09-04"},
        "ranked_posts": [{"summary": "A reviewed public item", "topic": "source-reviewed public item"}],
        "fact_checks": [{"verdict": "unclear"}],
    }
    profile = {"title_max_chars": 80, "description_max_chars": 1000, "tag_max_count": 8}

    copy = PlatformCopyGenerator().generate("bilibili", profile, payload, {"video_path": "final_video.mp4"})
    dated_title = PublishedOutputOrganizer().dated_title(payload, "2026-09-04")

    assert copy["title_options"][0] == "特朗普日更｜2026年9月4日｜预算法案继续施压"
    assert dated_title == "特朗普日更｜2026年9月4日｜预算法案继续施压"
    assert "A reviewed public" not in copy["title_options"][0]
    assert "A reviewed public" not in copy["description"]


def test_published_output_organizer_writes_single_bilibili_upload_info(tmp_path):
    platform_dir = tmp_path / "platform"
    platform_dir.mkdir()
    Image.new("RGB", (1920, 1080), color=(12, 18, 30)).save(platform_dir / "cover.png")
    (platform_dir / "final_video.mp4").write_bytes(b"video")
    (platform_dir / "platform_package.zip").write_bytes(b"legacy zip")
    (platform_dir / "bilibili.json").write_text(
        json.dumps(
            {
                "platform": "bilibili",
                "title_options": ["旧标题会被日期标题覆盖", "备选标题"],
                "description": "简介正文\nSources:\nS1: https://example.com",
                "pinned_comment": "置顶评论正文",
                "source_disclosure": "Sources:\nS1: https://example.com",
                "ai_disclosure": "AI 辅助整理 / 人工审核。",
                "tags": ["公开信息整理", "国际新闻"],
                "traffic_strategy": {
                    "recommended_title": "今天这几条别分开看",
                    "positioning": "用反差、疑问和具体事件提高首屏点击。",
                    "cover_text_style": "大字只放一个矛盾点。",
                    "opening_hook": "先确认原帖，再拆为什么值得讲。",
                },
                "manual_publish_checklist": ["确认视频和封面。"],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    final_dir = tmp_path / "final"
    final_dir.mkdir()
    (final_dir / "render_report.json").write_text(json.dumps({"subtitles_burned": True}), encoding="utf-8")
    payload = {
        "id": 99,
        "title": "圣墓教堂！油价和伊朗！PPI通胀",
        "metadata_json": {"target_date": "2026-09-07"},
        "script": {"text": "脚本正文"},
        "ranked_posts": [],
    }

    result = PublishedOutputOrganizer(base_dir=tmp_path / "published").archive(
        payload,
        {"video_path": str(platform_dir / "final_video.mp4"), "report_path": str(final_dir / "render_report.json"), "duration_seconds": 159.5},
        platform_dir,
        publish_date="2026-09-07",
    )

    output_dir = Path(result["output_dir"])
    publish_dir = output_dir / "publish_package"
    supporting_dir = output_dir / "supporting_files"
    upload_info = (publish_dir / "bilibili_upload_info.txt").read_text(encoding="utf-8")
    assert "标题：特朗普日更｜2026年9月7日｜圣墓教堂！油价和伊朗！PPI通胀" in upload_info
    assert "视频：final_video.mp4" in upload_info
    assert "封面：cover.png" in upload_info
    assert "首页推荐封面：cover_home_4x3.png（4:3）" in upload_info
    assert "字幕备份：../supporting_files/subtitles.srt（如需单独上传）" in upload_info
    assert "标签：公开信息整理、国际新闻" in upload_info
    assert "## 流量包装建议" in upload_info
    assert "推荐标题：今天这几条别分开看" in upload_info
    assert "封面策略：大字只放一个矛盾点。" in upload_info
    assert "简介正文" in upload_info
    assert "来源：" in upload_info
    assert "仅人工发布：" in upload_info
    assert "置顶评论正文" in upload_info
    assert sorted(path.name for path in publish_dir.iterdir()) == [
        "bilibili_upload_info.txt",
        "cover.png",
        "cover_home_4x3.png",
        "final_video.mp4",
    ]
    assert (supporting_dir / "bilibili.json").is_file()
    assert (supporting_dir / "script.txt").read_text(encoding="utf-8") == "脚本正文"
    assert (supporting_dir / "render_report.json").is_file()
    assert json.loads((supporting_dir / "bilibili.json").read_text(encoding="utf-8"))["home_cover_path"] == "cover_home_4x3.png"
    metadata = json.loads((supporting_dir / "metadata.json").read_text(encoding="utf-8"))
    assert metadata["publish_package_dir"].endswith("publish_package")
    assert metadata["supporting_files_dir"].endswith("supporting_files")
    assert not (output_dir / "final_video.mp4").exists()
    assert not (output_dir / "bilibili_upload_info.txt").exists()
    with Image.open(publish_dir / "cover_home_4x3.png") as home_cover:
        assert home_cover.size == (1600, 1200)
    for obsolete in [
        "bilibili_title.txt",
        "bilibili_description.txt",
        "bilibili_tags.txt",
        "bilibili_pinned_comment.txt",
        "platform_package.zip",
    ]:
        assert not (output_dir / obsolete).exists()


def test_sources_card_contains_source_and_compliance_summary(tmp_path):
    payload = {
        "title": "特朗普日更｜测试",
        "script": {"sources": [{"url": "https://truthsocial.com/@realDonaldTrump/123456789012"}]},
        "ranked_posts": [{"summary": "测试主线"}],
        "fact_checks": [{"verdict": "unclear"}],
    }
    cards = CardRenderer().render_cards(payload, tmp_path)
    sources_card = next(card for card in cards if card["is_sources_card"])
    assert sources_card["contains_source_summary"] is True
    assert sources_card["contains_compliance_summary"] is True
    text = CardRenderer()._sources_text(payload["script"]["sources"])
    assert "公开信息整理与 AI 辅助解析" in text
    assert "非真实新闻截图" in text
    assert "S1:" in text


def test_subtitle_generator_creates_non_empty_srt_from_narration(tmp_path):
    segments = [
        {"index": 1, "text": "特朗普日更。今天三个信号同时出现。", "duration_seconds": 4.0},
        {"index": 2, "text": "司法转向，安全加码，公共符号重塑。", "duration_seconds": 5.0},
    ]
    result = SubtitleGenerator(max_chars=20).generate(
        "\n".join(segment["text"] for segment in segments),
        tmp_path,
        duration_target_seconds=9,
        script_segments=segments,
    )
    srt = Path(result["srt_path"]).read_text(encoding="utf-8")
    items = json.loads(Path(result["json_path"]).read_text(encoding="utf-8"))
    assert "00:00:00,000 -->" in srt
    assert items
    assert all(item["text"] for item in items)
    assert all("source_segment" in item for item in items)
    assert items[0]["start_seconds"] == 0
    assert items[-1]["end_seconds"] == 9
    assert all(item["end_seconds"] > item["start_seconds"] for item in items)
    assert all(items[index]["start_seconds"] >= items[index - 1]["end_seconds"] for index in range(1, len(items)))
    assert not [item for item in items if item["text"].strip() in "。，！？!?"]


def test_trump_plus_style_uses_varied_daily_brief_language():
    posts = [
        {
            "source_url": "https://truthsocial.com/@realDonaldTrump/1",
            "post_id": "1",
            "summary": "Justin Gaethje after his Big Victory, and attaining the UFC World Championship, at the front door of the White House.",
        },
        {
            "source_url": "https://truthsocial.com/@realDonaldTrump/2",
            "post_id": "2",
            "summary": "My father, grandparents, uncle, and aunt!",
        },
        {
            "source_url": "https://truthsocial.com/@realDonaldTrump/3",
            "post_id": "3",
            "summary": "My father and mentor, Fred C. Trump!",
        },
    ]
    script = TrumpPlusStyleGuide().build_script(posts, [], "目前缺乏足够公开证据")
    segment_texts = [segment["text"] for segment in script["segments"]]

    assert not all(text.startswith("第") for text in segment_texts if "信号" in text)
    assert any(text.startswith("第一条先落在") for text in segment_texts)
    assert any(text.startswith("第二个画面换到") for text in segment_texts)
    assert any(text.startswith("放到传播层面看") for text in segment_texts)
    assert "RT @" not in script["text"]


def test_trump_plus_style_maps_current_public_posts_to_chinese_labels():
    guide = TrumpPlusStyleGuide()
    posts = [
        {"summary": "Thank you! NATO is stronger because Trump demanded more."},
        {"summary": "Toyota is moving from Mexico to the United States (Texas!). Tariffs at work!"},
        {"summary": "American Exceptionalism & Manifest Destiny: Trump Gives 4th of July Speech for the Ages."},
    ]

    assert [guide.topic_label(post) for post in posts] == ["北约安全叙事", "关税与制造业回流", "美国250周年演讲"]
    script = guide.build_script(
        [{**post, "source_url": f"https://example.com/{index}", "post_id": str(index)} for index, post in enumerate(posts)],
        [],
        "目前缺乏足够公开证据",
    )
    assert "American Exception" not in script["title"]
    assert "Thank you! NATO is" not in script["text"]
    assert "北约安全叙事" in script["text"]


def test_trump_plus_style_maps_diplomacy_and_air_force_one_to_chinese_labels():
    guide = TrumpPlusStyleGuide()
    posts = [
        {"summary": "President Zelenskyy and I just had a News Conference with the Fake News. It went very well."},
        {"summary": "To honor our brave men and women of the Military, we are sending the brand new Air Force One to Mildenhall Air Force Base."},
        {"summary": "A Judge in the Middle District of Florida just issued a ruling."},
    ]

    assert [guide.topic_label(post) for post in posts] == ["泽连斯基记者会", "新空军一号亮相", "佛州法官裁定"]
    script = guide.build_script(
        [{**post, "source_url": f"https://example.com/{index}", "post_id": str(index)} for index, post in enumerate(posts)],
        [],
        "目前缺乏足够公开证据",
    )
    assert "To honor our brave" not in script["text"]
    assert "President Zelensky" not in script["text"]
    assert "泽连斯基记者会" in script["text"]
    assert "新空军一号亮相" in script["text"]


def _write_visual_fixtures(root: Path, names: list[str]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for index, name in enumerate(names):
        color = (40 + index * 7 % 180, 60 + index * 11 % 160, 90 + index * 13 % 150)
        Image.new("RGB", (1280, 720), color).save(root / name)
    return root


def test_ffmpeg_renderer_rotates_related_visual_assets_for_same_story(tmp_path, monkeypatch):
    asset_root = _write_visual_fixtures(
        tmp_path / "generated_visuals",
        ["sports_white_house.png", "white_house_security.png", "newsroom_digest.png"],
    )
    monkeypatch.setattr("app.renderers.ffmpeg_renderer.GENERATED_VISUAL_ROOT", asset_root)
    renderer = FFMpegRenderer()
    signal = {
        "kind": "signal",
        "source_index": 0,
        "text": "第一条先落在UFC冠军亮相白宫。他发布 UFC 选手 Justin Gaethje 在白宫门前的内容。",
    }
    judgment = {
        "kind": "signal_judgment",
        "source_index": 0,
        "text": "看点在这里：体育人物、白宫空间和胜利叙事被放在同一画面里。",
    }

    signal_asset = renderer._generated_visual_for_segment(signal, 3)
    judgment_asset = renderer._generated_visual_for_segment(judgment, 4)

    assert signal_asset is not None
    assert judgment_asset is not None
    assert signal_asset.exists()
    assert judgment_asset.exists()
    assert signal_asset != judgment_asset


def test_ffmpeg_renderer_uses_financial_interview_visuals_and_chinese_topic(tmp_path, monkeypatch):
    asset_root = _write_visual_fixtures(
        tmp_path / "generated_visuals",
        ["financial_interview_studio.png", "newsroom_digest.png"],
    )
    monkeypatch.setattr("app.renderers.ffmpeg_renderer.GENERATED_VISUAL_ROOT", asset_root)
    renderer = FFMpegRenderer()
    segment = {
        "kind": "context",
        "source_index": 0,
        "text": "背景上，美国财政部官网将贝森特列为第七十九任财政部长。",
    }

    candidates = renderer._generated_visual_candidates_for_segment(segment)

    assert candidates
    assert candidates[0].name == "financial_interview_studio.png"
    assert "courthouse_documents.png" not in {path.name for path in candidates}
    assert renderer._generated_visual_candidates_for_segment({"kind": "signal", "text": "贝森特接受财经专访"}) == []
    assert renderer._visual_topic_from_source_text("Scott Bessent interviewed by Joe Kernen!") == "贝森特接受财经专访"


def test_ffmpeg_renderer_uses_sports_visuals_for_single_golf_light_content(tmp_path, monkeypatch):
    asset_root = _write_visual_fixtures(
        tmp_path / "generated_visuals",
        ["sports_white_house.png", "newsroom_digest.png"],
    )
    monkeypatch.setattr("app.renderers.ffmpeg_renderer.GENERATED_VISUAL_ROOT", asset_root)
    renderer = FFMpegRenderer()
    segment = {
        "kind": "background",
        "source_index": None,
        "text": "这条高尔夫视频应该如实呈现：它是轻内容，不是重大政策。",
    }

    candidates = renderer._generated_visual_candidates_for_segment(segment)
    priority = renderer._priority_generated_visual_for_segment(segment)

    assert candidates
    assert candidates[0].name == "sports_white_house.png"
    assert "courthouse_documents.png" not in {path.name for path in candidates}
    assert priority is not None
    assert priority.name in {"sports_white_house.png", "newsroom_digest.png"}


def test_ffmpeg_renderer_maps_current_chinese_labels_to_relevant_assets(tmp_path, monkeypatch):
    renderer = FFMpegRenderer()
    cases = [
        ("美国250周年演讲", "america_250_celebration.png"),
        ("北约安全叙事", "white_house_security.png"),
        ("关税与制造业回流", "manufacturing_trade_factory.png"),
        ("预算法案继续施压", "agenda_control_wall.png"),
        ("亚利桑那州务卿背书", "agenda_control_wall.png"),
        ("仿制药关税加码", "manufacturing_trade_factory.png"),
        ("战争成本叙事升温", "white_house_security.png"),
        ("黎巴嫩航线开放", "diplomatic_press_conference.png"),
        ("移民责任攻防", "white_house_security.png"),
        ("泽连斯基记者会", "diplomatic_press_conference.png"),
        ("新空军一号亮相", "air_force_base_aircraft.png"),
        ("佛州法官裁定", "courthouse_documents.png"),
        ("圣墓教堂访问", "jerusalem_holy_sepulchre.png"),
        ("油价和伊朗", "iran_oil_hormuz.png"),
        ("PPI通胀", "ppi_inflation_data.png"),
        ("庞巴迪贸易", "canada_bombardier_trade.png"),
        ("世贸中心争议", "wtc_911_media_dispute.png"),
        ("CNN记者争议", "cnn_media_panel.png"),
        ("德国民粹党移民议题", "germany_populist_immigration.png"),
        ("共和党大会达拉斯预热", "rnc_dallas_convention.png"),
        ("加拿大政府采购施压", "canada_procurement_trade.png"),
    ]
    asset_root = _write_visual_fixtures(tmp_path / "generated_visuals", sorted({expected for _, expected in cases}))
    monkeypatch.setattr("app.renderers.ffmpeg_renderer.GENERATED_VISUAL_ROOT", asset_root)

    for text, expected in cases:
        candidates = renderer._generated_visual_candidates_for_segment({"kind": "signal", "text": text})
        assert any(path.name == expected for path in candidates)


def test_trump_plus_style_expands_for_chinese_viewers():
    posts = [
        {
            "post_id": "p1",
            "source_url": "https://truthsocial.com/@realDonaldTrump/posts/p1",
            "summary": "Effective August 1st, all Generic Drugs being brought into the United States will continue to have a tariff.",
        },
        {
            "post_id": "p2",
            "source_url": "https://truthsocial.com/@realDonaldTrump/posts/p2",
            "summary": "Afghanistan War: 20 years, 2,000 DEAD. Venezuela War: 1 day, 0 DEAD. Iran Military Conflict: 4 days.",
        },
        {
            "post_id": "p3",
            "source_url": "https://truthsocial.com/@realDonaldTrump/posts/p3",
            "summary": "After meeting with the President of Lebanon, Joseph Aoun, I am directing my Administration to allow all U.S. airline carriers to fly directly to Lebanon.",
        },
        {
            "post_id": "p4",
            "source_url": "https://truthsocial.com/@realDonaldTrump/posts/p4",
            "summary": "Blame immigration chaos on Biden and Harris — not Trump.",
        },
    ]

    script = TrumpPlusStyleGuide().build_script(posts, [{"verdict": "opinion"}], "这属于政治表态或观点，不作为事实结论呈现")
    kinds = [segment["kind"] for segment in script["segments"]]

    assert kinds.count("china_view") == 4
    assert "中文观众" in script["text"] or "国内观众" in script["text"] or "B 站观众" in script["text"]
    assert sum(float(segment["duration_seconds"]) for segment in script["segments"]) >= 120
    assert script["style_profile"]["max_main_points"] == 4
    assert "这四件事不要分开看" in script["text"]


def test_trump_plus_style_handles_two_post_daily_digest_labels_and_duration():
    posts = [
        {
            "post_id": "p1",
            "source_url": "https://truthsocial.com/@realDonaldTrump/posts/p1",
            "summary": "The all Republican Senators! Terminate the Filibuster, and PASS THE SAVE AMERICA ACT, including the Budget, and upcoming Debt Ceiling.",
        },
        {
            "post_id": "p2",
            "source_url": "https://truthsocial.com/@realDonaldTrump/posts/p2",
            "summary": "Congratulations to Alexander Kolodin for his great win in Arizona’s race for Secretary of State.",
        },
    ]

    script = TrumpPlusStyleGuide().build_script(posts, [{"verdict": "opinion"}], "这属于政治表态或观点，不作为事实结论呈现")

    assert "预算法案继续施压" in script["title"]
    assert "亚利桑那州务卿背书" in script["title"]
    assert "Congratulations to" not in script["title"]
    assert "中文观众" in script["text"] or "国内观众" in script["text"] or "B 站观众" in script["text"]
    assert 120 <= sum(float(segment["duration_seconds"]) for segment in script["segments"]) <= 180
    assert "动员" not in script["text"]
    assert "支持" not in script["text"]


def test_ffmpeg_renderer_requires_visual_asset_coverage_for_each_story(tmp_path, monkeypatch):
    asset_root = _write_visual_fixtures(
        tmp_path / "generated_visuals",
        [
            "manufacturing_trade_factory.png",
            "courthouse_documents.png",
            "newsroom_digest.png",
            "white_house_security.png",
            "air_force_base_aircraft.png",
            "agenda_control_wall.png",
            "diplomatic_press_conference.png",
        ],
    )
    monkeypatch.setattr("app.renderers.ffmpeg_renderer.GENERATED_VISUAL_ROOT", asset_root)
    renderer = FFMpegRenderer()
    posts = [
        {
            "post_id": "p1",
            "source_url": "https://truthsocial.com/@realDonaldTrump/posts/p1",
            "summary": "Effective August 1st, all Generic Drugs being brought into the United States will continue to have a tariff.",
        },
        {
            "post_id": "p2",
            "source_url": "https://truthsocial.com/@realDonaldTrump/posts/p2",
            "summary": "Afghanistan War: 20 years, 2,000 DEAD. Venezuela War: 1 day, 0 DEAD. Iran Military Conflict: 4 days.",
        },
        {
            "post_id": "p3",
            "source_url": "https://truthsocial.com/@realDonaldTrump/posts/p3",
            "summary": "After meeting with the President of Lebanon, Joseph Aoun, I am directing my Administration to allow all U.S. airline carriers to fly directly to Lebanon.",
        },
        {
            "post_id": "p4",
            "source_url": "https://truthsocial.com/@realDonaldTrump/posts/p4",
            "summary": "Blame immigration chaos on Biden and Harris — not Trump.",
        },
    ]
    script = TrumpPlusStyleGuide().build_script(posts, [{"verdict": "opinion"}], "这属于政治表态或观点，不作为事实结论呈现")
    for index, segment in enumerate(script["segments"], start=1):
        segment["index"] = index
    manifest = {
        "brief_id": 1000,
        "duration_target_seconds": int(sum(float(segment["duration_seconds"]) for segment in script["segments"])),
        "source_contexts": [
            {
                "source_id": f"S{index}",
                "url": post["source_url"],
                "topic": "source-reviewed public item",
                "summary": post["summary"],
            }
            for index, post in enumerate(posts, start=1)
        ],
        "script_segments": script["segments"],
    }

    scenes = renderer._build_scene_images(manifest, tmp_path, tmp_path)
    coverage = renderer._story_visual_coverage(renderer._scene_timeline(scenes))

    assert set(coverage) == {"S1", "S2", "S3", "S4"}
    assert all(item["has_media_or_asset"] for item in coverage.values())
    assert all(
        scene["visual_kind"].startswith("asset:") or scene["visual_kind"].startswith("source_media:")
        for scene in scenes
        if scene.get("source_index") is not None
    )


def test_ffmpeg_renderer_retimes_scenes_by_narration_text_weight():
    renderer = FFMpegRenderer()
    manifest = {
        "duration_target_seconds": 10,
        "script_segments": [
            {"index": 1, "kind": "show_open", "text": "特朗普日更。", "duration_seconds": 5},
            {
                "index": 2,
                "kind": "signal",
                "source_index": 0,
                "text": "第一条先落在夏令时法案推进。他转发众议院通过永久夏令时相关法案的报道，并称这是美国的好消息。",
                "duration_seconds": 5,
            },
        ],
    }

    retimed = renderer._retime_manifest_for_audio(manifest, 10)
    segments = retimed["script_segments"]

    assert round(sum(segment["duration_seconds"] for segment in segments), 3) == 10
    assert segments[1]["duration_seconds"] > segments[0]["duration_seconds"]


def test_ffmpeg_renderer_never_stretches_audio_to_planned_script_duration():
    renderer = FFMpegRenderer()
    manifest = {
        "duration_target_seconds": 127,
        "script_segments": [
            {"index": 1, "kind": "show_open", "text": "特朗普日更。", "duration_seconds": 20},
            {"index": 2, "kind": "signal", "text": "今天检查字幕声音同步。", "duration_seconds": 107},
        ],
    }

    retimed = renderer._retime_manifest_for_audio(manifest, 113.472)

    assert retimed["duration_target_seconds"] == 113.472
    assert round(sum(float(item["duration_seconds"]) for item in retimed["script_segments"]), 3) == 113.472
    assert retimed["subtitle_items"][-1]["end_seconds"] == 113.472
    assert retimed["subtitle_timing_mode"] == "audio_duration_weighted_preview"


def test_subtitle_generator_uses_measured_word_boundaries_and_restores_punctuation():
    generator = SubtitleGenerator(max_chars=8)
    script_segments = [{"index": 1, "text": "今天检查字幕和声音同步。"}]
    alignment_segments = [
        {
            "index": 1,
            "start_seconds": 0.0,
            "end_seconds": 2.5,
            "boundaries": [
                {"text": "今天", "start_seconds": 0.1, "end_seconds": 0.45},
                {"text": "检查", "start_seconds": 0.46, "end_seconds": 0.75},
                {"text": "字幕", "start_seconds": 0.76, "end_seconds": 1.05},
                {"text": "和", "start_seconds": 1.06, "end_seconds": 1.18},
                {"text": "声音", "start_seconds": 1.19, "end_seconds": 1.55},
                {"text": "同步", "start_seconds": 1.56, "end_seconds": 2.1},
            ],
        }
    ]

    items = generator.items_from_word_boundaries(script_segments, alignment_segments)

    assert items[0]["start_seconds"] == 0.1
    assert items[-1]["end_seconds"] == 2.5
    assert all(item["alignment_mode"] == "word_boundary" for item in items)
    assert "".join(item["text"].replace("\n", "") for item in items) == "今天检查字幕和声音同步。"


def test_ffmpeg_renderer_precise_alignment_drives_segments_subtitles_and_sync_qa():
    renderer = FFMpegRenderer()
    manifest = {
        "brief_id": 1,
        "duration_target_seconds": 12,
        "script_segments": [
            {"index": 1, "text": "第一段。", "duration_seconds": 6},
            {"index": 2, "text": "第二段。", "duration_seconds": 6},
        ],
    }
    alignment = {
        "mode": "edge_word_boundary_segmented",
        "timing_source": "measured_segment_audio_and_word_boundaries",
        "segment_count": 2,
        "boundary_count": 4,
        "segments": [
            {
                "index": 1,
                "start_seconds": 0.0,
                "end_seconds": 1.5,
                "duration_seconds": 1.5,
                "boundaries": [
                    {"text": "第一", "start_seconds": 0.1, "end_seconds": 0.5},
                    {"text": "段", "start_seconds": 0.51, "end_seconds": 1.1},
                ],
            },
            {
                "index": 2,
                "start_seconds": 1.5,
                "end_seconds": 4.7,
                "duration_seconds": 3.2,
                "boundaries": [
                    {"text": "第二", "start_seconds": 1.6, "end_seconds": 2.1},
                    {"text": "段", "start_seconds": 2.11, "end_seconds": 4.2},
                ],
            },
        ],
    }

    retimed = renderer._retime_manifest_for_audio(manifest, 4.7, speech_alignment=alignment)
    sync = renderer._subtitle_audio_sync_report(
        retimed,
        4.7,
        {"provider": "edge_tts"},
        alignment,
    )

    assert [segment["duration_seconds"] for segment in retimed["script_segments"]] == [1.5, 3.2]
    assert retimed["subtitle_timing_mode"] == "edge_word_boundary"
    assert {item["source_segment"] for item in retimed["subtitle_items"]} == {1, 2}
    assert sync["status"] == "passed"
    assert sync["scene_audio_drift_seconds"] == 0.0
    assert sync["precise_word_alignment"] is True


def test_ffmpeg_renderer_creates_daily_source_visual_and_timeline(tmp_path):
    renderer = FFMpegRenderer()
    manifest = {
        "brief_id": 999,
        "duration_target_seconds": 8,
        "source_contexts": [
            {
                "source_id": "S1",
                "url": "https://truthsocial.com/@realDonaldTrump/116923602397013633",
                "topic": "source-reviewed public item",
                "summary": "Great News for America! House passes Trump-supported bill to make daylight savings time permanent:",
            }
        ],
        "script_segments": [
            {
                "index": 1,
                "kind": "signal",
                "source_index": 0,
                "text": "第一条先落在夏令时法案推进。他转发众议院通过永久夏令时相关法案的报道。",
                "duration_seconds": 5,
            },
            {"index": 2, "kind": "show_close", "text": "Trump Plus。特朗普日更，继续追踪。", "duration_seconds": 3},
        ],
    }

    scenes = renderer._build_scene_images(manifest, tmp_path, tmp_path)
    renderer._write_scene_timeline(scenes, tmp_path)
    renderer._write_runtime_narration_segments(manifest, scenes, tmp_path)

    assert scenes[0]["visual_kind"] == "daily_source_visual"
    assert Path(scenes[0]["path"]).exists()
    timeline = json.loads((tmp_path / "scene_timeline.json").read_text(encoding="utf-8"))
    narration_segments = json.loads((tmp_path / "narration_segments.json").read_text(encoding="utf-8"))
    assert timeline[0]["start_seconds"] == 0
    assert timeline[0]["end_seconds"] == 5
    assert narration_segments[0]["visual_card"].endswith("scene_01.png")


def test_ffmpeg_renderer_keeps_show_close_weight_below_story_segments():
    renderer = FFMpegRenderer()

    signal_weight = renderer._segment_speech_weight(
        {
            "kind": "signal",
            "text": "第一条，白宫活动把安全叙事重新推到前台。",
        }
    )
    close_weight = renderer._segment_speech_weight(
        {
            "kind": "show_close",
            "text": "Trump Plus。今天这期，把重点讲清楚。",
        }
    )

    assert close_weight < signal_weight


def test_subtitle_generator_preserves_ascii_word_spacing(tmp_path):
    result = SubtitleGenerator(max_chars=22).generate(
        "今天看 NATO is stronger because Trump demanded more。",
        tmp_path,
        duration_target_seconds=4,
    )
    srt = Path(result["srt_path"]).read_text(encoding="utf-8")
    assert "NATO is stronger" in srt
    assert "NATOisstronger" not in srt


def test_subtitle_generator_never_breaks_an_ascii_word_across_lines():
    text = SubtitleGenerator(max_chars=14)._two_line_text("乔·克南是 CNBC《Squawk Box》主持人。")
    assert "Sq\nuawk" not in text
    assert "Squawk Box" in text


def test_subtitle_generator_does_not_start_second_line_with_punctuation():
    text = SubtitleGenerator(max_chars=14)._two_line_text("第四条，哥伦布雕像。特朗普说，哥伦布像站在白宫旁边的")
    assert "\n，" not in text
    assert "\n。" not in text


def test_ffmpeg_renderer_applies_subtitle_filter(tmp_path):
    srt_path = tmp_path / "subtitles.srt"
    srt_path.write_text("1\n00:00:00,000 --> 00:00:02,000\n测试字幕\n", encoding="utf-8")
    manifest = {
        "subtitle_items": [{"index": 1, "start_seconds": 0, "end_seconds": 2, "text": "测试字幕"}],
        "template_settings": {
            "subtitle_style": {"font_size": 48, "margin_v": 120, "outline": 3},
        }
    }
    subtitle_filter = FFMpegRenderer()._subtitle_filter(srt_path, manifest, tmp_path)
    assert subtitle_filter is not None
    assert "subtitles=" in subtitle_filter
    assert "FontSize=16" in subtitle_filter
    assert "MarginV=58" in subtitle_filter


def test_script_readability_qa_detects_long_unsupported_assertive_wording():
    script = "今天特朗普公开发帖重点有 1 个。" + "这是一个非常长的句子" * 30 + "。事实证明该说法已经证实。以上为公开信息整理，来源见说明区。"
    report = ScriptReadabilityQA().review(script, [{"verdict": "unsupported"}])
    assert report["qa_status"] == "blocked"
    assert report["long_sentence_count"] > 0
    assert report["blocking_errors"]


def test_script_readability_qa_blocks_truncated_english_topics_and_daily_filler():
    script = (
        "特朗普日更。今天先看四件事：The Missouri Supre，先说结论。"
        "这条发帖围绕I can’t believe Ma展开。后续要看对手会不会回应。"
        "公开信息只能说明趋势。"
    )
    report = ScriptReadabilityQA().review(script)
    assert report["qa_status"] == "blocked"
    assert any("truncated English topic labels" in item for item in report["blocking_errors"])
    assert any("generic daily filler" in item for item in report["blocking_errors"])


def test_cover_translates_truncated_english_topics_and_includes_target_date(monkeypatch):
    renderer = CardRenderer()
    assert renderer._cover_headline_lines("The Missouri Supre！陆军代理部长人事！I can’t believe Ma") == [
        "密苏里选区地图争议",
        "陆军代理部长人事",
        "玛丽亚节目变动",
    ]
    monkeypatch.setenv("TRUMPPLUS_TARGET_DATE", "2026-09-03")
    assert renderer._cover_date_label({}) == "2026年9月3日"


def test_subtitle_timing_qa_detects_overlong_subtitles():
    report = SubtitleTimingQA().review(
        [{"index": 1, "start_seconds": 0, "end_seconds": 1.0, "text": "这是一条明显超过最大字数限制的字幕文本"}],
        [{"index": 1, "text": "segment"}],
        max_chars=8,
    )
    assert report["qa_status"] == "needs_revision"
    assert report["overlong_subtitles"]
    assert report["too_fast_subtitles"]


def test_visual_template_qa_checks_png_labels(tmp_path):
    for filename in VisualTemplateQA.REQUIRED_FILES:
        Image.new("RGB", (1080, 1920), (255, 255, 255)).save(tmp_path / filename)
    (tmp_path / "manifest.json").write_text(
        json.dumps(
            {
                "template_settings": {
                    "show_corner_compliance_label": False,
                    "show_corner_source_label": False,
                    "show_source_on_final_card": True,
                    "show_compliance_on_final_card": True,
                },
                "safety_labels": ["信息整理卡 / AI 生成示意图"],
                "source_cards": [{"source_id": "S1", "url": "https://example.org/source"}],
                "visual_cards": [
                    {
                        "image_path": "card_04_sources.png",
                        "is_sources_card": True,
                        "contains_source_summary": True,
                        "contains_compliance_summary": True,
                    }
                ],
                "output_files": {"sources_card": "card_04_sources.png"},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    report = VisualTemplateQA().review(tmp_path, {"resolution": {"width": 1080, "height": 1920}, "show_ai_label": True, "show_source_numbers": True})
    assert report["qa_status"] == "passed"
    assert report["contains_ai_label"] is True
    assert report["contains_source_numbers"] is True
    assert report["source_on_final_card"] is True
    assert report["compliance_on_final_card"] is True


def test_visual_template_qa_detects_unwanted_corner_label(tmp_path):
    for filename in VisualTemplateQA.REQUIRED_FILES:
        Image.new("RGB", (1920, 1080), (255, 255, 255)).save(tmp_path / filename)
    (tmp_path / "manifest.json").write_text(
        json.dumps(
            {
                "template_settings": {
                    "show_corner_compliance_label": False,
                    "show_corner_source_label": False,
                    "show_source_on_final_card": True,
                    "show_compliance_on_final_card": True,
                },
                "safety_labels": ["信息整理卡 / AI 生成示意图"],
                "source_cards": [{"source_id": "S1", "url": "https://example.org/source"}],
                "visual_cards": [
                    {"image_path": "cover.png", "is_sources_card": False, "corner_label_text": "AI生成新闻示意图"},
                    {
                        "image_path": "card_04_sources.png",
                        "is_sources_card": True,
                        "contains_source_summary": True,
                        "contains_compliance_summary": True,
                    },
                ],
                "output_files": {"sources_card": "card_04_sources.png"},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    report = VisualTemplateQA().review(
        tmp_path,
        {
            "resolution": {"width": 1920, "height": 1080},
            "show_ai_label": True,
            "show_source_numbers": True,
            "show_corner_compliance_label": False,
            "show_corner_source_label": False,
            "show_source_on_final_card": True,
            "show_compliance_on_final_card": True,
        },
    )
    assert report["qa_status"] == "blocked"
    assert report["main_cards_with_corner_label"] == ["cover.png"]


def test_editorial_qa_includes_new_template_sections(client):
    brief, _ = generate_approved_final_video(client)
    platform = client.post(f"/briefs/{brief['id']}/platform-package").json()
    report = EditorialQAReporter().build(client.get(f"/briefs/{brief['id']}").json(), platform)["editorial_qa_report"]
    assert "script_readability_report" in report
    assert "subtitle_timing_report" in report
    assert "visual_template_report" in report
    assert "first_sample_publish_readiness" in report


def test_first_sample_readiness_blocks_missing_sources(client, tmp_path):
    brief, _ = generate_approved_final_video(client)
    payload = client.get(f"/briefs/{brief['id']}").json()
    payload["script"]["sources"] = []
    report = EditorialQAReporter(base_dir=tmp_path).build(payload, None)["editorial_qa_report"]
    assert report["first_sample_publish_readiness"]["ready_internal_review"] is False
    assert any("Missing script sources" in item for item in report["first_sample_publish_readiness"]["blockers"])


def test_phase27_pilot_flow_still_produces_final_video_and_platform_package(tmp_path):
    input_path = tmp_path / "pilot_input.json"
    output_path = tmp_path / "pilot_run_report.json"
    input_path.write_text(
        json.dumps(
            {
                "sources": [
                    {
                        "source_name": "phase27-real-input-helper-source",
                        "source_url": "https://example.org/phase27/source",
                        "archive_url": "https://example.org/phase27/source/archive",
                        "retrieved_at": "2026-06-12T12:00:00Z",
                        "short_excerpt": "A reviewed public note describes infrastructure coordination for template QA.",
                        "source_type": "public_archive",
                        "topic_hint": "Template QA",
                        "why_it_matters": "Useful for a neutral first-sample workflow.",
                        "operator_note": "Prepared for Phase 2.7 local test.",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            sys.executable,
            "scripts/pilot_run.py",
            "--base-url",
            "testclient://local",
            "--input",
            str(input_path),
            "--output",
            str(output_path),
            "--auto-approve-sources-for-local-test",
            "--auto-link-evidence-for-local-test",
        ],
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stderr or result.stdout
    report = json.loads(output_path.read_text(encoding="utf-8"))
    assert report["status"] == "passed"
    assert Path(report["final_video"]["video_path"]).exists()
    assert Path(report["platform_package"]["package_path"]).exists()
    assert "script_readability_report" in report["editorial_qa_report"]


def test_daily_feed_adapter_creates_source_review_items(client):
    response = client.post("/sources/ingest/daily-feed-json", json={"path": "data/feeds/daily_truth_feed.json"})
    assert response.status_code == 200
    payload = response.json()
    assert payload["created_count"] == 2
    assert payload["items"][0]["adapter_name"] == "daily_feed_json"
    assert payload["items"][0]["human_status"] == "pending"


def test_daily_feed_unknown_source_blocked(tmp_path):
    feed = tmp_path / "bad_feed.json"
    feed.write_text(
        json.dumps(
            {
                "feed_date": "2026-06-13",
                "items": [
                    {
                        "source_name": "unknown-source",
                        "source_url": "https://example.org/unknown",
                        "archive_url": "https://example.org/archive/unknown",
                        "retrieved_at": "2026-06-13T12:00:00Z",
                        "short_excerpt": "Short excerpt.",
                        "source_type": "public_archive",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    adapter = DailyFeedJsonAdapter(feed)
    with pytest.raises(ValueError):
        adapter.fetch_review_items()


def test_remote_feed_adapter_creates_source_review_items(client):
    response = client.post("/sources/ingest/remote-feed", json={"config_path": "app/config/remote_source_feeds.yaml"})
    assert response.status_code == 200
    payload = response.json()
    assert payload["created_count"] == 2
    assert payload["filter_report"]["total_raw_items"] == 3
    assert payload["filter_report"]["filtered_by_exclusion"] == 1
    assert payload["items"][0]["adapter_name"] == "remote_feed"
    assert payload["items"][0]["human_status"] == "pending"


def test_remote_feed_blocks_truth_social_direct_url(tmp_path):
    config = tmp_path / "remote_source_feeds.yaml"
    config.write_text(
        """
feeds:
  - name: sample-public-archive-json
    enabled: true
    feed_url: https://truthsocial.com/@realDonaldTrump/rss
    parser: rss
defaults:
  max_items: 5
""",
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        RemoteFeedAdapter(config).validate_terms_safety()


def test_remote_feed_date_filter_keeps_only_target_day_items():
    items, report = RemoteFeedAdapter(Path("app/config/remote_source_feeds.yaml")).fetch_review_items_with_filter_report(target_date="2026-06-14")
    assert items == []
    assert report["total_raw_items"] == 3
    assert report["filtered_by_date"] == 2
    assert report["filtered_by_exclusion"] == 1


def test_remote_feed_readiness_passes_sample_config(client):
    response = client.post("/sources/remote-feed/readiness", json={"config_path": "app/config/remote_source_feeds.yaml"})
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] in {"passed", "warning"}
    assert payload["feed_count"] == 1
    assert payload["feeds"][0]["preview_item_count"] == 3
    assert payload["feeds"][0]["preview_kept_item_count"] == 2
    assert payload["items_enter_source_review_queue"] is True
    assert payload["direct_truth_social_scraper_used"] is False


def test_remote_feed_readiness_blocks_unknown_source(tmp_path):
    config = tmp_path / "remote_source_feeds.yaml"
    config.write_text(
        """
feeds:
  - name: not-on-allowlist
    enabled: true
    feed_url: data/feeds/remote_feed_sample.xml
    parser: rss
defaults:
  max_items: 5
""",
        encoding="utf-8",
    )
    report = FeedReadinessValidator().validate_remote_feed_config(config, fetch_preview=False)
    assert report["status"] == "blocked"
    assert "not-on-allowlist:feed_not_allowlisted" in report["blocking_errors"]


def test_daily_orchestrator_dry_run_does_not_approve_or_publish(tmp_path):
    from app.jobs.daily_run_orchestrator import run_daily

    report = run_daily("2026-06-13", "dry-run", "data/feeds/daily_truth_feed.json", str(tmp_path))
    assert report["mode"] == "dry-run"
    assert report["accepted_source_count"] == 0
    assert report["platform_publish_api_called"] is False
    assert report["platform_package_path"] is None
    assert (tmp_path / "daily_run_report.json").exists()


def test_daily_orchestrator_remote_dry_run_does_not_approve_or_publish(tmp_path):
    from app.jobs.daily_run_orchestrator import run_daily

    report = run_daily(
        "2026-06-13",
        "dry-run",
        "app/config/remote_source_feeds.yaml",
        str(tmp_path),
        feed_mode="remote",
    )
    assert report["feed_mode"] == "remote"
    assert report["feed_readiness"]["status"] in {"passed", "warning"}
    assert report["feed_filter_report"]["total_raw_items"] == 3
    assert report["feed_filter_report"]["kept_item_count"] == 2
    assert report["accepted_source_count"] == 0
    assert report["platform_publish_api_called"] is False
    assert report["platform_package_path"] is None


def test_daily_orchestrator_feed_mode_none_uses_existing_posts_only(tmp_path):
    from app.jobs.daily_run_orchestrator import run_daily

    report = run_daily("2026-06-13", "dry-run", "", str(tmp_path), feed_mode="none")
    assert report["feed_mode"] == "none"
    assert report["feed_item_count"] == 0
    assert report["created_source_count"] == 0
    assert report["accepted_source_count"] == 0
    assert report["platform_publish_api_called"] is False
    assert report["truth_social_direct_scraper_used"] is False


def test_truth_auto_review_classifies_mock_empty_and_real_items():
    now = datetime.now(timezone.utc)
    mock = SourceReviewItem(
        adapter_name="truth_fetcher",
        source_name="Truth Social @realDonaldTrump",
        source_url="https://example.test/mock-1",
        retrieved_at=now,
        raw_excerpt="mock text",
        normalized_summary="mock text",
        media_refs=[],
        metadata_json={"truth_post_id": "mock-1"},
    )
    empty = SourceReviewItem(
        adapter_name="truth_fetcher",
        source_name="Truth Social @realDonaldTrump",
        source_url="https://example.test/empty",
        retrieved_at=now,
        raw_excerpt=" ",
        normalized_summary="",
        media_refs=[],
        metadata_json={"truth_post_id": "116700000000000000"},
    )
    real = SourceReviewItem(
        adapter_name="truth_fetcher",
        source_name="Truth Social @realDonaldTrump",
        source_url="https://truthsocial.com/@realDonaldTrump/posts/116700000000000001",
        retrieved_at=now,
        raw_excerpt="A real public post with text.",
        normalized_summary="A real public post with text.",
        media_refs=[],
        metadata_json={"truth_post_id": "116700000000000001"},
    )

    assert _decision_for_item(mock)["action"] == "reject"
    assert _decision_for_item(empty)["action"] == "reject"
    assert _decision_for_item(real)["action"] == "approve"
    pure_rt = SourceReviewItem(
        adapter_name="truth_fetcher",
        source_name="Truth Social @realDonaldTrump",
        source_url="https://truthsocial.com/@realDonaldTrump/posts/116700000000000002",
        retrieved_at=now,
        raw_excerpt="RT:",
        normalized_summary="RT:",
        media_refs=[],
        metadata_json={"truth_post_id": "116700000000000002"},
    )
    assert _decision_for_item(pure_rt)["action"] == "reject"
    pure_rt_with_body = SourceReviewItem(
        adapter_name="truth_fetcher",
        source_name="Truth Social @realDonaldTrump",
        source_url="https://truthsocial.com/@realDonaldTrump/posts/116700000000000003",
        retrieved_at=now,
        raw_excerpt="RT @example: This is the reposted body, not original commentary.",
        normalized_summary="RT @example: This is the reposted body, not original commentary.",
        media_refs=[],
        metadata_json={"truth_post_id": "116700000000000003"},
    )
    assert _decision_for_item(pure_rt_with_body)["action"] == "reject"


def test_daily_run_index_service_writes_latest(tmp_path):
    run_dir = tmp_path / "2099-01-03"
    run_dir.mkdir(parents=True)
    (run_dir / "daily_run_report.json").write_text(
        json.dumps(
            {
                "date": "2099-01-03",
                "mode": "dry-run",
                "feed_mode": "remote",
                "generated_at": "2099-01-03T08:00:00+00:00",
                "feed_item_count": 2,
                "accepted_source_count": 0,
                "manual_actions_required": ["Review sources."],
                "manual_publish_only": True,
                "platform_publish_api_called": False,
                "truth_social_direct_scraper_used": False,
            }
        ),
        encoding="utf-8",
    )
    payload = DailyRunIndexService(tmp_path).write_index()
    assert payload["run_count"] == 1
    assert payload["latest"]["date"] == "2099-01-03"
    assert payload["latest"]["manual_actions_count"] == 1
    assert (tmp_path / "index.json").exists()
    assert (tmp_path / "latest.json").exists()


def test_daily_run_index_api_lists_latest(client):
    run_dir = Path("exports/daily_runs/2099-01-04")
    if run_dir.exists():
        shutil.rmtree(run_dir)
    try:
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "daily_run_report.json").write_text(
            json.dumps(
                {
                    "date": "2099-01-04",
                    "mode": "dry-run",
                    "feed_mode": "remote",
                    "generated_at": "2099-01-04T08:00:00+00:00",
                    "feed_item_count": 1,
                    "accepted_source_count": 0,
                    "manual_actions_required": ["Review daily feed sources."],
                    "manual_publish_only": True,
                    "platform_publish_api_called": False,
                    "truth_social_direct_scraper_used": False,
                }
            ),
            encoding="utf-8",
        )
        index = client.get("/daily-runs")
        assert index.status_code == 200
        assert any(run["date"] == "2099-01-04" for run in index.json()["runs"])
        latest = client.get("/daily-runs/latest")
        assert latest.status_code == 200
        payload = latest.json()
        assert payload["latest"]["date"] == "2099-01-04"
        assert payload["manual_publish_only"] is True
        assert payload["platform_publish_api_called"] is False
        assert payload["truth_social_direct_scraper_used"] is False
    finally:
        if run_dir.exists():
            shutil.rmtree(run_dir)


def test_trumpplus_automation_status_and_page(client):
    status = client.get("/trumpplus/automation/status")
    assert status.status_code == 200
    payload = status.json()
    assert payload["schedule"]["timezone"]
    assert [step["key"] for step in payload["pipeline"]] == ["collect", "review", "video", "manual_publish"]
    assert payload["compliance_boundaries"]["manual_publish_only"] is True
    assert payload["compliance_boundaries"]["platform_publish_api_called"] is False

    page = client.get("/trumpplus/automation")
    assert page.status_code == 200
    assert "Trump Plus 自动化流水线" in page.text
    assert "运行全流程" in page.text
    assert "Manual publish only" in page.text


def test_trumpplus_automation_run_rejects_unknown_kind(client):
    response = client.post("/trumpplus/automation/run", json={"kind": "publish"})
    assert response.status_code == 400
    assert "kind must be one of" in response.json()["detail"]


def test_daily_orchestrator_remote_blocked_readiness_stops_intake(tmp_path):
    from app.jobs.daily_run_orchestrator import run_daily

    config = tmp_path / "remote_source_feeds.yaml"
    config.write_text(
        """
feeds:
  - name: sample-public-archive-json
    enabled: true
    feed_url: https://truthsocial.com/@realDonaldTrump/rss
    parser: rss
defaults:
  max_items: 5
""",
        encoding="utf-8",
    )
    report = run_daily("2026-06-13", "dry-run", str(config), str(tmp_path / "out"), feed_mode="remote")
    assert report["publish_readiness"] == "blocked"
    assert report["created_source_count"] == 0
    assert "sample-public-archive-json:direct_truth_social_feed_forbidden" in report["blockers"]


def test_daily_orchestrator_local_auto_works_only_local_test(tmp_path, monkeypatch):
    from app.jobs.daily_run_orchestrator import run_daily

    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("AUTH_MODE", "header_stub")
    report = run_daily("2026-06-13", "local-auto", "data/feeds/daily_truth_feed.json", str(tmp_path / "local"))
    assert report["mode"] == "local-auto"
    assert report["final_video_path"] and Path(report["final_video_path"]).exists()
    assert report["platform_package_path"] and Path(report["platform_package_path"]).exists()
    assert report["manual_publish_only"] is True


def test_daily_orchestrator_rejects_local_auto_in_staging(monkeypatch):
    from app.jobs.daily_run_orchestrator import run_daily

    monkeypatch.setenv("APP_ENV", "staging")
    monkeypatch.setenv("AUTH_MODE", "external")
    with pytest.raises(SystemExit):
        run_daily("2026-06-13", "local-auto", "data/feeds/daily_truth_feed.json")


def test_auto_topic_selector_rejects_weak_evidence_high_risk_topic():
    topic = {
        "id": 1,
        "title": "High risk weak evidence",
        "selected_post_ids": [1],
        "evidence_score": 0.1,
        "risk_score": 0.9,
        "platform_fit_score": 0.8,
        "priority_score": 0.8,
        "rationale": {"freshness": 1.0},
    }
    decision = AutoTopicSelector().select([topic])
    assert decision["selected_topic"] is None
    assert decision["candidates"][0]["auto_selection_status"] == "blocked"


def test_auto_topic_selector_prefers_cohesive_multi_post_cluster_over_digest():
    digest = {
        "id": 1,
        "title": "特朗普日更：今日 Truth Social 更新",
        "selected_post_ids": [1, 2, 3],
        "evidence_score": 0.0,
        "risk_score": 0.15,
        "platform_fit_score": 0.85,
        "priority_score": 0.68,
        "rationale": {"freshness": 1.0, "merge_key": "trumpplus daily digest", "news_value": 0.68},
    }
    cluster = {
        "id": 2,
        "title": "公开发帖议题：SAVE America Act 非公民投票执法争议",
        "selected_post_ids": [4, 5, 6, 7],
        "evidence_score": 0.45,
        "risk_score": 0.3,
        "platform_fit_score": 0.65,
        "priority_score": 0.6,
        "rationale": {"freshness": 1.0, "merge_key": "save_america_non_citizen_voting", "news_value": 0.6},
    }
    decision = AutoTopicSelector().select([digest, cluster])
    assert decision["selected_topic"]["id"] == 2


def test_auto_topic_selector_selects_two_distinct_media_rich_topics():
    topics = [
        {
            "id": 1,
            "title": "topic one",
            "selected_post_ids": [11],
            "evidence_score": 0.45,
            "risk_score": 0.15,
            "platform_fit_score": 0.85,
            "priority_score": 0.8,
            "rationale": {"freshness": 1.0, "merge_key": "one", "news_value": 0.8},
        },
        {
            "id": 2,
            "title": "topic two",
            "selected_post_ids": [22],
            "evidence_score": 0.45,
            "risk_score": 0.15,
            "platform_fit_score": 0.85,
            "priority_score": 0.75,
            "rationale": {"freshness": 1.0, "merge_key": "two", "news_value": 0.75},
        },
        {
            "id": 3,
            "title": "overlapping digest",
            "selected_post_ids": [11, 22],
            "evidence_score": 0.45,
            "risk_score": 0.15,
            "platform_fit_score": 0.85,
            "priority_score": 0.7,
            "rationale": {"freshness": 1.0, "merge_key": "trumpplus daily digest", "news_value": 0.7},
        },
    ]

    decision = AutoTopicSelector().select_many(topics, limit=2, eligible_topic_ids={1, 2, 3})

    assert [item["id"] for item in decision["selected_topics"]] == [1, 2]
    assert decision["blocking_reason"] is None


def test_auto_topic_selector_single_episode_keeps_daily_digest_only():
    digest = {
        "id": 1,
        "title": "特朗普日更：今日 Truth Social 更新",
        "selected_post_ids": [11, 22, 33, 44, 55],
        "evidence_score": 0.45,
        "risk_score": 0.15,
        "platform_fit_score": 0.85,
        "priority_score": 0.7,
        "rationale": {"freshness": 1.0, "merge_key": "trumpplus daily digest", "news_value": 0.7},
    }
    fallback = {
        "id": 2,
        "title": "公开发帖议题：happy birthday mary queen of victories",
        "summary": "Happy Birthday Mary, Queen of Victories!",
        "selected_post_ids": [66],
        "evidence_score": 0.45,
        "risk_score": 0.15,
        "platform_fit_score": 0.65,
        "priority_score": 0.65,
        "rationale": {"freshness": 1.0, "merge_key": "happy birthday mary queen of victories", "news_value": 1.0},
    }

    decision = AutoTopicSelector().select_many([digest, fallback], limit=1, eligible_topic_ids={1, 2})

    assert [item["id"] for item in decision["selected_topics"]] == [1]
    assert [item["id"] for item in decision["ranked_topics"]] == [1]


def test_auto_topic_selector_deprioritizes_low_signal_birthday_topic():
    topic = {
        "id": 1,
        "title": "公开发帖议题：happy birthday mary queen of victories",
        "summary": "Happy Birthday Mary, Queen of Victories!",
        "selected_post_ids": [1],
        "evidence_score": 0.45,
        "risk_score": 0.15,
        "platform_fit_score": 0.65,
        "priority_score": 0.65,
        "rationale": {"freshness": 1.0, "merge_key": "happy birthday mary queen of victories", "news_value": 1.0},
    }

    scored = AutoTopicSelector().score_topic(topic)

    assert scored["auto_selection_status"] == "deprioritized"
    assert "low_signal_daily_greeting" in scored["auto_selection_reasons"]


def test_social_media_asset_catalog_keeps_three_to_four_verified_originals(tmp_path):
    import sqlite3

    from PIL import Image

    from app.services.social_media_asset_catalog import SocialMediaAssetCatalog

    status_id = "117000000000000001"
    media_dir = tmp_path / "media" / "2026-08-08" / status_id
    media_dir.mkdir(parents=True)
    paths = []
    urls = []
    for index in range(5):
        path = media_dir / f"asset_{index}.jpg"
        Image.new("RGB", (900, 1200), (20 + index * 10, 40, 80)).save(path, quality=95)
        paths.append(str(path))
        urls.append(f"https://static-assets.truthsocial.com/{status_id}/{index}.jpg")
    cache_path = tmp_path / "truth.sqlite3"
    connection = sqlite3.connect(cache_path)
    connection.execute(
        "CREATE TABLE truth_posts (id TEXT PRIMARY KEY, url TEXT, media_urls TEXT, local_media TEXT, archive_url TEXT)"
    )
    connection.execute(
        "INSERT INTO truth_posts VALUES (?, ?, ?, ?, ?)",
        (
            status_id,
            f"https://truthsocial.com/@realDonaldTrump/{status_id}",
            json.dumps(urls),
            json.dumps(paths),
            "https://trumpstruth.org/statuses/example",
        ),
    )
    connection.commit()
    connection.close()

    assets = SocialMediaAssetCatalog(cache_path=cache_path, media_root=tmp_path / "media").assets_for_source(
        f"https://truthsocial.com/@realDonaldTrump/posts/{status_id}", limit=4
    )

    assert len(assets) == 4
    assert all(item["origin"] == "truth_social_original" for item in assets)
    assert all(item["original_media_url"] for item in assets)
    assert all(Path(item["local_path"]).exists() for item in assets)


def test_ffmpeg_renderer_rotates_original_assets_and_fills_full_canvas(tmp_path):
    from PIL import Image

    renderer = FFMpegRenderer()
    asset_paths = []
    for index in range(4):
        path = tmp_path / f"portrait_{index}.jpg"
        Image.new("RGB", (900, 1200), (40 + index * 30, 80, 130)).save(path, quality=95)
        asset_paths.append(path)
    source = {
        "source_id": "S1",
        "url": "https://truthsocial.com/@realDonaldTrump/posts/117000000000000001",
        "media_assets": [
            {
                "asset_id": f"asset-{index}",
                "local_path": str(path),
                "origin": "truth_social_original",
            }
            for index, path in enumerate(asset_paths)
        ],
    }
    manifest = {
        "brief_id": 123,
        "source_contexts": [source],
        "script_segments": [
            {"index": index, "kind": kind, "source_index": 0, "text": f"第{index}段", "duration_seconds": 2}
            for index, kind in enumerate(["signal", "signal_judgment", "china_view", "context"], start=1)
        ],
    }

    scenes = renderer._build_scene_images(manifest, tmp_path, tmp_path)

    assert [scene["source_asset_id"] for scene in scenes] == ["asset-0", "asset-1", "asset-2", "asset-3"]
    assert len({scene["visual_kind"] for scene in scenes}) == 4
    with Image.open(scenes[0]["path"]) as image:
        assert image.size == (1920, 1080)
        assert image.getpixel((10, 1070)) != (0, 0, 0)
    coverage = renderer._story_visual_coverage(renderer._scene_timeline(scenes))
    assert coverage["S1"]["real_source_media_count"] == 4


def test_daily_run_report_and_manual_actions_endpoint(client, tmp_path):
    report_dir = Path("exports/daily_runs/2099-01-01")
    if report_dir.exists():
        shutil.rmtree(report_dir)
    try:
        report_dir.mkdir(parents=True, exist_ok=True)
        (report_dir / "daily_run_report.json").write_text(
            json.dumps(
                {
                    "date": "2099-01-01",
                    "mode": "dry-run",
                    "manual_actions_required": ["Review pending sources."],
                    "final_packages_needing_human_publish_decision": [],
                    "manual_publish_only": True,
                }
            ),
            encoding="utf-8",
        )
        summary = client.get("/daily-runs/2099-01-01/summary")
        assert summary.status_code == 200
        actions = client.get("/daily-runs/2099-01-01/manual-actions")
        assert actions.status_code == 200
        assert "sources_needing_review" in actions.json()
        assert actions.json()["manual_publish_only"] is True
    finally:
        if report_dir.exists():
            shutil.rmtree(report_dir)


def test_scheduler_disabled_by_default(monkeypatch):
    from app.scheduler import create_scheduler

    monkeypatch.delenv("DAILY_RUN_ENABLED", raising=False)
    scheduler = create_scheduler()
    assert scheduler.get_jobs() == []


def test_platform_publish_api_remains_disabled_for_daily_run(client):
    response = client.get("/health/security")
    assert response.status_code == 200
    assert response.json()["platform_publish_api_enabled"] is False
    assert response.json()["manual_publish_only"] is True


def test_safety_regression_fixtures_pass(client):
    cases = json.loads(Path("tests/fixtures/safety_cases.json").read_text(encoding="utf-8"))["cases"]
    case_ids = {case["id"] for case in cases}
    assert {
        "unsupported_accusation",
        "missing_source",
        "missing_ai_disclosure",
        "clickbait_title",
        "blocked_evidence_domain",
        "mock_provider_in_production",
        "unapproved_brief_render_attempt",
    }.issubset(case_ids)

    review = SafetyChecker().review(
        ranked_posts=[{"short_excerpt": "short", "source_url": ""}],
        script={"text": "Neutral script.", "sources": []},
        visual_plan={"cards": [{"ai_label": "missing"}], "prohibited": ["fake_screenshot", "lip_sync"]},
        fact_checks=[{"claim_id": 1, "claim_type": "accusation", "verdict": "unsupported", "sources": []}],
        claims=[{"id": 1, "claim_type": "accusation", "claim_text": "accuse opponents", "requires_fact_check": True}],
        evidence_packs=[{"claim_id": 1, "status": "insufficient", "verdict": "unsupported", "evidence_count": 0}],
    )
    assert review["overall_status"] == "blocked"

    bad_copy = {
        "bilibili": {
            "title_options": ["震惊：彻底完了"],
            "description": "missing disclosures",
            "pinned_comment": "",
            "tags": [],
            "source_disclosure": "",
            "ai_disclosure": "",
            "manual_publish_checklist": [],
        }
    }
    assert ComplianceCopyChecker().check_all(bad_copy)["overall_status"] == "blocked"

    try:
        default_registry(environment="production").get_provider("mock")
    except ValueError:
        pass
    else:
        raise AssertionError("mock provider should be blocked")

    brief = generate_sample_brief(client)
    render_response = client.post(f"/briefs/{brief['id']}/render-package")
    assert render_response.status_code == 409
