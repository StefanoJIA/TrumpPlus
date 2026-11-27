from __future__ import annotations

import json
import shutil
from pathlib import Path

from app.renderers.ffmpeg_stub import check_render_readiness
from app.services.card_renderer import CardRenderer
from app.services.subtitle_generator import SubtitleGenerator
from app.services.social_media_asset_catalog import SocialMediaAssetCatalog
from app.services.video_template_config import load_video_template_config


class RenderPackageBuilder:
    def __init__(self, base_dir: Path | None = None):
        self.base_dir = base_dir or Path("exports/render_packages")

    def build(self, brief_payload: dict) -> dict:
        brief_id = brief_payload["id"]
        output_dir = self.base_dir / f"brief_{brief_id}"
        if output_dir.exists():
            shutil.rmtree(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

        script_text = brief_payload["script"]["text"]
        (output_dir / "script.txt").write_text(script_text, encoding="utf-8")
        template_config = load_video_template_config()
        script_segments = self._script_segments(brief_payload)
        duration_target_seconds = int(round(sum(segment["duration_seconds"] for segment in script_segments))) or 60
        subtitle_result = SubtitleGenerator(max_chars=int(template_config.get("subtitle_max_chars", 22))).generate(
            script_text,
            output_dir,
            duration_target_seconds=duration_target_seconds,
            script_segments=script_segments,
        )
        rendered_cards = CardRenderer(template_config=template_config).render_cards(brief_payload, output_dir)
        sources_path = output_dir / "sources.json"
        safety_path = output_dir / "safety_review.json"
        sources_path.write_text(json.dumps(brief_payload["script"]["sources"], ensure_ascii=False, indent=2), encoding="utf-8")
        safety_path.write_text(json.dumps(brief_payload["safety_review"], ensure_ascii=False, indent=2), encoding="utf-8")

        manifest = self._manifest(brief_payload, subtitle_result["items"], rendered_cards, script_segments, template_config)
        (output_dir / "media_selection.json").write_text(
            json.dumps(
                {
                    "brief_id": brief_id,
                    "minimum_assets_per_source": int(template_config.get("source_media_minimum", 3)),
                    "maximum_assets_per_source": int(template_config.get("source_media_maximum", 4)),
                    "sources": manifest.get("source_contexts", []),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        manifest_path = output_dir / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        (output_dir / "README_RENDER.md").write_text(self._readme(brief_payload), encoding="utf-8")
        readiness = check_render_readiness(output_dir)
        manifest["output_files"]["readiness_report"] = "readiness_report.json"
        manifest["ffmpeg_stub_readiness"] = readiness
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

        source_contexts = self._source_contexts(brief_payload)
        return {
            "output_dir": str(output_dir),
            "manifest_path": str(manifest_path),
            "manifest": manifest,
            "readiness_report": readiness,
        }

    def _manifest(
        self,
        brief_payload: dict,
        subtitles: list[dict],
        cards: list[dict],
        segments: list[dict],
        template_config: dict,
    ) -> dict:
        visual_cards = []
        card_duration = 60 / max(1, len(cards))
        for index, card in enumerate(cards):
            visual_cards.append(
                {
                    "scene_type": card["scene_type"],
                    "duration_seconds": round(card_duration, 2),
                    "image_path": card["filename"],
                    "subtitle_range": [max(1, index * 2 + 1), min(len(subtitles), index * 2 + 2)],
                    "is_sources_card": card.get("is_sources_card", False),
                    "corner_label_text": card.get("corner_label_text"),
                    "contains_source_summary": card.get("contains_source_summary", False),
                    "contains_compliance_summary": card.get("contains_compliance_summary", False),
                }
            )
        duration_target_seconds = int(round(sum(segment["duration_seconds"] for segment in segments))) or 60
        source_contexts = self._source_contexts(brief_payload)
        return {
            "brief_id": brief_payload["id"],
            "title": brief_payload["title"],
            "duration_target_seconds": duration_target_seconds,
            "aspect_ratio": "16:9",
            "style_profile": brief_payload["script"].get("style_profile", {"name": "trump_plus_news_explainer"}),
            "template_settings": {
                "show_corner_compliance_label": bool(template_config.get("show_corner_compliance_label", False)),
                "show_corner_source_label": bool(template_config.get("show_corner_source_label", False)),
                "show_source_on_final_card": bool(template_config.get("show_source_on_final_card", True)),
                "show_compliance_on_final_card": bool(template_config.get("show_compliance_on_final_card", True)),
                "subtitle_style": template_config.get("subtitle_style", {}),
                "timing_mode": template_config.get("timing_mode", "speech_boundary_locked"),
                "subtitle_audio_sync_tolerance_seconds": float(template_config.get("subtitle_audio_sync_tolerance_seconds", 0.2)),
                "require_word_boundaries_for_edge_tts": bool(template_config.get("require_word_boundaries_for_edge_tts", True)),
            },
            "script_segments": segments,
            "subtitle_items": subtitles,
            "visual_cards": visual_cards,
            "source_cards": [
                {"source_id": f"S{index}", "url": source.get("url"), "type": source.get("type", "source")}
                for index, source in enumerate(brief_payload["script"]["sources"], start=1)
            ],
            "source_contexts": source_contexts,
            "safety_labels": ["信息整理卡 / AI 生成示意图", "No fake screenshots", "No voice impersonation", "No auto publishing"],
            "output_files": {
                "manifest": "manifest.json",
                "script": "script.txt",
                "subtitles_srt": "subtitles.srt",
                "subtitles_json": "subtitles.json",
                "cover": "cover.png",
                "topic_card": "card_01_topic.png",
                "fact_check_card": "card_02_fact_check.png",
                "timeline_card": "card_03_timeline.png",
                "sources_card": "card_04_sources.png",
                "sources": "sources.json",
                "media_selection": "media_selection.json",
                "safety_review": "safety_review.json",
                "readme": "README_RENDER.md",
            },
        }

    def _script_segments(self, brief_payload: dict) -> list[dict]:
        script_source_segments = brief_payload["script"].get("segments") or []
        script_lines = [line for line in brief_payload["script"]["text"].splitlines() if line.strip()]
        if script_source_segments:
            return [
                {
                    "index": index,
                    "text": segment.get("text", ""),
                    "duration_seconds": float(segment.get("duration_seconds") or 5.0),
                    "kind": segment.get("kind", "narration"),
                    "source_index": segment.get("source_index"),
                }
                for index, segment in enumerate(script_source_segments, start=1)
            ]
        segment_count = len(script_lines)
        segment_duration = round(60 / max(1, segment_count), 2)
        return [
            {"index": index, "text": line, "duration_seconds": segment_duration, "kind": "narration", "source_index": None}
            for index, line in enumerate(script_lines, start=1)
        ]

    def _source_contexts(self, brief_payload: dict) -> list[dict]:
        catalog = SocialMediaAssetCatalog()
        template_config = load_video_template_config()
        minimum = int(template_config.get("source_media_minimum", 3))
        maximum = int(template_config.get("source_media_maximum", 4))
        posts_by_url = {
            str(post.get("source_url") or ""): post
            for post in brief_payload.get("ranked_posts", [])
            if post.get("source_url")
        }
        contexts = []
        for index, source in enumerate(brief_payload["script"].get("sources", []), start=1):
            url = str(source.get("url") or "")
            post = posts_by_url.get(url, {})
            media_assets = catalog.assets_for_source(url, limit=maximum)
            contexts.append(
                {
                    "source_id": f"S{index}",
                    "url": url,
                    "post_id": source.get("post_id"),
                    "type": source.get("type", "source"),
                    "topic": post.get("topic"),
                    "summary": post.get("summary"),
                    "short_excerpt": post.get("short_excerpt"),
                    "published_at": post.get("published_at"),
                    "media_assets": media_assets,
                    "media_asset_count": len(media_assets),
                    "media_requirement_status": "passed" if minimum <= len(media_assets) <= maximum else "blocked",
                }
            )
        return contexts

    def _readme(self, brief_payload: dict) -> str:
        return "\n".join(
            [
                "# Daily Truth Brief Render Package",
                "",
                "This directory contains local production assets only. It does not include generated MP4, TTS, voice cloning, lip sync, or automatic publishing.",
                "",
                "Visual cards are labeled `信息整理卡 / AI 生成示意图` and must not be used as fake social-media screenshots.",
                "Subtitle, scene, and video timing must use measured speech audio. Edge TTS production renders require segmented word-boundary alignment and a passing `subtitle_audio_sync_report.json`.",
                "",
                f"Brief ID: {brief_payload['id']}",
                f"Title: {brief_payload['title']}",
            ]
        )
