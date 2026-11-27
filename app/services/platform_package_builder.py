from __future__ import annotations

import json
import shutil
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from app.services.compliance_copy_checker import ComplianceCopyChecker
from app.services.platform_copy_generator import PlatformCopyGenerator
from app.services.published_output_organizer import PublishedOutputOrganizer
from app.services.video_qa_analyzer import VideoQAAnalyzer


class PlatformPackageBuilder:
    def __init__(self, base_dir: Path | None = None):
        self.base_dir = base_dir or Path("exports/platform_packages")
        self.copy_generator = PlatformCopyGenerator()

    def build(self, brief_payload: dict, final_video_payload: dict) -> dict:
        brief_id = brief_payload["id"]
        output_dir = self.base_dir / f"brief_{brief_id}"
        if output_dir.exists():
            shutil.rmtree(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

        video_path = Path(final_video_payload["video_path"])
        if not video_path.exists():
            raise FileNotFoundError(f"final_video.mp4 not found: {video_path}")
        copied_video_path = output_dir / "final_video.mp4"
        shutil.copy2(video_path, copied_video_path)
        cover_assets = self._copy_cover_assets(brief_id, output_dir, final_video_payload)
        media_selection = self._copy_media_selection(brief_id, output_dir, final_video_payload)

        profiles = self.copy_generator.load_profiles()
        qa_report = VideoQAAnalyzer().analyze(copied_video_path, profiles)
        sync_report = self._subtitle_audio_sync_report(final_video_payload, video_path)
        qa_report["subtitle_audio_sync"] = sync_report
        qa_report["source_media_selection"] = media_selection
        if str(final_video_payload.get("tts_provider") or "") == "edge_tts" and sync_report.get("status") != "passed":
            qa_report["blocking_errors"].append("subtitle_audio_sync_not_passed")
        elif sync_report.get("status") != "passed":
            qa_report["warnings"].append("subtitle/audio timing is preview-only; use Edge word-boundary mode for production")
        if media_selection.get("status") == "blocked":
            qa_report["blocking_errors"].append("source_media_selection_not_passed")
        platform_copies = self.copy_generator.generate_all(brief_payload, {"video_path": str(copied_video_path)})
        copy_report = ComplianceCopyChecker().check_all(platform_copies)
        gate_report = brief_payload.get("fact_check_quality_gate") or {}
        evidence_summary = {
            "brief_id": brief_id,
            "evidence_packs": brief_payload.get("evidence_packs") or [],
            "claim_coverage": gate_report.get("claim_coverage", []),
            "missing_evidence_claims": gate_report.get("missing_evidence_claims", []),
            "weak_evidence_claims": gate_report.get("weak_evidence_claims", []),
            "high_risk_claims": gate_report.get("high_risk_claims", []),
        }

        for platform, payload in platform_copies.items():
            (output_dir / f"{platform}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        (output_dir / "qa_report.json").write_text(json.dumps(qa_report, ensure_ascii=False, indent=2), encoding="utf-8")
        (output_dir / "subtitle_audio_sync_report.json").write_text(
            json.dumps(sync_report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (output_dir / "copy_compliance_report.json").write_text(
            json.dumps(copy_report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (output_dir / "evidence_summary.json").write_text(
            json.dumps(evidence_summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (output_dir / "fact_check_quality_gate.json").write_text(
            json.dumps(gate_report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (output_dir / "sources.json").write_text(
            json.dumps(self._sources_with_archives(brief_payload), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (output_dir / "safety_review.json").write_text(
            json.dumps(brief_payload["safety_review"], ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (output_dir / "MANUAL_PUBLISH_CHECKLIST.md").write_text(
            self._manual_checklist(platform_copies), encoding="utf-8"
        )
        (output_dir / "README_PLATFORM_PACKAGE.md").write_text(self._readme(brief_id), encoding="utf-8")

        package_path = output_dir / "platform_package.zip"
        self._zip_dir(output_dir, package_path)
        published = PublishedOutputOrganizer().archive(brief_payload, final_video_payload, output_dir)
        return {
            "output_dir": str(output_dir),
            "package_path": str(package_path),
            "published_output_dir": published["output_dir"],
            "qa_report_path": str(output_dir / "qa_report.json"),
            "qa_report": qa_report,
            "copy_compliance_report": copy_report,
            "evidence_summary": evidence_summary,
            "fact_check_quality_gate": gate_report,
            "subtitle_audio_sync_report": sync_report,
            "platform_copies": platform_copies,
            "cover_assets": cover_assets,
            "media_selection": media_selection,
        }

    def _copy_cover_assets(self, brief_id: int, output_dir: Path, final_video_payload: dict) -> dict[str, str]:
        render_package_dir = final_video_payload.get("render_package_dir")
        source_dir = Path(render_package_dir) if render_package_dir else Path("exports/render_packages") / f"brief_{brief_id}"
        copied: dict[str, str] = {}
        for filename in ["cover.png", "card_01_topic.png"]:
            source = source_dir / filename
            if not source.exists():
                continue
            target = output_dir / filename
            shutil.copy2(source, target)
            copied[filename] = str(target)
        return copied

    def _copy_media_selection(self, brief_id: int, output_dir: Path, final_video_payload: dict) -> dict:
        render_package_dir = final_video_payload.get("render_package_dir")
        source_dir = Path(render_package_dir) if render_package_dir else Path("exports/render_packages") / f"brief_{brief_id}"
        source = source_dir / "media_selection.json"
        if not source.exists():
            return {"status": "not_applicable", "sources": [], "blocking_errors": []}
        payload = json.loads(source.read_text(encoding="utf-8"))
        target = output_dir / "media_selection.json"
        shutil.copy2(source, target)
        truth_sources = [
            item
            for item in payload.get("sources", [])
            if "truthsocial.com/" in str(item.get("url") or "")
        ]
        blocking_errors = [
            f"{item.get('source_id')}:found_{int(item.get('media_asset_count') or 0)}"
            for item in truth_sources
            if item.get("media_requirement_status") != "passed"
        ]
        return {
            "status": "passed" if not blocking_errors else "blocked",
            "path": str(target),
            "source_count": len(truth_sources),
            "sources": truth_sources,
            "blocking_errors": blocking_errors,
        }

    def _subtitle_audio_sync_report(self, final_video_payload: dict, video_path: Path) -> dict:
        candidates = []
        if final_video_payload.get("report_path"):
            candidates.append(Path(str(final_video_payload["report_path"])))
        candidates.extend([video_path.parent / "render_report.json", video_path.parent / "subtitle_audio_sync_report.json"])
        for path in candidates:
            if not path.exists():
                continue
            payload = json.loads(path.read_text(encoding="utf-8"))
            if path.name == "render_report.json":
                payload = payload.get("subtitle_audio_sync") or {}
            if payload:
                return payload
        return {
            "status": "missing",
            "precise_word_alignment": False,
            "blocking_errors": ["missing_subtitle_audio_sync_report"],
            "warnings": [],
        }

    def _sources_with_archives(self, brief_payload: dict) -> list[dict]:
        sources = [dict(source) for source in (brief_payload.get("script") or {}).get("sources", [])]
        archive_by_url: dict[str, str] = {}
        for pack in brief_payload.get("evidence_packs") or []:
            for evidence in pack.get("evidence_items") or []:
                source_url = str(evidence.get("source_url") or "")
                archive_url = str(evidence.get("archive_url") or (evidence.get("source") or {}).get("archive_url") or "")
                if source_url and archive_url:
                    archive_by_url[source_url] = archive_url
        for source in sources:
            archive_url = archive_by_url.get(str(source.get("url") or ""))
            if archive_url:
                source["archive_url"] = archive_url
        return sources

    def _zip_dir(self, output_dir: Path, package_path: Path) -> None:
        with ZipFile(package_path, "w", ZIP_DEFLATED) as archive:
            for path in output_dir.iterdir():
                if path.is_file() and path != package_path:
                    archive.write(path, path.name)

    def _manual_checklist(self, platform_copies: dict) -> str:
        first = next(iter(platform_copies.values()))
        return "\n".join(
            ["# Manual Publish Checklist", ""]
            + [f"- {item}" for item in first["manual_publish_checklist"]]
            + ["- Confirm subtitle_audio_sync_report.json status is passed before publishing.", ""]
        )

    def _readme(self, brief_id: int) -> str:
        return "\n".join(
            [
                "# Daily Truth Brief Platform Package",
                "",
                "This package is for pre-publish platform adaptation. The daily job does not upload it automatically.",
                "",
                "Contents include neutral title options, descriptions, tags, source disclosure, AI/manual-review disclosure, video QA, copy compliance, and a manual publishing checklist.",
                "",
                "Compliance boundaries:",
                "- A Bilibili upload requires a separate admin API call, a passing QA gate, and the exact confirmation phrase.",
                "- Manual publish only: every upload is initiated by a human admin.",
                "- No automatic publishing from the daily automation.",
                "- No political mobilization or voting guidance.",
                "- No Trump voice, celebrity voice, voice clone, lip sync, fake screenshots, or unauthorized news images.",
                "- Keep sources and `AI 辅助整理 / 人工审核` visible in platform copy.",
                "",
                f"Brief ID: {brief_id}",
            ]
        )
