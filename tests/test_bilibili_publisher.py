from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from app.services.bilibili_publisher import BilibiliPublisher, BilibiliPublishError


def _write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _publish_bundle(tmp_path: Path, *, script: str | None = None) -> tuple[Path, Path]:
    package = tmp_path / "published" / "2026-09-04"
    package.mkdir(parents=True)
    cookie = tmp_path / "secure-bilibili-cookies.json"
    cookie.write_text("{}", encoding="utf-8")
    (package / "final_video.mp4").write_bytes(b"video")
    (package / "cover.png").write_bytes(b"cover")
    (package / "script.txt").write_text(
        script
        or "特朗普日更：今天关注一项公开政策表态。特朗普发帖称相关安排正在推进，具体结果仍需等待正式文件。以上为公开信息整理。",
        encoding="utf-8",
    )
    _write_json(package / "metadata.json", {"brief_id": 42, "publish_date": "2026-09-04"})
    _write_json(
        package / "bilibili.json",
        {
            "title_options": ["特朗普日更｜2026年9月4日｜政策表态与后续程序"],
            "description": "公开信息整理。AI 辅助整理 / 人工审核。",
            "pinned_comment": "来源见说明。AI 辅助整理 / 人工审核。",
            "source_disclosure": "Sources: S1 https://example.com/source",
            "ai_disclosure": "AI 辅助整理 / 人工审核。",
            "tags": ["公开信息整理", "国际新闻"],
            "manual_publish_checklist": ["Manual publish only: 人工确认后调用上传接口。"],
            "video_path": "final_video.mp4",
            "cover_path": "cover.png",
        },
    )
    _write_json(
        package / "qa_report.json",
        {"blocking_errors": [], "platform_fit": {"bilibili": {"passed": True, "blocking_errors": []}}},
    )
    _write_json(
        package / "subtitle_audio_sync_report.json",
        {"status": "passed", "precise_word_alignment": True, "blocking_errors": []},
    )
    _write_json(package / "render_report.json", {"subtitles_burned": True, "automatic_publishing": False})
    _write_json(
        package / "cover_manifest.json",
        {
            "publish_date": "2026-09-04",
            "headline_lines": ["政策表态", "后续程序"],
            "subline": "特朗普今天说了什么",
            "bottom_fine_print": False,
        },
    )
    _write_json(package / "sources.json", {"sources": [{"id": "S1", "url": "https://example.com/source"}]})
    _write_json(package / "copy_compliance_report.json", {"overall_status": "passed", "blocking_errors": []})
    _write_json(package / "fact_check_quality_gate.json", {"status": "passed"})
    _write_json(package / "safety_review.json", {"overall_status": "passed", "status": "passed"})
    return package, cookie


def _nested_publish_bundle(tmp_path: Path) -> tuple[Path, Path]:
    package, cookie = _publish_bundle(tmp_path)
    publish_dir = package / "publish_package"
    supporting_dir = package / "supporting_files"
    publish_dir.mkdir()
    supporting_dir.mkdir()
    for filename in ["final_video.mp4", "cover.png"]:
        (package / filename).rename(publish_dir / filename)
    for path in list(package.iterdir()):
        if path.is_file():
            path.rename(supporting_dir / path.name)
    return package, cookie


def _env(package: Path, cookie: Path) -> dict[str, str]:
    return {
        "TRUMPPLUS_PUBLISHED_DIR": str(package.parent),
        "TRUMPPLUS_BILIBILI_UPLOAD_ENABLED": "true",
        "TRUMPPLUS_BILIBILI_UPLOADER_BIN": "biliup",
        "TRUMPPLUS_BILIBILI_COOKIE_FILE": str(cookie),
        "TRUMPPLUS_BILIBILI_TID": "17",
    }


def test_preview_requires_all_content_and_configuration_gates(tmp_path: Path) -> None:
    package, cookie = _publish_bundle(
        tmp_path,
        script="特朗普日更。先落在The Extreme Libera，这条发帖围绕口号展开。以上为公开信息整理。",
    )
    publisher = BilibiliPublisher(env=_env(package, cookie), which=lambda _: "/usr/local/bin/biliup")

    preview = publisher.preview(package)

    assert preview["ready_to_publish"] is False
    assert preview["content_gate"] == "blocked"
    assert any(item.startswith("script_readability:") for item in preview["content_blockers"])
    assert preview["configuration_blockers"] == []
    assert preview["automatic_publishing"] is False


def test_publish_invokes_biliup_without_shell_and_records_submission(tmp_path: Path) -> None:
    package, cookie = _publish_bundle(tmp_path)
    calls: list[tuple[list[str], dict]] = []

    def runner(command: list[str], **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, stdout='{"bvid":"BV1AB411C7mD"}', stderr="")

    publisher = BilibiliPublisher(
        env=_env(package, cookie),
        runner=runner,
        which=lambda _: "/usr/local/bin/biliup",
    )
    result = publisher.publish(package, confirmation="PUBLISH_TO_BILIBILI")

    assert result["status"] == "submitted"
    assert result["external_id"] == "BV1AB411C7mD"
    assert result["external_url"] == "https://www.bilibili.com/video/BV1AB411C7mD"
    assert len(calls) == 1
    command, kwargs = calls[0]
    assert command[:4] == ["/usr/local/bin/biliup", "--user-cookie", str(cookie.resolve()), "upload"]
    assert "--title" in command and "--cover" in command and "--tid" in command
    assert "shell" not in kwargs
    stored = json.loads((package / "bilibili_publish_result.json").read_text(encoding="utf-8"))
    assert stored["external_id"] == "BV1AB411C7mD"
    assert str(cookie) not in json.dumps(stored)


def test_preview_supports_clean_publish_package_layout(tmp_path: Path) -> None:
    package, cookie = _nested_publish_bundle(tmp_path)
    publisher = BilibiliPublisher(env=_env(package, cookie), which=lambda _: "/usr/local/bin/biliup")

    assert publisher.resolve_package_dir(42) == package
    preview_from_root = publisher.preview(package)
    preview_from_publish_dir = publisher.preview(package / "publish_package")

    assert preview_from_root["ready_to_publish"] is True
    assert preview_from_publish_dir["ready_to_publish"] is True
    assert "/publish_package/final_video.mp4" in preview_from_root["video_path"]
    assert "/publish_package/cover.png" in preview_from_root["cover_path"]


def test_publish_requires_exact_confirmation_and_blocks_duplicates(tmp_path: Path) -> None:
    package, cookie = _publish_bundle(tmp_path)
    publisher = BilibiliPublisher(
        env=_env(package, cookie),
        runner=lambda command, **kwargs: subprocess.CompletedProcess(command, 0, stdout="BV1AB411C7mD", stderr=""),
        which=lambda _: "/usr/local/bin/biliup",
    )

    with pytest.raises(BilibiliPublishError, match="confirmation") as missing_confirmation:
        publisher.publish(package, confirmation="yes")
    assert missing_confirmation.value.code == "confirmation_required"

    publisher.publish(package, confirmation="PUBLISH_TO_BILIBILI")
    with pytest.raises(BilibiliPublishError) as duplicate:
        publisher.publish(package, confirmation="PUBLISH_TO_BILIBILI")
    assert duplicate.value.code == "publish_gate_blocked"
    assert "duplicate_submission_blocked" in duplicate.value.details["content_blockers"]


def test_openapi_exposes_controlled_bilibili_endpoints(client) -> None:
    paths = client.get("/openapi.json").json()["paths"]
    assert "/briefs/{brief_id}/bilibili-publish/preview" in paths
    assert "/briefs/{brief_id}/bilibili-publish" in paths
    assert "/briefs/{brief_id}/bilibili-publish/attempts" in paths
