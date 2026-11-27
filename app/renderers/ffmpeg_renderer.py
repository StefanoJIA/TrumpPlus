import asyncio
import json
import math
import os
import re
from functools import lru_cache
import shutil
import subprocess
import wave
from pathlib import Path

import imageio_ffmpeg
from PIL import Image, ImageChops, ImageDraw, ImageFont

from app.services.audio_script_builder import AudioScriptBuilder
from app.services.subtitle_generator import SubtitleGenerator
from app.services.video_template_config import load_video_template_config
from app.tts.local_stub import LocalStubTTSProvider


WIDTH = 1920
HEIGHT = 1080
IMAGE_HEIGHT = 756
CAPTION_HEIGHT = HEIGHT - IMAGE_HEIGHT
CAPTION_BACKGROUND = (26, 26, 46)
SOURCE_WATERMARK = "来源：Truth Social 公开帖 / 人工审核"
# Episode-specific editorial visuals are runtime data, not source assets.
GENERATED_VISUAL_ROOT = Path("data/generated_visuals")
NEWS_TTS_RATE = "+15%"


class FFMpegRenderer:
    def __init__(self, tts_provider: LocalStubTTSProvider | None = None):
        self.tts_provider = tts_provider or LocalStubTTSProvider()
        self.template_config = load_video_template_config()

    def render(self, render_package_dir: Path, output_dir: Path, voice: str = "neutral_zh", tts_dir: Path | None = None) -> dict:
        render_package_dir = render_package_dir.resolve()
        output_dir = output_dir.resolve()
        output_dir.mkdir(parents=True, exist_ok=True)
        manifest_path = render_package_dir / "manifest.json"
        if not manifest_path.exists():
            raise FileNotFoundError(f"Missing manifest: {manifest_path}")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        source_media_gate = self._source_media_gate(manifest)
        if source_media_gate["status"] == "blocked":
            raise RuntimeError("Source media QA failed: " + "; ".join(source_media_gate["blocking_errors"]))

        audio_script = AudioScriptBuilder().build(manifest, output_dir)
        default_audio_path = output_dir / "audio.wav"
        audio_path, tts_metadata, tts_source, voice_qa_status, speech_alignment = self._prepare_audio(
            audio_script["narration_text"],
            default_audio_path,
            voice,
            tts_dir,
            script_segments=manifest.get("script_segments") or [],
        )
        audio_duration = self._probe_duration(audio_path) or float(manifest.get("duration_target_seconds", 60))
        manifest = self._retime_manifest_for_audio(manifest, audio_duration, speech_alignment=speech_alignment)
        self._write_runtime_subtitle_files(manifest, render_package_dir, output_dir)
        video_path = output_dir / "final_video.mp4"
        concat_path = render_package_dir / "ffmpeg_images.txt"
        scene_images = self._build_scene_images(manifest, render_package_dir, output_dir)
        self._write_runtime_narration_segments(manifest, scene_images, output_dir)
        self._write_scene_timeline(scene_images, output_dir)
        manifest["scene_timeline"] = self._scene_timeline(scene_images)
        sync_report = self._subtitle_audio_sync_report(manifest, audio_duration, tts_metadata, speech_alignment)
        self._write_subtitle_audio_sync_report(output_dir, sync_report)
        if sync_report["blocking_errors"]:
            raise RuntimeError("Subtitle/audio synchronization failed: " + "; ".join(sync_report["blocking_errors"]))
        self._write_concat_file(scene_images, concat_path)
        subtitle_filter = self._subtitle_filter(output_dir / "subtitles.srt", manifest, output_dir)
        # The concat source consists of sparse still-image frames. Convert it to
        # CFR before subtitle evaluation; otherwise a subtitle that starts after
        # the scene's first frame is never rendered and the subtitle-free frame
        # is duplicated for the full scene.
        video_filter = "setsar=1,fps=30"
        if subtitle_filter:
            video_filter = f"{video_filter},{subtitle_filter}"

        command = [
            self._ffmpeg_executable(),
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            concat_path.name,
            "-i",
            str(audio_path),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-c:a",
            "aac",
            "-pix_fmt",
            "yuv420p",
            "-vf",
            video_filter,
            "-shortest",
            "-t",
            f"{audio_duration:.3f}",
            str(video_path),
        ]
        completed = subprocess.run(command, cwd=render_package_dir, text=True, capture_output=True, timeout=180, check=False)
        if completed.returncode != 0:
            report = self._report(
                status="failed",
                manifest=manifest,
                output_dir=output_dir,
                video_path=video_path,
                audio_path=audio_path,
                tts_metadata=tts_metadata,
                tts_source=tts_source,
                voice_qa_status=voice_qa_status,
                subtitles_burned=bool(subtitle_filter),
                subtitle_filter=subtitle_filter,
                sync_report=sync_report,
                error_message=completed.stderr[-4000:],
            )
            raise RuntimeError(report["error_message"])

        video_duration = self._probe_duration(video_path)
        if video_duration is not None:
            sync_report["final_video_duration_seconds"] = round(video_duration, 3)
            sync_report["video_audio_drift_seconds"] = round(abs(video_duration - audio_duration), 3)
            tolerance = float(self.template_config.get("subtitle_audio_sync_tolerance_seconds", 0.2))
            if sync_report["video_audio_drift_seconds"] > tolerance:
                sync_report["blocking_errors"].append(
                    f"final_video_audio_duration_drift:{sync_report['video_audio_drift_seconds']:.3f}s"
                )
                sync_report["status"] = "blocked"
        burn_verification = self._verify_burned_subtitles(video_path, manifest, output_dir)
        sync_report["burned_subtitle_visual_verification"] = burn_verification
        if burn_verification["status"] != "passed":
            sync_report["blocking_errors"].append("burned_subtitles_not_visually_verified")
            sync_report["status"] = "blocked"
        self._write_subtitle_audio_sync_report(output_dir, sync_report)
        sync_error = "; ".join(sync_report["blocking_errors"]) if sync_report["blocking_errors"] else None
        report = self._report(
            status="failed" if sync_error else "rendered",
            manifest=manifest,
            output_dir=output_dir,
            video_path=video_path,
            audio_path=audio_path,
            tts_metadata=tts_metadata,
            tts_source=tts_source,
            voice_qa_status=voice_qa_status,
            subtitles_burned=bool(subtitle_filter),
            subtitle_filter=subtitle_filter,
            sync_report=sync_report,
            error_message=sync_error,
        )
        if sync_report["blocking_errors"]:
            raise RuntimeError("Subtitle/audio synchronization failed: " + "; ".join(sync_report["blocking_errors"]))
        (output_dir / "README_FINAL_VIDEO.md").write_text(self._readme(manifest), encoding="utf-8")
        return report

    def _ffmpeg_executable(self) -> str:
        system = shutil.which("ffmpeg")
        if system and _supports_subtitles_filter(system):
            return system
        bundled = imageio_ffmpeg.get_ffmpeg_exe()
        if _supports_subtitles_filter(bundled):
            return bundled
        return system or bundled

    def _retime_manifest_for_audio(
        self,
        manifest: dict,
        audio_duration: float,
        speech_alignment: dict | None = None,
    ) -> dict:
        manifest = dict(manifest)
        script_segments = [dict(segment) for segment in manifest.get("script_segments", [])]
        target_duration = max(0.1, float(audio_duration))
        alignment_segments = list((speech_alignment or {}).get("segments") or [])
        alignment_by_index = {
            int(segment.get("index") or index): segment
            for index, segment in enumerate(alignment_segments, start=1)
        }
        has_precise_alignment = bool(alignment_segments) and all(
            int(segment.get("index") or index) in alignment_by_index
            for index, segment in enumerate(script_segments, start=1)
        )
        if script_segments and has_precise_alignment:
            for fallback_index, segment in enumerate(script_segments, start=1):
                index = int(segment.get("index") or fallback_index)
                aligned = alignment_by_index[index]
                segment["start_seconds"] = round(float(aligned.get("start_seconds") or 0), 3)
                segment["end_seconds"] = round(float(aligned.get("end_seconds") or 0), 3)
                segment["duration_seconds"] = round(
                    float(aligned.get("duration_seconds") or segment["end_seconds"] - segment["start_seconds"]),
                    3,
                )
        elif script_segments:
            weights = [self._segment_speech_weight(segment) for segment in script_segments]
            weight_sum = sum(weights)
            if weight_sum <= 0:
                weights = [1.0 for _ in script_segments]
                weight_sum = sum(weights)
            for segment, weight in zip(script_segments, weights, strict=False):
                segment["duration_seconds"] = round(target_duration * weight / weight_sum, 3)
            drift = target_duration - sum(float(segment.get("duration_seconds") or 0) for segment in script_segments)
            script_segments[-1]["duration_seconds"] = round(float(script_segments[-1].get("duration_seconds") or 0) + drift, 3)
        manifest["script_segments"] = script_segments
        manifest["duration_target_seconds"] = round(target_duration, 3)
        manifest["audio_duration_seconds"] = round(float(audio_duration), 3)
        subtitle_generator = SubtitleGenerator(max_chars=int(self.template_config.get("subtitle_max_chars", 22)))
        if has_precise_alignment:
            manifest["subtitle_items"] = subtitle_generator.items_from_word_boundaries(script_segments, alignment_segments)
            manifest["subtitle_timing_mode"] = "edge_word_boundary"
        else:
            subtitle_result = subtitle_generator.generate(
                "\n".join(segment.get("text", "") for segment in script_segments),
                Path("/tmp"),
                duration_target_seconds=target_duration,
                script_segments=script_segments,
            )
            manifest["subtitle_items"] = subtitle_result["items"]
            manifest["subtitle_timing_mode"] = "audio_duration_weighted_preview"
        return manifest

    def _segment_speech_weight(self, segment: dict) -> float:
        text = str(segment.get("text") or "")
        cjk_chars = len(re.findall(r"[\u4e00-\u9fff]", text))
        ascii_words = len(re.findall(r"[A-Za-z0-9]+", text))
        punctuation_pauses = len(re.findall(r"[。！？!?；;：:，,]", text)) * 1.8
        base = {
            "show_open": 6.0,
            "show_close": 3.0,
            "signal": 14.0,
            "signal_judgment": 12.0,
            "china_view": 13.0,
            "safety": 4.0,
            "watch_next": 3.0,
        }.get(str(segment.get("kind") or ""), 10.0)
        return max(3.0, base + cjk_chars + ascii_words * 0.7 + punctuation_pauses)

    def _write_runtime_subtitle_files(self, manifest: dict, render_package_dir: Path, output_dir: Path) -> None:
        items = manifest.get("subtitle_items") or []
        srt_text = SubtitleGenerator(max_chars=int(self.template_config.get("subtitle_max_chars", 22))).to_srt(items)
        for directory in [render_package_dir, output_dir]:
            (directory / "subtitles.srt").write_text(srt_text, encoding="utf-8")
            (directory / "subtitles.json").write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")

    def _write_runtime_narration_segments(self, manifest: dict, scene_images: list[dict], output_dir: Path) -> None:
        segments = []
        scenes_by_index = {scene.get("segment_index"): scene for scene in scene_images}
        subtitle_indexes_by_segment: dict[int, list[int]] = {}
        for item in manifest.get("subtitle_items") or []:
            source_segment = item.get("source_segment")
            if source_segment is None:
                continue
            subtitle_indexes_by_segment.setdefault(int(source_segment), []).append(int(item.get("index") or 0))
        cursor = 0.0
        for segment in manifest.get("script_segments", []):
            duration = float(segment.get("duration_seconds") or 0)
            scene = scenes_by_index.get(segment.get("index")) or {}
            subtitle_indexes = subtitle_indexes_by_segment.get(int(segment.get("index") or 0), [])
            segments.append(
                {
                    "index": segment.get("index"),
                    "text": segment.get("text", ""),
                    "start_seconds": round(float(scene.get("start_seconds", cursor)), 3),
                    "end_seconds": round(float(scene.get("end_seconds", cursor + duration)), 3),
                    "duration_seconds": round(duration, 3),
                    "visual_card": str(scene.get("path")) if scene.get("path") else None,
                    "visual_kind": scene.get("visual_kind"),
                    "source_index": segment.get("source_index"),
                    "subtitle_range": [min(subtitle_indexes), max(subtitle_indexes)] if subtitle_indexes else None,
                }
            )
            cursor += duration
        (output_dir / "narration_segments.json").write_text(json.dumps(segments, ensure_ascii=False, indent=2), encoding="utf-8")

    def _write_scene_timeline(self, scene_images: list[dict], output_dir: Path) -> None:
        (output_dir / "scene_timeline.json").write_text(json.dumps(self._scene_timeline(scene_images), ensure_ascii=False, indent=2), encoding="utf-8")

    def _scene_timeline(self, scene_images: list[dict]) -> list[dict]:
        return [
            {
                "segment_index": scene.get("segment_index"),
                "start_seconds": round(float(scene.get("start_seconds") or 0), 3),
                "end_seconds": round(float(scene.get("end_seconds") or 0), 3),
                "duration_seconds": round(float(scene.get("duration_seconds") or 0), 3),
                "visual_kind": scene.get("visual_kind"),
                "visual_path": str(scene.get("path")),
                "source_index": scene.get("source_index"),
                "source_asset_id": scene.get("source_asset_id"),
                "source_media_origin": scene.get("source_media_origin"),
                "text": scene.get("text", ""),
            }
            for scene in scene_images
        ]

    def _write_concat_file(self, scene_images: list[dict], concat_path: Path) -> None:
        lines = []
        for scene in scene_images:
            lines.append(f"file '{self._concat_path(scene['path'])}'")
            lines.append(f"duration {float(scene.get('duration_seconds', 3)):.2f}")
        if scene_images:
            lines.append(f"file '{self._concat_path(scene_images[-1]['path'])}'")
        concat_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def _prepare_audio(
        self,
        text: str,
        audio_path: Path,
        voice: str,
        tts_dir: Path | None,
        *,
        script_segments: list[dict] | None = None,
    ) -> tuple[Path, dict, str, str | None, dict | None]:
        if tts_dir:
            qa_path = tts_dir / "voice_qa_report.json"
            metadata_path = tts_dir / "tts_metadata.json"
            source_audio = self._find_tts_audio(tts_dir)
            if qa_path.exists() and metadata_path.exists() and source_audio:
                qa = json.loads(qa_path.read_text(encoding="utf-8"))
                if qa.get("status") == "blocked":
                    raise RuntimeError("Voice QA is blocked; final video cannot be rendered")
                metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
                target_audio = audio_path.with_suffix(source_audio.suffix)
                shutil.copy2(source_audio, target_audio)
                alignment = self._load_json(tts_dir / "speech_alignment.json", None)
                if alignment:
                    (audio_path.parent / "speech_alignment.json").write_text(
                        json.dumps(alignment, ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
                return target_audio, metadata, "generated_tts", qa.get("status"), alignment
        if os.getenv("RENDER_TTS_PROVIDER", "").lower() in {"edge", "edge_tts"}:
            try:
                edge_audio, alignment = self._prepare_edge_tts_audio(script_segments or [{"index": 1, "text": text}], audio_path, voice)
                metadata = self._edge_tts_metadata(text, audio_path, voice, alignment)
                return edge_audio, metadata, "edge_tts", None, alignment
            except Exception as exc:
                if bool(self.template_config.get("require_word_boundaries_for_edge_tts", True)):
                    raise RuntimeError(f"Edge TTS precise alignment failed: {exc}") from exc
        metadata = self.tts_provider.synthesize(text, audio_path, voice=voice)
        if metadata.get("provider") == "local_stub":
            duration_seconds = float(metadata.get("duration_seconds") or 60)
            self._write_audible_preview_wav(audio_path, duration_seconds)
            metadata["model"] = "local_audible_preview_tone"
            metadata["disclosure"] = "AI assisted neutral narrator preview / local audible tone placeholder; human review required."
            metadata["audible_preview"] = True
            (audio_path.parent / "tts_metadata.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
        return audio_path, metadata, "local_stub", None, None

    def _prepare_edge_tts_audio(self, script_segments: list[dict], audio_path: Path, voice: str) -> tuple[Path, dict]:
        import edge_tts

        voice_name = {
            "neutral_zh": "zh-CN-YunxiNeural",
            "neutral_zh_female": "zh-CN-XiaoxiaoNeural",
            "neutral_zh_male": "zh-CN-YunyangNeural",
        }.get(voice, "zh-CN-YunxiNeural")
        tts_rate = str(self.template_config.get("tts_rate") or NEWS_TTS_RATE)
        segments_dir = audio_path.parent / "tts_segments"
        if segments_dir.exists():
            shutil.rmtree(segments_dir)
        segments_dir.mkdir(parents=True, exist_ok=True)
        part_results: list[dict] = []

        async def synthesize() -> None:
            for fallback_index, segment in enumerate(script_segments, start=1):
                index = int(segment.get("index") or fallback_index)
                text = str(segment.get("text") or "").strip()
                if not text:
                    continue
                tts_text = self._tts_pronunciation_text(text)
                mp3_path = segments_dir / f"segment_{index:03d}.mp3"
                boundaries: list[dict] = []
                communicate = edge_tts.Communicate(
                    tts_text,
                    voice_name,
                    rate=tts_rate,
                    boundary="WordBoundary",
                )
                with mp3_path.open("wb") as audio_file:
                    async for chunk in communicate.stream():
                        if chunk["type"] == "audio":
                            audio_file.write(chunk["data"])
                        elif chunk["type"] == "WordBoundary":
                            boundaries.append(
                                {
                                    "text": str(chunk.get("text") or ""),
                                    "start_seconds": round(float(chunk.get("offset") or 0) / 10_000_000, 6),
                                    "end_seconds": round(
                                        (float(chunk.get("offset") or 0) + float(chunk.get("duration") or 0)) / 10_000_000,
                                        6,
                                    ),
                                }
                            )
                if not mp3_path.exists() or mp3_path.stat().st_size == 0:
                    raise RuntimeError(f"Edge TTS returned empty audio for segment {index}")
                if not boundaries:
                    raise RuntimeError(f"Edge TTS returned no word boundaries for segment {index}")
                part_results.append({"index": index, "text": text, "tts_text": tts_text, "path": mp3_path, "boundaries": boundaries})

        asyncio.run(synthesize())
        if not part_results:
            raise RuntimeError("Edge TTS produced no audio segments")
        concat_path = segments_dir / "segments.txt"
        concat_path.write_text(
            "\n".join(f"file '{self._concat_path(part['path'])}'" for part in part_results) + "\n",
            encoding="utf-8",
        )
        command = [
            self._ffmpeg_executable(),
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(concat_path),
            "-ac",
            "1",
            "-ar",
            "44100",
            "-c:a",
            "pcm_s16le",
            str(audio_path),
        ]
        completed = subprocess.run(command, text=True, capture_output=True, timeout=120, check=False)
        if completed.returncode != 0:
            raise RuntimeError(completed.stderr[-1000:])
        cursor = 0.0
        aligned_segments: list[dict] = []
        for part in part_results:
            duration = self._probe_duration(part["path"])
            if duration is None or duration <= 0:
                raise RuntimeError(f"Cannot measure Edge TTS segment {part['index']}")
            start = cursor
            end = start + duration
            aligned_boundaries = [
                {
                    **boundary,
                    "start_seconds": round(start + float(boundary["start_seconds"]), 6),
                    "end_seconds": round(start + float(boundary["end_seconds"]), 6),
                }
                for boundary in part["boundaries"]
            ]
            aligned_segments.append(
                {
                    "index": part["index"],
                    "text": part["text"],
                    "start_seconds": round(start, 6),
                    "end_seconds": round(end, 6),
                    "duration_seconds": round(duration, 6),
                    "boundaries": aligned_boundaries,
                    "audio_path": str(part["path"]),
                }
            )
            cursor = end
        alignment = {
            "mode": "edge_word_boundary_segmented",
            "timing_source": "measured_segment_audio_and_word_boundaries",
            "audio_duration_seconds": round(self._probe_duration(audio_path) or cursor, 6),
            "segment_count": len(aligned_segments),
            "boundary_count": sum(len(segment["boundaries"]) for segment in aligned_segments),
            "segments": aligned_segments,
        }
        (audio_path.parent / "speech_alignment.json").write_text(
            json.dumps(alignment, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return audio_path, alignment

    def _tts_pronunciation_text(self, text: str) -> str:
        return text

    def _edge_tts_metadata(self, text: str, audio_path: Path, voice: str, alignment: dict) -> dict:
        import hashlib
        from datetime import datetime, timezone

        metadata = {
            "provider": "edge_tts",
            "voice": voice,
            "model": "edge_tts_neutral_zh",
            "rate": str(self.template_config.get("tts_rate") or NEWS_TTS_RATE),
            "script_hash": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "voice_policy": "neutral narrator only; identity-targeted voices are not allowed",
            "disclosure": "AI assisted neutral narrator voice; not a public figure; human reviewed before use.",
            "output_path": str(audio_path),
            "external_api_called": True,
            "alignment_mode": alignment.get("mode"),
            "alignment_path": str(audio_path.parent / "speech_alignment.json"),
            "alignment_segment_count": alignment.get("segment_count", 0),
            "alignment_boundary_count": alignment.get("boundary_count", 0),
        }
        (audio_path.parent / "tts_metadata.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
        return metadata

    def _write_audible_preview_wav(self, output_path: Path, duration_seconds: float) -> None:
        sample_rate = 44100
        frame_count = int(max(1.0, duration_seconds) * sample_rate)
        frames = bytearray()
        for frame in range(frame_count):
            tone = 0.18 * math.sin(2 * math.pi * 220 * frame / sample_rate)
            pulse = 0.08 * math.sin(2 * math.pi * 440 * frame / sample_rate)
            sample = int((tone + pulse) * 32767)
            frames.extend(sample.to_bytes(2, "little", signed=True))
        with wave.open(str(output_path), "w") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(sample_rate)
            wav.writeframes(frames)

    def _find_tts_audio(self, tts_dir: Path) -> Path | None:
        for name in ["audio.wav", "audio.mp3"]:
            path = tts_dir / name
            if path.exists() and path.stat().st_size > 0:
                return path
        return None

    def _probe_duration(self, media_path: Path) -> float | None:
        completed = subprocess.run(
            [
                shutil.which("ffprobe") or self._ffmpeg_executable().replace("ffmpeg", "ffprobe"),
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(media_path),
            ],
            text=True,
            capture_output=True,
            timeout=20,
            check=False,
        )
        if completed.returncode != 0:
            return None
        try:
            return float(completed.stdout.strip())
        except ValueError:
            return None

    def _subtitle_audio_sync_report(
        self,
        manifest: dict,
        audio_duration: float,
        tts_metadata: dict,
        speech_alignment: dict | None,
    ) -> dict:
        tolerance = float(self.template_config.get("subtitle_audio_sync_tolerance_seconds", 0.2))
        subtitles = list(manifest.get("subtitle_items") or [])
        segments = list(manifest.get("script_segments") or [])
        subtitle_end = max((float(item.get("end_seconds") or 0) for item in subtitles), default=0.0)
        timeline_end = sum(float(segment.get("duration_seconds") or 0) for segment in segments)
        boundary_count = int((speech_alignment or {}).get("boundary_count") or 0)
        mode = str((speech_alignment or {}).get("mode") or manifest.get("subtitle_timing_mode") or "unknown")
        blockers: list[str] = []
        warnings: list[str] = []
        if not subtitles:
            blockers.append("no_subtitles")
        if abs(timeline_end - audio_duration) > tolerance:
            blockers.append(f"scene_audio_duration_drift:{abs(timeline_end - audio_duration):.3f}s")
        if subtitle_end > audio_duration + tolerance:
            blockers.append(f"subtitle_exceeds_audio:{subtitle_end - audio_duration:.3f}s")
        previous_start = -1.0
        previous_end = -1.0
        for item in subtitles:
            start = float(item.get("start_seconds") or 0)
            end = float(item.get("end_seconds") or 0)
            if start < previous_start or end < previous_end or end <= start:
                blockers.append(f"non_monotonic_subtitle:{item.get('index')}")
                break
            previous_start = start
            previous_end = end
        provider = str(tts_metadata.get("provider") or "")
        precise = mode == "edge_word_boundary_segmented" and boundary_count > 0
        if provider == "edge_tts" and bool(self.template_config.get("require_word_boundaries_for_edge_tts", True)) and not precise:
            blockers.append("edge_tts_missing_word_boundaries")
        if not precise:
            warnings.append("preview timing uses measured audio duration but has no word-level speech boundaries")
        status = "blocked" if blockers else "passed" if precise else "preview_only"
        return {
            "status": status,
            "timing_mode": mode,
            "timing_source": (speech_alignment or {}).get("timing_source") or "measured_audio_duration_weighted_by_script",
            "frame_timing_mode": "cfr_30_before_subtitles",
            "precise_word_alignment": precise,
            "audio_duration_seconds": round(float(audio_duration), 3),
            "scene_timeline_duration_seconds": round(timeline_end, 3),
            "subtitle_end_seconds": round(subtitle_end, 3),
            "scene_audio_drift_seconds": round(abs(timeline_end - audio_duration), 3),
            "subtitle_audio_tail_gap_seconds": round(max(0.0, audio_duration - subtitle_end), 3),
            "segment_count": len(segments),
            "aligned_segment_count": int((speech_alignment or {}).get("segment_count") or 0),
            "boundary_count": boundary_count,
            "subtitle_count": len(subtitles),
            "tolerance_seconds": tolerance,
            "blocking_errors": blockers,
            "warnings": warnings,
        }

    def _write_subtitle_audio_sync_report(self, output_dir: Path, report: dict) -> Path:
        path = output_dir / "subtitle_audio_sync_report.json"
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    def _verify_burned_subtitles(self, video_path: Path, manifest: dict, output_dir: Path) -> dict:
        subtitles = list(manifest.get("subtitle_items") or [])
        scenes = list(manifest.get("scene_timeline") or [])
        if not subtitles or not scenes or not video_path.exists():
            return {"status": "blocked", "samples": [], "blocking_errors": ["missing_video_subtitles_or_scenes"]}
        sample_positions = self._burned_subtitle_sample_positions(subtitles)
        qa_dir = output_dir / "subtitle_burn_qa"
        qa_dir.mkdir(parents=True, exist_ok=True)
        samples = []
        for sample_number, subtitle_position in enumerate(sample_positions, start=1):
            subtitle = subtitles[subtitle_position]
            timestamp = (float(subtitle["start_seconds"]) + float(subtitle["end_seconds"])) / 2
            scene = next(
                (
                    item
                    for item in scenes
                    if float(item.get("start_seconds") or 0) <= timestamp < float(item.get("end_seconds") or 0)
                ),
                scenes[-1],
            )
            source_path = Path(str(scene.get("visual_path") or ""))
            frame_path = qa_dir / f"sample_{sample_number:02d}.png"
            command = [
                self._ffmpeg_executable(),
                "-y",
                "-ss",
                f"{timestamp:.3f}",
                "-i",
                str(video_path),
                "-frames:v",
                "1",
                "-update",
                "1",
                str(frame_path),
            ]
            completed = subprocess.run(command, text=True, capture_output=True, timeout=30, check=False)
            changed_ratio = 0.0
            if completed.returncode == 0 and frame_path.exists() and source_path.exists():
                with Image.open(source_path) as source_image, Image.open(frame_path) as frame_image:
                    source_rgb = source_image.convert("RGB").resize(frame_image.size, Image.Resampling.LANCZOS)
                    frame_rgb = frame_image.convert("RGB")
                    crop_top = int(frame_rgb.height * 0.4)
                    difference = ImageChops.difference(source_rgb, frame_rgb).crop((0, crop_top, frame_rgb.width, frame_rgb.height)).convert("L")
                    histogram = difference.histogram()
                    changed_pixels = sum(histogram[41:])
                    changed_ratio = changed_pixels / max(1, difference.width * difference.height)
            detection_threshold = 0.003
            passed = changed_ratio >= detection_threshold
            samples.append(
                {
                    "subtitle_index": subtitle.get("index"),
                    "timestamp_seconds": round(timestamp, 3),
                    "scene_index": scene.get("segment_index"),
                    "frame_path": str(frame_path),
                    "changed_pixel_ratio": round(changed_ratio, 6),
                    "detection_threshold": detection_threshold,
                    "passed": passed,
                }
            )
        blocking_errors = [] if all(item["passed"] for item in samples) else ["subtitle_overlay_not_detected_in_sampled_frames"]
        return {"status": "passed" if not blocking_errors else "blocked", "samples": samples, "blocking_errors": blocking_errors}

    def _burned_subtitle_sample_positions(self, subtitles: list[dict]) -> list[int]:
        """Sample visible narration captions, not a tiny one-word closing tail."""
        if not subtitles:
            return []
        eligible = [
            index
            for index, subtitle in enumerate(subtitles)
            if len(re.sub(r"\s+", "", str(subtitle.get("text") or ""))) >= 8
            and float(subtitle.get("end_seconds") or 0) - float(subtitle.get("start_seconds") or 0) >= 1.2
        ]
        if len(eligible) < 3:
            return sorted({0, len(subtitles) // 2, len(subtitles) - 1})

        def nearest(target: int) -> int:
            return min(eligible, key=lambda position: abs(position - target))

        return sorted({nearest(0), nearest(len(subtitles) // 2), nearest(len(subtitles) - 1)})

    def _report(
        self,
        status: str,
        manifest: dict,
        output_dir: Path,
        video_path: Path,
        audio_path: Path,
        tts_metadata: dict,
        tts_source: str,
        voice_qa_status: str | None,
        subtitles_burned: bool,
        subtitle_filter: str | None,
        sync_report: dict,
        error_message: str | None,
    ) -> dict:
        files = {
            "final_video": str(video_path),
            "narration": str(output_dir / "narration.txt"),
            "narration_segments": str(output_dir / "narration_segments.json"),
            "scene_timeline": str(output_dir / "scene_timeline.json"),
            "audio": str(audio_path),
            "subtitles_srt": str(output_dir / "subtitles.srt"),
            "speech_alignment": str(output_dir / "speech_alignment.json"),
            "subtitle_audio_sync_report": str(output_dir / "subtitle_audio_sync_report.json"),
            "tts_metadata": str(output_dir / "tts_metadata.json"),
            "render_report": str(output_dir / "render_report.json"),
            "readme": str(output_dir / "README_FINAL_VIDEO.md"),
        }
        report = {
            "status": status,
            "brief_id": manifest["brief_id"],
            "duration_seconds": sync_report.get("final_video_duration_seconds") or manifest.get("duration_target_seconds", 60),
            "audio_duration_seconds": manifest.get("audio_duration_seconds"),
            "aspect_ratio": "16:9",
            "resolution": f"{WIDTH}x{HEIGHT}",
            "files": files,
            "video_size_bytes": video_path.stat().st_size if video_path.exists() else 0,
            "tts_provider": tts_metadata["provider"],
            "tts_source": tts_source,
            "voice_qa_status": voice_qa_status,
            "voice": tts_metadata["voice"],
            "voice_policy": tts_metadata["voice_policy"],
            "subtitles_burned": subtitles_burned and status == "rendered",
            "subtitles_burned_in": subtitles_burned and status == "rendered",
            "subtitle_filter": subtitle_filter,
            "mp4_rendered": status == "rendered",
            "automatic_publishing": False,
            "visual_sync_mode": "segment_locked_to_narration",
            "video_frame_timing_mode": "cfr_30_before_subtitles",
            "subtitle_timing_mode": manifest.get("subtitle_timing_mode"),
            "subtitle_audio_sync_status": sync_report.get("status"),
            "subtitle_audio_sync": sync_report,
            "scene_count": len(manifest.get("scene_timeline") or []),
            "unique_visual_count": len({scene.get("visual_path") for scene in (manifest.get("scene_timeline") or []) if scene.get("visual_path")}),
            "visual_kinds": [scene.get("visual_kind") for scene in (manifest.get("scene_timeline") or [])],
            "story_visual_coverage": self._story_visual_coverage(manifest.get("scene_timeline") or []),
            "source_media_gate": self._source_media_gate(manifest),
            "error_message": error_message,
        }
        (output_dir / "render_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        return report

    def _story_visual_coverage(self, scene_timeline: list[dict]) -> dict[str, dict]:
        coverage: dict[str, dict] = {}
        for scene in scene_timeline:
            source_index = scene.get("source_index")
            if source_index is None:
                continue
            source_id = f"S{int(source_index) + 1}"
            visual_kind = str(scene.get("visual_kind") or "")
            item = coverage.setdefault(
                source_id,
                {
                    "visual_kinds": [],
                    "has_media_or_asset": False,
                    "real_source_media_count": 0,
                    "unique_source_assets": [],
                },
            )
            item["visual_kinds"].append(visual_kind)
            if visual_kind.startswith("asset:") or visual_kind.startswith("source_media:"):
                item["has_media_or_asset"] = True
            asset_id = scene.get("source_asset_id")
            if visual_kind.startswith("source_media:") and asset_id and asset_id not in item["unique_source_assets"]:
                item["unique_source_assets"].append(asset_id)
                item["real_source_media_count"] += 1
        return coverage

    def _source_media_gate(self, manifest: dict) -> dict:
        minimum = int(self.template_config.get("source_media_minimum", 3))
        maximum = int(self.template_config.get("source_media_maximum", 4))
        sources = []
        blocking_errors = []
        for index, source in enumerate(manifest.get("source_contexts") or [], start=1):
            url = str(source.get("url") or "")
            if "truthsocial.com/" not in url:
                continue
            assets = [
                asset
                for asset in (source.get("media_assets") or [])[:maximum]
                if asset.get("origin") == "truth_social_original" and Path(str(asset.get("local_path") or "")).exists()
            ]
            source_id = str(source.get("source_id") or f"S{index}")
            passed = minimum <= len(assets) <= maximum
            sources.append({"source_id": source_id, "source_url": url, "asset_count": len(assets), "passed": passed})
            if not passed:
                blocking_errors.append(f"{source_id}:requires_{minimum}_to_{maximum}_truth_social_original_assets:found_{len(assets)}")
        return {
            "status": "passed" if not blocking_errors else "blocked",
            "minimum_assets_per_source": minimum,
            "maximum_assets_per_source": maximum,
            "sources": sources,
            "blocking_errors": blocking_errors,
        }

    def _build_scene_images(self, manifest: dict, render_package_dir: Path, output_dir: Path) -> list[dict]:
        script_segments = manifest.get("script_segments", [])
        sources = manifest.get("source_contexts") or self._load_json(render_package_dir / "sources.json", [])
        scenes = []
        cursor = 0.0
        media_usage: dict[int, int] = {}
        for index, segment in enumerate(script_segments, start=1):
            source_index = segment.get("source_index")
            if "source_index" not in segment:
                source_index = index - 2
            source = sources[source_index] if isinstance(source_index, int) and 0 <= source_index < len(sources) else None
            use_source_media = source is not None and self._should_use_daily_source_visual(segment, source)
            generated_visual_path = self._generated_visual_for_segment(segment, index)
            media_asset = None
            if use_source_media:
                asset_offset = media_usage.get(int(source_index), 0)
                media_asset = self._media_asset_for_source(source, asset_offset)
                if media_asset:
                    media_usage[int(source_index)] = asset_offset + 1
            media_path = Path(media_asset["local_path"]) if media_asset else None
            scene_path = output_dir / f"scene_{index:02d}.png"
            source_label = self._source_label(source)
            visual_kind = "template_card"
            if segment.get("kind") == "show_close":
                self._ending_compliance_card(scene_path, sources)
                visual_kind = "ending_compliance_card"
            elif media_path:
                self._scene_from_media(media_path, scene_path, segment.get("text", ""), source_label, frame_offset=index)
                visual_kind = f"source_media:{media_path.name}"
            elif generated_visual_path:
                self._compose_news_scene(generated_visual_path, scene_path, segment.get("text", ""), self._generated_source_label(segment))
                visual_kind = f"asset:{generated_visual_path.name}"
            elif self._should_use_daily_source_visual(segment, source):
                self._daily_source_visual(scene_path, segment, source, index)
                visual_kind = "daily_source_visual"
            else:
                self._scene_card(scene_path, segment.get("text", ""), index, source_label, segment.get("kind", "narration"))
            duration = float(segment.get("duration_seconds") or 3)
            scenes.append(
                {
                    "path": scene_path,
                    "segment_index": segment.get("index", index),
                    "start_seconds": round(cursor, 3),
                    "end_seconds": round(cursor + duration, 3),
                    "duration_seconds": duration,
                    "text": segment.get("text", ""),
                    "visual_kind": visual_kind,
                    "source_index": source_index if source is not None else None,
                    "source_asset_id": media_asset.get("asset_id") if media_asset else None,
                    "source_media_origin": media_asset.get("origin") if media_asset else None,
                }
            )
            cursor += duration
        return scenes

    def _should_use_daily_source_visual(self, segment: dict, source: dict | None) -> bool:
        return source is not None and str(segment.get("kind") or "") in {"signal", "signal_judgment", "china_view", "context"}

    def _media_for_source(self, source: dict, offset: int = 0) -> Path | None:
        asset = self._media_asset_for_source(source, offset)
        if asset:
            return Path(asset["local_path"])
        status_id = self._status_id(source.get("url", ""))
        if not status_id:
            return None
        media_root = Path("data/media")
        candidates = []
        for suffix in ["*.jpg", "*.jpeg", "*.png", "*.webp", "*.mp4"]:
            candidates.extend(media_root.glob(f"**/{status_id}/{suffix}"))
        candidates = sorted(candidates)
        return candidates[offset % len(candidates)] if candidates else None

    def _media_asset_for_source(self, source: dict | None, offset: int = 0) -> dict | None:
        if not source:
            return None
        assets = [
            asset
            for asset in (source.get("media_assets") or [])
            if asset.get("origin") == "truth_social_original" and Path(str(asset.get("local_path") or "")).exists()
        ]
        if assets:
            return assets[offset % len(assets)]
        return None

    def _generated_visual_for_segment(self, segment: dict, index: int = 0) -> Path | None:
        candidates = self._generated_visual_candidates_for_segment(segment)
        if not candidates:
            return None
        priority = self._priority_generated_visual_for_segment(segment)
        if priority:
            return priority
        source_index = int(segment.get("source_index") or 0)
        kind_offset = {
            "signal": 0,
            "signal_judgment": 1,
            "china_view": 2,
            "context": 2,
            "hook": 1,
            "bridge": 2,
            "safety": 1,
            "watch_next": 2,
        }.get(str(segment.get("kind") or ""), 0)
        offset = source_index * 2 + kind_offset + index
        return candidates[offset % len(candidates)]

    def _priority_generated_visual_for_segment(self, segment: dict) -> Path | None:
        text = str(segment.get("text") or "")
        lowered = text.lower()
        priority_names: list[str] = []
        if self._is_golf_light_visual_text(text):
            priority_names.extend(["sports_white_house.png", "newsroom_digest.png"])
        elif any(term in text for term in ["圣墓教堂", "东正教", "耶路撒冷", "宗教社群", "圣地访问"]) or any(
            term in lowered for term in ["holy sepulchre", "orthodox patriarch", "jerusalem"]
        ):
            priority_names.extend(["jerusalem_holy_sepulchre.png", "diplomatic_press_conference.png", "newsroom_digest.png"])
        elif any(term in text for term in ["世贸中心", "九一一", "下曼哈顿", "建筑工人"]) or any(
            term in lowered for term in ["world trade center", "september 11th", "lower manhattan"]
        ):
            priority_names.extend(["wtc_911_media_dispute.png", "newsroom_digest.png", "agenda_control_wall.png"])
        elif any(term in text for term in ["CNN", "Kaitlan Collins", "媒体问题", "解释权"]) or any(
            term in lowered for term in ["kaitlan collins", "fake news cnn"]
        ):
            priority_names.extend(["cnn_media_panel.png", "newsroom_digest.png", "agenda_control_wall.png"])
        elif any(term in text for term in ["德国民粹", "德国政治", "欧洲选举", "移民议题"]) or "populist party in germany" in lowered:
            priority_names.extend(["germany_populist_immigration.png", "white_house_security.png", "newsroom_digest.png"])
        elif any(term in text for term in ["共和党大会", "达拉斯", "American Airlines Center", "党内舞台"]) or (
            "republican national convention" in lowered and "dallas" in lowered
        ):
            priority_names.extend(["rnc_dallas_convention.png", "state_endorsement_operations.png", "newsroom_digest.png"])
        elif any(term in text for term in ["加拿大政府采购", "采购清单", "GSA", "USTR", "互惠压力"]) or (
            "gsa" in lowered and "multiple award schedules" in lowered
        ):
            priority_names.extend(["canada_procurement_trade.png", "canada_bombardier_trade.png", "manufacturing_trade_factory.png"])
        elif any(term in text for term in ["菲尔·弗林", "能源分析师", "汽油价格", "家庭账单", "油气"]) or any(
            term in lowered for term in ["phil flynn", "oil and energy analyst", "words of wisdom"]
        ):
            priority_names.extend(["ppi_inflation_data.png", "manufacturing_trade_factory.png", "newsroom_digest.png"])
        elif any(term in text for term in ["迈克尔·弗林", "FBI", "通俄调查", "执法边界", "制度信任"]) or any(
            term in lowered for term in ["declassified fbi notes", "flynn interview", "official fbi records"]
        ):
            priority_names.extend(["courthouse_documents.png", "prosecutor_appointment.png", "newsroom_digest.png"])
        elif any(term in text for term in ["PPI", "生产者价格", "生产端价格", "通胀风险", "CPI"]) or any(
            term in lowered for term in ["producer prices", "inflation risks"]
        ):
            priority_names.extend(["ppi_inflation_data.png", "newsroom_digest.png", "manufacturing_trade_factory.png"])
        elif any(term in text for term in ["庞巴迪", "加拿大企业", "银行准入", "美国买家"]) or "bombardier" in lowered:
            priority_names.extend(["canada_bombardier_trade.png", "manufacturing_trade_factory.png", "newsroom_digest.png"])
        elif any(term in text for term in ["油价", "霍尔木兹", "波斯湾", "原油运输"]) or any(
            term in lowered for term in ["oil prices will drop", "three dollars a gallon", "strait of hormuz"]
        ):
            priority_names.extend(["iran_oil_hormuz.png", "iran_security_briefing.png", "newsroom_digest.png"])
        elif any(term in text for term in ["委内瑞拉", "石油协议", "拉美资源", "协议规模", "储量控制", "价格影响", "事实背书", "能源大说法"]) or any(
            term in lowered for term in ["venezuela", "oil deal", "oil reserves", "barrels"]
        ):
            priority_names.extend(["venezuela_oil_agreement.png", "venezuela_oil_tanker.png", "newsroom_digest.png"])
        elif any(term in text for term in ["挪威", "哈拉尔", "哀悼", "王室", "外交礼节"]) or any(
            term in lowered for term in ["king harald", "norway", "royal family", "condolence"]
        ):
            priority_names.extend(["norway_royal_condolence.png", "diplomatic_press_conference.png", "newsroom_digest.png"])
        elif any(term in text for term in ["加拿大", "安大略湖", "Lake America", "Lake Ontario"]) or any(
            term in lowered for term in ["canada", "lake ontario", "lake america"]
        ):
            priority_names.extend(["canada_lake_ontario_news.png", "agenda_control_wall.png", "newsroom_digest.png"])
        elif any(term in text for term in ["陆军", "代理部长", "军方管理", "工程系统"]) or any(
            term in lowered for term in ["adam telle", "secretary of the army", "civil works"]
        ):
            priority_names.extend(["white_house_security.png", "air_force_base_aircraft.png", "newsroom_digest.png"])
        elif any(term in text for term in ["弹药", "伊朗军事行动", "战争", "媒体攻防"]) or any(
            term in lowered for term in ["ammunition", "military operation in iran"]
        ):
            priority_names.extend(["iran_security_briefing.png", "white_house_security.png", "newsroom_digest.png"])
        paths = [GENERATED_VISUAL_ROOT / asset_name for asset_name in priority_names if (GENERATED_VISUAL_ROOT / asset_name).exists()]
        if paths:
            kind_offset = {
                "signal": 0,
                "signal_judgment": 1,
                "china_view": 2,
                "context": 2,
                "hook": 0,
                "bridge": 1,
                "safety": 1,
                "watch_next": 2,
            }.get(str(segment.get("kind") or ""), 0)
            return paths[kind_offset % len(paths)]
        return None

    def _generated_visual_candidates_for_segment(self, segment: dict) -> list[Path]:
        text = segment.get("text", "")
        kind = segment.get("kind", "")
        lowered = text.lower()
        asset_names: list[str] = []
        financial_interview = any(
            term in lowered
            for term in ["贝森特", "乔·克南", "scott bessent", "joe kernen", "财经专访", "财政部长"]
        )
        if self._is_golf_light_visual_text(text):
            asset_names.extend(["sports_white_house.png", "newsroom_digest.png"])
        elif financial_interview and kind not in {"signal", "signal_judgment", "china_view"}:
            asset_names.extend(["financial_interview_studio.png", "newsroom_digest.png"])
        elif kind in {"show_open", "hook", "context", "background", "source_boundary", "bridge", "safety", "watch_next", "show_close"}:
            asset_names.extend(["newsroom_digest.png", "agenda_control_wall.png", "courthouse_documents.png"])
        if any(term in text for term in ["圣墓教堂", "东正教", "耶路撒冷", "宗教社群", "圣地访问"]) or any(term in lowered for term in ["holy sepulchre", "orthodox patriarch", "jerusalem"]):
            asset_names.extend(["jerusalem_holy_sepulchre.png", "diplomatic_press_conference.png", "newsroom_digest.png"])
        if any(term in text for term in ["世贸中心", "九一一", "下曼哈顿", "建筑工人"]) or any(term in lowered for term in ["world trade center", "september 11th", "lower manhattan"]):
            asset_names.extend(["wtc_911_media_dispute.png", "newsroom_digest.png", "agenda_control_wall.png"])
        if any(term in text for term in ["CNN", "Kaitlan Collins", "媒体问题", "解释权"]) or any(term in lowered for term in ["kaitlan collins", "fake news cnn"]):
            asset_names.extend(["cnn_media_panel.png", "newsroom_digest.png", "agenda_control_wall.png"])
        if any(term in text for term in ["德国民粹", "德国政治", "欧洲选举", "移民议题"]) or "populist party in germany" in lowered:
            asset_names.extend(["germany_populist_immigration.png", "white_house_security.png", "newsroom_digest.png"])
        if any(term in text for term in ["共和党大会", "达拉斯", "American Airlines Center", "党内舞台"]) or ("republican national convention" in lowered and "dallas" in lowered):
            asset_names.extend(["rnc_dallas_convention.png", "state_endorsement_operations.png", "newsroom_digest.png"])
        if any(term in text for term in ["加拿大政府采购", "采购清单", "GSA", "USTR", "互惠压力"]) or ("gsa" in lowered and "multiple award schedules" in lowered):
            asset_names.extend(["canada_procurement_trade.png", "canada_bombardier_trade.png", "manufacturing_trade_factory.png"])
        if any(term in text for term in ["菲尔·弗林", "能源分析师", "汽油价格", "家庭账单", "油气"]) or any(term in lowered for term in ["phil flynn", "oil and energy analyst", "words of wisdom"]):
            asset_names.extend(["ppi_inflation_data.png", "manufacturing_trade_factory.png", "newsroom_digest.png"])
        if any(term in text for term in ["迈克尔·弗林", "FBI", "通俄调查", "执法边界", "制度信任"]) or any(term in lowered for term in ["declassified fbi notes", "flynn interview", "official fbi records"]):
            asset_names.extend(["courthouse_documents.png", "prosecutor_appointment.png", "newsroom_digest.png"])
        if any(term in text for term in ["PPI", "生产者价格", "生产端价格", "通胀风险", "CPI"]) or any(term in lowered for term in ["producer prices", "inflation risks"]):
            asset_names.extend(["ppi_inflation_data.png", "newsroom_digest.png", "manufacturing_trade_factory.png"])
        if any(term in text for term in ["庞巴迪", "加拿大企业", "银行准入", "美国买家"]) or "bombardier" in lowered:
            asset_names.extend(["canada_bombardier_trade.png", "manufacturing_trade_factory.png", "newsroom_digest.png"])
        if any(term in text for term in ["油价", "霍尔木兹", "波斯湾", "原油运输"]) or any(term in lowered for term in ["oil prices will drop", "three dollars a gallon", "strait of hormuz"]):
            asset_names.extend(["iran_oil_hormuz.png", "iran_security_briefing.png", "newsroom_digest.png"])
        if any(term in text for term in ["加拿大", "安大略湖", "法语争议"]) or any(term in lowered for term in ["canada", "canadians", "lake ontario", "lake america", "french canadians"]):
            asset_names.extend(["canada_lake_ontario_news.png", "newsroom_digest.png", "agenda_control_wall.png"])
        if any(term in text for term in ["委内瑞拉", "石油协议", "拉美资源", "协议规模", "储量控制", "价格影响", "事实背书", "能源大说法"]) or any(term in lowered for term in ["venezuela", "oil deal", "oil reserves", "barrels"]):
            asset_names.extend(["venezuela_oil_agreement.png", "venezuela_oil_tanker.png", "newsroom_digest.png"])
        if any(term in text for term in ["挪威", "哈拉尔", "哀悼", "王室", "外交礼节"]) or any(term in lowered for term in ["king harald", "norway", "royal family", "condolence"]):
            asset_names.extend(["norway_royal_condolence.png", "diplomatic_press_conference.png", "newsroom_digest.png"])
        if any(term in text for term in ["伊朗", "安全表态", "国际安全", "霍尔木兹", "航道", "水雷"]) or any(term in lowered for term in ["islamic republic of iran", "strait of hormuz", "mines"]):
            asset_names.extend(["iran_security_briefing.png", "diplomatic_press_conference.png", "white_house_security.png"])
        if any(term in text for term in ["陆军", "代理部长", "军方管理", "工程系统"]) or any(term in lowered for term in ["adam telle", "secretary of the army", "civil works"]):
            asset_names.extend(["white_house_security.png", "air_force_base_aircraft.png", "newsroom_digest.png"])
        if any(term in text for term in ["弹药", "伊朗军事行动", "战争", "媒体攻防"]) or any(term in lowered for term in ["ammunition", "military operation in iran"]):
            asset_names.extend(["iran_security_briefing.png", "white_house_security.png", "newsroom_digest.png"])
        if any(term in text for term in ["南卡", "俄克拉荷马", "州长背书", "参议院背书", "地方选举", "背书动作"]) or any(term in lowered for term in ["south carolina", "oklahoma", "darline graham", "mike mazzei", "governor", "senate"]):
            asset_names.extend(["state_endorsement_operations.png", "agenda_control_wall.png", "newsroom_digest.png"])
        if any(term in lowered for term in ["justin gaethje", "ufc", "体育", "冠军"]):
            asset_names.extend(["sports_white_house.png", "white_house_security.png", "newsroom_digest.png"])
        if any(term in text for term in ["家族", "父亲", "旧照", "私人记忆", "日常回忆"]) or any(term in lowered for term in ["fred c. trump", "father, grandparents"]):
            asset_names.extend(["family_archive_desk.png", "mit_research_archive.png", "newsroom_digest.png"])
        if any(term in lowered for term in ["mit", "john g. trump", "research"]) or "科研" in text:
            asset_names.extend(["mit_research_archive.png", "family_archive_desk.png", "newsroom_digest.png"])
        if "检察官" in text or "司法" in text or any(term in lowered for term in ["court", "attorney", "law", "sentencing"]):
            asset_names.extend(["courthouse_documents.png", "prosecutor_appointment.png", "newsroom_digest.png"])
        if any(term in text for term in ["仿制药", "药品生产", "药价", "供应链"]) or any(term in lowered for term in ["generic drug", "pharmaceutical", "prescription drug", "drug costs"]):
            asset_names.extend(["manufacturing_trade_factory.png", "courthouse_documents.png", "newsroom_digest.png"])
        if any(term in text for term in ["预算法案", "预算博弈", "国会流程", "债务上限"]) or any(term in lowered for term in ["save america act", "budget bill", "mike johnson", "debt ceiling", "filibuster"]):
            asset_names.extend(["agenda_control_wall.png", "courthouse_documents.png", "newsroom_digest.png"])
        if any(term in text for term in ["亚利桑那", "州务卿", "州级选举", "基本盘动员", "竞选背书"]) or any(term in lowered for term in ["alexander kolodin", "secretary of state", "arizona"]):
            asset_names.extend(["agenda_control_wall.png", "courthouse_documents.png", "newsroom_digest.png"])
        if any(term in text for term in ["战争成本", "军事行动", "安全叙事", "国防投资"]) or any(term in lowered for term in ["afghanistan war", "iran military conflict", "defense industrial"]):
            asset_names.extend(["white_house_security.png", "air_force_base_aircraft.png", "agenda_control_wall.png"])
        if any(term in text for term in ["黎巴嫩", "航线", "外交会面", "航空公司"]):
            asset_names.extend(["diplomatic_press_conference.png", "air_force_base_aircraft.png", "newsroom_digest.png"])
        if any(term in text for term in ["移民", "边境", "责任归因", "拜登", "哈里斯"]) or any(term in lowered for term in ["immigration", "border", "biden", "harris"]):
            asset_names.extend(["white_house_security.png", "courthouse_documents.png", "agenda_control_wall.png"])
        if any(term in text for term in ["白宫", "征兵广告", "安全与实力", "国家机器", "活动"]) or any(term in lowered for term in ["white house", "freedom 250", "fireworks"]):
            asset_names.extend(["white_house_security.png", "sports_white_house.png", "agenda_control_wall.png"])
        if any(term in text for term in ["美国250周年", "国庆", "庆典", "美国例外论", "国家身份叙事"]):
            asset_names.extend(["america_250_celebration.png", "white_house_security.png", "newsroom_digest.png"])
        if any(term in text for term in ["北约", "安全联盟", "共同承担", "盟友回应", "同盟压力"]):
            asset_names.extend(["white_house_security.png", "agenda_control_wall.png", "newsroom_digest.png"])
        if any(term in text for term in ["关税", "制造业", "丰田", "得州", "企业公告"]):
            asset_names.extend(["manufacturing_trade_factory.png", "agenda_control_wall.png", "newsroom_digest.png"])
        if any(term in text for term in ["泽连斯基", "记者会", "外交", "沟通氛围"]):
            asset_names.extend(["diplomatic_press_conference.png", "newsroom_digest.png", "agenda_control_wall.png"])
        if any(term in text for term in ["空军一号", "Mildenhall", "空军基地", "总统专机", "军人优先参观"]):
            asset_names.extend(["air_force_base_aircraft.png", "white_house_security.png", "agenda_control_wall.png"])
        if any(term in text for term in ["佛州法官", "法官裁定", "司法进展", "法律后果"]):
            asset_names.extend(["courthouse_documents.png", "prosecutor_appointment.png", "newsroom_digest.png"])
        if "议题控制权" in text or "两个信号" in text or "叙事入口" in text:
            asset_names.extend(["agenda_control_wall.png", "newsroom_digest.png", "courthouse_documents.png"])
        paths: list[Path] = []
        seen: set[str] = set()
        for asset_name in asset_names:
            if asset_name in seen:
                continue
            seen.add(asset_name)
            path = GENERATED_VISUAL_ROOT / asset_name
            if path.exists():
                paths.append(path)
        return paths

    def _is_golf_light_visual_text(self, text: str) -> bool:
        lowered = text.lower()
        return any(term in text for term in ["高尔夫", "体育场景", "个人兴趣", "轻内容"]) or any(
            term in lowered for term in ["golfer", "golf", "time to play"]
        )

    def _generated_source_label(self, segment: dict) -> str:
        if segment.get("kind") == "safety":
            return "AI生成新闻示意图 / 事实边界提示 / 人工审核"
        return "AI生成新闻示意图 / 非真实新闻截图 / 人工审核"

    def _scene_from_media(
        self,
        media_path: Path,
        scene_path: Path,
        caption_text: str,
        source_label: str,
        *,
        frame_offset: int = 0,
    ) -> None:
        if media_path.suffix.lower() == ".mp4":
            frame_path = scene_path.with_name(f"{scene_path.stem}_source_frame.png")
            command = [
                self._ffmpeg_executable(),
                "-y",
                "-ss",
                f"{max(0.5, float(frame_offset % 5) + 0.5):.1f}",
                "-i",
                str(media_path),
                "-frames:v",
                "1",
                str(frame_path),
            ]
            completed = subprocess.run(command, text=True, capture_output=True, timeout=30, check=False)
            if completed.returncode == 0 and frame_path.exists():
                self._compose_news_scene(frame_path, scene_path, caption_text, source_label)
                return
            self._scene_card(scene_path, caption_text or "公开视频素材", 0, source_label, "signal")
            return
        self._compose_news_scene(media_path, scene_path, caption_text, source_label)

    def _compose_news_scene(self, source_path: Path, scene_path: Path, caption_text: str, source_label: str) -> None:
        with Image.open(source_path) as image:
            self._compose_news_scene_from_image(image.convert("RGB"), scene_path, caption_text, source_label)

    def _compose_news_scene_from_image(self, image: Image.Image, scene_path: Path, caption_text: str, source_label: str) -> None:
        canvas = Image.new("RGB", (WIDTH, HEIGHT), (0, 0, 0))
        self._paste_full_bleed(canvas, image, (0, 0, WIDTH, self._visual_area_height()))
        self._draw_caption_panel(canvas, caption_text, source_label)
        self._draw_corner_brand_logo(canvas)
        canvas.save(scene_path)

    def _scene_card(self, scene_path: Path, text: str, index: int, source_label: str, kind: str) -> None:
        card = self._information_card(text, index, kind)
        self._compose_news_scene_from_image(card, scene_path, text, source_label)

    def _daily_source_visual(self, scene_path: Path, segment: dict, source: dict, index: int) -> None:
        canvas = self._gradient_canvas(WIDTH, HEIGHT, str(segment.get("kind") or "signal"))
        draw = ImageDraw.Draw(canvas)
        accent_palette = [(218, 178, 80), (99, 179, 237), (120, 200, 160)]
        accent = accent_palette[index % len(accent_palette)]
        source_id = str(source.get("source_id") or f"S{int(segment.get('source_index') or 0) + 1}")
        topic = self._source_topic(source, segment)
        segment_text = self._clean_visual_text(str(segment.get("text") or ""))

        draw.rectangle((0, 0, WIDTH, HEIGHT), fill=(16, 20, 32))
        draw.rectangle((0, 0, 18, HEIGHT), fill=accent)
        draw.rectangle((0, IMAGE_HEIGHT, WIDTH, HEIGHT), fill=(18, 18, 30))

        small_font = self._font(30)
        label_font = self._font(38)
        title_font = self._font(82)

        draw.text((96, 72), "特朗普日更", fill=(235, 240, 248), font=label_font)
        draw.rounded_rectangle((WIDTH - 248, 64, WIDTH - 96, 126), radius=10, fill=accent)
        draw.text((WIDTH - 214, 76), source_id, fill=(10, 14, 24), font=label_font)

        signal_label = "事实信号" if str(segment.get("kind") or "") == "signal" else "快判断"
        draw.text((96, 154), signal_label, fill=accent, font=small_font)

        y = 250
        for line in self._wrap_text(topic, title_font, 1380, max_lines=2):
            draw.text((96, y), line, fill=(255, 255, 255), font=title_font)
            y += 100

        rule_y = min(y + 36, 520)
        draw.line((96, rule_y, 610, rule_y), fill=accent, width=8)

        self._draw_corner_brand_logo(canvas)
        canvas.save(scene_path)

    def _visual_summary_line(self, text: str, topic: str) -> str:
        cleaned = text.strip()
        sentences = [part.strip() for part in re.split(r"[。！？!?]", cleaned) if part.strip()]
        if len(sentences) > 1 and topic in sentences[0]:
            cleaned = "。".join(sentences[1:])
        else:
            cleaned = cleaned.replace(topic, "").strip(" ：:。")
        pieces = [part.strip() for part in re.split(r"[。！？!?]", cleaned) if part.strip()]
        if not pieces:
            pieces = [part.strip() for part in re.split(r"[，,；;]", cleaned) if part.strip()]
        return pieces[0] if pieces else cleaned or topic

    def _source_topic(self, source: dict, segment: dict) -> str:
        topic = str(source.get("topic") or source.get("label") or "").strip()
        if topic and topic.lower() not in {"source-reviewed public item", "real truth social low risk updates"}:
            return self._trim_display(topic, 28)
        segment_text = self._clean_visual_text(str(segment.get("text") or ""))
        parsed = self._visual_topic_from_segment(segment_text)
        if parsed:
            return parsed
        text = self._clean_visual_text(str(source.get("summary") or source.get("short_excerpt") or segment_text or "今日公开来源"))
        inferred = self._visual_topic_from_source_text(text)
        if inferred:
            return inferred
        keyword = self._keyword_caption(text)
        if keyword:
            return keyword.splitlines()[0]
        return self._trim_display(text, 28) or "今日公开来源"

    def _visual_topic_from_segment(self, text: str) -> str | None:
        for pattern in [
            r"先落在([^。！？!?]+)",
            r"画面换到([^。！？!?]+)",
            r"传播素材[:：]([^。！？!?]+)",
            r"先看这条[，,]([^。！？!?]+)",
        ]:
            match = re.search(pattern, text)
            if match:
                topic = match.group(1).strip(" ：:，,")
                return self._trim_display(topic, 18) if topic else None
        return None

    def _visual_topic_from_source_text(self, text: str) -> str | None:
        lowered = text.lower()
        if "scott bessent" in lowered or "joe kernen" in lowered:
            return "贝森特接受财经专访"
        if "generic drug" in lowered or "generic pharmaceutical" in lowered or "pharmaceutical production" in lowered:
            return "仿制药关税加码"
        if "save america act" in lowered or "budget bill" in lowered or "mike johnson" in lowered:
            return "预算法案继续施压"
        if "afghanistan war" in lowered and ("venezuela war" in lowered or "iran military conflict" in lowered):
            return "战争成本叙事升温"
        if "president of lebanon" in lowered or "joseph aoun" in lowered or "airline carriers" in lowered:
            return "黎巴嫩航线开放"
        if "blame immigration chaos" in lowered or ("biden" in lowered and "harris" in lowered and "immigration" in lowered):
            return "移民责任攻防"
        if "grassley" in lowered or "blanche" in lowered or "good ag pick" in lowered:
            return "司法部人事攻防"
        if "prescription drug" in lowered or "drug costs" in lowered:
            return "药价政策宣传"
        if "defense industrial base" in lowered or "defense industrial" in lowered:
            return "国防投资加码"
        if "holy sepulchre" in lowered or "orthodox patriarch" in lowered:
            return "圣墓教堂访问"
        if "world trade center" in lowered and "september 11th" in lowered:
            return "世贸中心到场争议"
        if "kaitlan collins" in lowered or "fake news cnn" in lowered:
            return "CNN记者争议"
        if "populist party in germany" in lowered:
            return "德国民粹党移民议题"
        if "republican national convention" in lowered and "dallas" in lowered:
            return "共和党大会达拉斯预热"
        if "gsa" in lowered and "multiple award schedules" in lowered:
            return "加拿大政府采购施压"
        if "oil prices will drop" in lowered or "three dollars a gallon" in lowered:
            return "油价与伊朗表态"
        if "producer prices" in lowered or "inflation risks" in lowered:
            return "PPI通胀信号"
        if "christopher columbus" in lowered or "eisenhower executive office building" in lowered:
            return "哥伦布雕像"
        if "bombardier" in lowered:
            return "庞巴迪贸易"
        return None

    def _clean_visual_text(self, text: str) -> str:
        text = re.sub(r"https?\s*:\s*//\S+", "", text)
        text = re.sub(r"https?://\S+", "", text)
        text = re.sub(r"\bRT\s*@\s*realDonaldTrump\b", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s+", " ", text)
        return text.strip(" -—:：。")

    def _information_card(self, text: str, index: int, kind: str) -> Image.Image:
        visual_height = self._visual_area_height()
        canvas = self._gradient_canvas(WIDTH, visual_height, kind)
        draw = ImageDraw.Draw(canvas)
        title_font = self._font(86)
        label_font = self._font(34)
        source_font = self._font(26)
        headline = self._card_headline(text, kind)
        label = self._scene_label(kind, index)
        self._draw_scene_symbol(draw, kind)
        draw.text((96, 142), label, fill=(146, 202, 255), font=label_font)
        lines = self._wrap_text(headline, title_font, 1120, max_lines=2)
        line_height = 104
        y = (visual_height - (len(lines) * line_height)) // 2
        for line in lines:
            if line:
                draw.text((120, y), line, fill=(255, 255, 255), font=title_font)
            y += line_height
        if self.template_config.get("show_corner_compliance_label") is not False:
            draw.text((96, visual_height - 72), "信息卡 · 无原帖配图 · 非社交媒体截图", fill=(219, 228, 239), font=source_font)
        return canvas

    def _gradient_canvas(self, width: int, height: int, kind: str = "narration") -> Image.Image:
        image = Image.new("RGB", (width, height), (0, 0, 0))
        draw = ImageDraw.Draw(image)
        base = {
            "hook": (18, 20, 32),
            "context": (20, 24, 36),
            "signal": (18, 24, 38),
            "signal_judgment": (20, 22, 34),
            "bridge": (24, 22, 38),
            "safety": (26, 24, 34),
            "watch_next": (18, 24, 34),
        }.get(kind, (18, 22, 34))
        for y in range(height):
            blend = y / max(1, height - 1)
            color = (
                int(base[0] + 18 * blend),
                int(base[1] + 22 * blend),
                int(base[2] + 44 * blend),
            )
            draw.line([(0, y), (width, y)], fill=color)
        return image

    def _scene_label(self, kind: str, index: int) -> str:
        labels = {
            "show_open": "栏目开场",
            "hook": "快讯开场",
            "context": "主线判断",
            "signal": "事实信号",
            "signal_judgment": "快判断",
            "china_view": "中文视角",
            "bridge": "串联判断",
            "safety": "事实安全阀",
            "watch_next": "继续追踪",
            "show_close": "栏目收束",
        }
        return labels.get(kind, "今日速读" if index == 1 else f"第 {max(1, index - 1)} 段")

    def _draw_scene_symbol(self, draw: ImageDraw.ImageDraw, kind: str) -> None:
        accent = (218, 178, 80)
        muted = (80, 96, 126)
        if kind in {"show_open", "hook"}:
            for offset in range(0, 420, 70):
                draw.rectangle((WIDTH - 520 + offset, 116 + offset // 4, WIDTH - 480 + offset, 330 + offset // 4), fill=accent)
            draw.line((WIDTH - 560, 390, WIDTH - 130, 390), fill=(255, 255, 255), width=8)
        elif kind in {"signal", "signal_judgment"}:
            x0, y0 = WIDTH - 520, 150
            draw.rectangle((x0, y0 + 210, x0 + 420, y0 + 250), fill=accent)
            for i, h in enumerate([120, 170, 220, 150]):
                x = x0 + 40 + i * 90
                draw.rectangle((x, y0 + 210 - h, x + 50, y0 + 210), fill=(232, 236, 245))
            draw.polygon([(x0 + 25, y0 + 82), (x0 + 210, y0), (x0 + 395, y0 + 82)], fill=muted)
        elif kind == "bridge":
            for i in range(3):
                x = WIDTH - 560 + i * 170
                draw.ellipse((x, 160, x + 108, 268), outline=accent, width=10)
                if i < 2:
                    draw.line((x + 108, 214, x + 170, 214), fill=(232, 236, 245), width=8)
        elif kind == "safety":
            x0, y0 = WIDTH - 500, 130
            draw.rounded_rectangle((x0, y0, x0 + 340, y0 + 430), radius=18, outline=(232, 236, 245), width=8)
            for y in [y0 + 90, y0 + 160, y0 + 230, y0 + 300]:
                draw.line((x0 + 52, y, x0 + 288, y), fill=accent, width=7)
        elif kind in {"watch_next", "show_close"}:
            x0, y0 = WIDTH - 520, 160
            draw.ellipse((x0, y0, x0 + 360, y0 + 360), outline=accent, width=12)
            draw.line((x0 + 180, y0 + 180, x0 + 180, y0 + 62), fill=(232, 236, 245), width=10)
            draw.line((x0 + 180, y0 + 180, x0 + 286, y0 + 212), fill=(232, 236, 245), width=10)
        else:
            draw.rectangle((WIDTH - 540, 150, WIDTH - 150, 420), outline=accent, width=10)
            draw.line((WIDTH - 500, 230, WIDTH - 190, 230), fill=(232, 236, 245), width=8)
            draw.line((WIDTH - 500, 310, WIDTH - 240, 310), fill=(232, 236, 245), width=8)

    def _paste_contained(self, canvas: Image.Image, image: Image.Image, box: tuple[int, int, int, int]) -> None:
        left, top, right, bottom = box
        box_width = right - left
        box_height = bottom - top
        scale = min(box_width / image.width, box_height / image.height)
        resized = image.resize((max(1, int(image.width * scale)), max(1, int(image.height * scale))), Image.Resampling.LANCZOS)
        x = left + (box_width - resized.width) // 2
        y = top + (box_height - resized.height) // 2
        canvas.paste(resized, (x, y))

    def _paste_full_bleed(self, canvas: Image.Image, image: Image.Image, box: tuple[int, int, int, int]) -> None:
        """Fill the 16:9 canvas; portrait originals keep a sharp readable hero over their own full-bleed background."""
        left, top, right, bottom = box
        box_width = right - left
        box_height = bottom - top
        image = image.convert("RGB")
        image_ratio = image.width / max(1, image.height)
        box_ratio = box_width / max(1, box_height)
        cover_scale = max(box_width / image.width, box_height / image.height)
        cover = image.resize(
            (max(1, int(image.width * cover_scale)), max(1, int(image.height * cover_scale))),
            Image.Resampling.LANCZOS,
        )
        cover_left = max(0, (cover.width - box_width) // 2)
        cover_top = max(0, (cover.height - box_height) // 2)
        background = cover.crop((cover_left, cover_top, cover_left + box_width, cover_top + box_height))
        if image_ratio < box_ratio * 0.82:
            from PIL import ImageFilter

            background = background.filter(ImageFilter.GaussianBlur(radius=28))
            shade = Image.new("RGBA", background.size, (0, 0, 0, 72))
            background = Image.alpha_composite(background.convert("RGBA"), shade).convert("RGB")
            hero_scale = min((box_width * 0.82) / image.width, box_height / image.height)
            hero = image.resize(
                (max(1, int(image.width * hero_scale)), max(1, int(image.height * hero_scale))),
                Image.Resampling.LANCZOS,
            )
            hero_x = (box_width - hero.width) // 2
            hero_y = (box_height - hero.height) // 2
            background.paste(hero, (hero_x, hero_y))
        canvas.paste(background, (left, top))

    def _draw_brand_label(self, image: Image.Image) -> None:
        draw = ImageDraw.Draw(image)
        font = self._font(34)
        label = "真相社交"
        padding_x = 26
        padding_y = 14
        bbox = draw.textbbox((0, 0), label, font=font)
        width = bbox[2] - bbox[0] + padding_x * 2
        height = bbox[3] - bbox[1] + padding_y * 2
        draw.rounded_rectangle((48, 40, 48 + width, 40 + height), radius=12, fill=(0, 0, 0))
        draw.text((48 + padding_x, 40 + padding_y - 2), label, fill=(255, 255, 255), font=font)

    def _draw_corner_brand_logo(self, image: Image.Image) -> None:
        if self.template_config.get("show_corner_brand_logo") is not True:
            return
        logo_path = Path(str(self.template_config.get("corner_brand_logo_path") or ""))
        if not logo_path.exists():
            return
        width = int(self.template_config.get("corner_brand_logo_width") or 210)
        margin_x = int(self.template_config.get("corner_brand_logo_margin_x") or 46)
        margin_y = int(self.template_config.get("corner_brand_logo_margin_y") or 34)
        position = str(self.template_config.get("corner_brand_logo_position") or "top_right")
        with Image.open(logo_path) as logo_source:
            logo = logo_source.convert("RGBA")
        scale = width / max(1, logo.width)
        logo = logo.resize((width, max(1, int(logo.height * scale))), Image.Resampling.LANCZOS)
        if position == "top_left":
            x = margin_x
        else:
            x = WIDTH - margin_x - logo.width
        y = margin_y
        image.paste(logo, (x, y), logo)

    def _draw_caption_panel(self, image: Image.Image, text: str, source_label: str) -> None:
        if self.template_config.get("show_lower_caption_text") is False:
            return
        draw = ImageDraw.Draw(image)
        draw.rectangle((0, IMAGE_HEIGHT, WIDTH, HEIGHT), fill=CAPTION_BACKGROUND)
        caption_font = self._font(52)
        caption = self._caption_text(text)
        lines = self._wrap_text(caption, caption_font, 1660, max_lines=1)
        if "\n" in caption:
            lines = caption.splitlines()[:2]
        y = IMAGE_HEIGHT + 42
        for line in lines:
            draw.text((120, y), line, fill=(255, 255, 255), font=caption_font)
            y += 76

    def _ending_compliance_card(self, scene_path: Path, sources: list[dict]) -> None:
        canvas = self._gradient_canvas(WIDTH, HEIGHT, "show_close")
        draw = ImageDraw.Draw(canvas)
        heading_font = self._font(72)
        body_font = self._font(44)
        small_font = self._font(30)
        draw.rounded_rectangle((72, 58, 420, 122), radius=12, fill=(0, 0, 0))
        draw.text((96, 68), "Trump Plus", fill=(255, 255, 255), font=small_font)
        draw.text((120, 190), "公开来源与合规说明", fill=(255, 255, 255), font=heading_font)
        lines = [
            "本期为公开信息整理与 AI 辅助解析",
            "非真实新闻截图，已经人工审核",
            "Manual publish only / No platform API / No direct scraper",
        ]
        y = 320
        for line in lines:
            draw.text((128, y), line, fill=(232, 238, 248), font=body_font)
            y += 68
        draw.text((128, 560), "来源编号", fill=(146, 202, 255), font=body_font)
        source_ids = " / ".join(f"S{index}" for index, _source in enumerate(sources[:6], start=1)) or "见平台包"
        draw.text((128, 626), source_ids, fill=(255, 255, 255), font=body_font)
        draw.text((128, 690), "完整来源见 platform package / sources.json", fill=(218, 178, 80), font=small_font)
        self._draw_corner_brand_logo(canvas)
        canvas.save(scene_path)

    def _core_text(self, text: str) -> str:
        if text.startswith("特朗普日更"):
            return "特朗普日更\n三个权力信号同时出现"
        if text.startswith("Trump Plus"):
            return "Trump Plus\n特朗普日更，继续追踪"
        text = self._caption_text(text)
        text = re.sub(r"当前核验状态.*", "", text)
        text = text.replace("，主题是", "：").replace("。", "")
        text = re.sub(r"\s+", "", text)
        return self._trim_display(text, 20) or "公开信息整理"

    def _card_headline(self, text: str, kind: str) -> str:
        if self.template_config.get("show_lower_caption_text") is False:
            return ""
        return self._core_text(text)

    def _caption_text(self, text: str) -> str:
        text = re.sub(r"https?://\S+", "", text)
        text = re.sub(r"\s+", " ", text).strip()
        text = text.replace("real truth social low risk updates", "公开发帖")
        text = text.replace("目前核验状态为 unclear", "当前核验状态为 unclear")
        keyword = self._keyword_caption(text)
        if keyword:
            return keyword
        if "他说到：" in text:
            prefix = text.split("他说到：", 1)[0].strip(" ，。")
            index_match = re.search(r"第\s*(\d+)\s*条", prefix)
            topic = self._post_topic(text)
            status = "当前核验状态为 unclear。" if "unclear" in text else "请结合原始来源理解。"
            if index_match and topic:
                return f"第 {index_match.group(1)} 条：{topic}。{status}"
            return f"{prefix}。{status}"
        parts = [part.strip() for part in re.split(r"(?<=[。！？.!?])", text) if part.strip()]
        return "".join(parts[:2]) if parts else "公开信息整理。"

    def _visual_area_height(self) -> int:
        return HEIGHT if self.template_config.get("show_lower_caption_text") is False else IMAGE_HEIGHT

    def _keyword_caption(self, text: str) -> str | None:
        if text.startswith("特朗普日更"):
            return "特朗普日更\n三个权力信号同时出现\n司法 / 安全 / 公共叙事"
        if "不是他又发" in text or "三个权力信号同时出现" in text:
            return "不是发帖，是议题控制权"
        if "议题控制权测试" in text:
            return "一次议题控制权测试"
        if "第一个信号" in text or "纽约南区检察官" in text or "检察官人选" in text:
            return "信号 1：司法开始转向"
        if "司法与政治阵营" in text or "司法和政治阵营" in text:
            return "司法边界更敏感"
        if "司法人事正在被重新放回" in text or "司法人事重新进入" in text:
            return "司法人事进入权力叙事"
        if "第二个信号" in text or "白宫活动" in text or "征兵广告" in text or "安全与实力" in text:
            return "信号 2：安全叙事加码"
        if "国家机器重新变硬" in text:
            return "国家机器重新变硬"
        if "第三个信号" in text or "战争艺术" in text or "金色视觉" in text:
            return "信号 3：公共符号重塑"
        if "权力、胜利、秩序" in text or "权力符号" in text:
            return "权力、胜利、秩序回到画面"
        if "不要分开看" in text or "司法人事" in text and "国家安全" in text:
            return "三件事，指向同一条主线"
        if "叙事入口" in text or "重新夺回" in text:
            return "重新夺回叙事入口"
        if "公开信息只能说明趋势" in text or "趋势正在变强" in text:
            return "趋势明确，结果未定"
        if "接下来重点" in text or "接下来盯" in text:
            return "接下来盯两个信号\n1. 官方文件是否继续推进\n2. 共和党核心人物是否跟进"
        if text.startswith("Trump Plus"):
            return "Trump Plus\n特朗普日更，继续追踪"
        return None

    def _post_topic(self, text: str) -> str | None:
        lowered = text.lower()
        if "james m. mcdonald" in lowered or "southern district of new york" in lowered:
            return "拟任纽约南区检察官"
        if "freedom 250" in lowered or "peace through strength" in lowered or "war.gov" in lowered:
            return "白宫 UFC 活动与征兵广告"
        if "re-gilding" in lowered or "gilders" in lowered or "arts of war" in lowered:
            return "战争艺术雕塑重镀金"
        if "paraguay" in lowered or "team usa" in lowered:
            return "美国队战胜巴拉圭"
        return None

    def _source_label(self, source: dict | None) -> str:
        if not source:
            return SOURCE_WATERMARK
        status_id = self._status_id(source.get("url", ""))
        if status_id:
            return f"来源：Truth Social / {status_id}"
        return SOURCE_WATERMARK

    def _trim_display(self, text: str, limit: int) -> str:
        return text[:limit]

    def _wrap_plain(self, text: str, width: int, max_lines: int) -> list[str]:
        lines = [text[index : index + width] for index in range(0, len(text), width)]
        return lines[:max_lines] or [""]

    def _wrap_text(self, text: str, font: ImageFont.ImageFont, max_width: int, max_lines: int) -> list[str]:
        split_lines = []
        for paragraph in str(text).splitlines():
            if not paragraph:
                continue
            split_lines.extend(self._wrap_text_line(paragraph, font, max_width, max_lines - len(split_lines)))
            if len(split_lines) >= max_lines:
                return split_lines[:max_lines]
        if split_lines:
            return split_lines[:max_lines]
        return self._wrap_text_line(str(text), font, max_width, max_lines)

    def _wrap_text_line(self, text: str, font: ImageFont.ImageFont, max_width: int, max_lines: int) -> list[str]:
        if max_lines <= 0:
            return []
        lines = []
        current = ""
        for char in text:
            trial = current + char
            bbox = font.getbbox(trial)
            if bbox[2] - bbox[0] <= max_width:
                current = trial
                continue
            if current:
                lines.append(current)
            current = char
            if len(lines) >= max_lines:
                break
        if current and len(lines) < max_lines:
            lines.append(current)
        return lines

    def _draw_footer_label(self, image: Image.Image, text: str) -> None:
        draw = ImageDraw.Draw(image)
        font = self._font(30)
        draw.rounded_rectangle((WIDTH - 620, HEIGHT - 88, WIDTH - 56, HEIGHT - 36), radius=18, fill=(0, 0, 0))
        draw.text((WIDTH - 590, HEIGHT - 78), text, fill=(236, 242, 250), font=font)

    def _font(self, size: int) -> ImageFont.ImageFont:
        for path in [
            "/System/Library/Fonts/PingFang.ttc",
            "/System/Library/Fonts/STHeiti Light.ttc",
            "/Library/Fonts/Arial Unicode.ttf",
        ]:
            if Path(path).exists():
                return ImageFont.truetype(path, size)
        return ImageFont.load_default()

    def _load_json(self, path: Path, fallback):
        if not path.exists():
            return fallback
        return json.loads(path.read_text(encoding="utf-8"))

    def _status_id(self, url: str) -> str | None:
        match = re.search(r"/(\d{12,})(?:\D*$|$)", url)
        return match.group(1) if match else None

    def _srt_time(self, seconds: float) -> str:
        milliseconds = int(round(seconds * 1000))
        hours, remainder = divmod(milliseconds, 3600_000)
        minutes, remainder = divmod(remainder, 60_000)
        secs, millis = divmod(remainder, 1000)
        return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"

    def _concat_path(self, path: Path) -> str:
        return str(path).replace("'", "'\\''")

    def _readme(self, manifest: dict) -> str:
        return "\n".join(
            [
                "# Daily Truth Brief Final Video",
                "",
                "This directory contains a local preview MP4 generated from approved render assets.",
                "",
                "Compliance boundaries:",
                "- Neutral narrator only; no Trump or political figure voice.",
                "- No lip-sync video.",
                "- No fake Truth Social screenshots.",
                "- No automatic publishing.",
                "- Source and compliance details are retained in the ending card, platform package, README, and trace manifest.",
                "- Burned Chinese subtitles are generated from script/narration subtitles, not invented separately.",
                "",
                f"Brief ID: {manifest['brief_id']}",
            ]
        )

    def _subtitle_filter(self, subtitles_path: Path, manifest: dict, output_dir: Path | None = None) -> str | None:
        if not subtitles_path.exists() or not subtitles_path.read_text(encoding="utf-8").strip():
            return None
        subtitle_items = manifest.get("subtitle_items") or self._load_json(subtitles_path.with_suffix(".json"), [])
        template_style = self.template_config.get("subtitle_style") or {}
        style_config = dict((manifest.get("template_settings") or {}).get("subtitle_style") or {})
        style_config.update(template_style)
        if str(style_config.get("renderer") or "").strip().lower() == "drawtext" and subtitle_items and output_dir:
            return self._drawtext_subtitle_filter(subtitle_items, manifest, output_dir)
        font_size = int(style_config.get("font_size", 32))
        margin_v = int(style_config.get("margin_v", 96))
        outline = int(style_config.get("outline", 2))
        escaped_path = self._escape_filter_path(subtitles_path)
        font_name, fonts_dir = self._subtitle_font()
        force_style = (
            f"FontName={font_name}\\,"
            f"FontSize={font_size}\\,"
            "PrimaryColour=&H00FFFFFF\\,"
            "OutlineColour=&H00000000\\,"
            "BorderStyle=3\\,"
            "BackColour=&H99000000\\,"
            f"Outline={outline}\\,"
            "Shadow=0\\,"
            "Alignment=2\\,"
            f"MarginV={margin_v}"
        )
        fontsdir_option = f":fontsdir='{self._escape_filter_path(fonts_dir)}'" if fonts_dir else ""
        return f"subtitles='{escaped_path}':original_size=1920x1080{fontsdir_option}:force_style='{force_style}'"

    def _drawtext_subtitle_filter(self, subtitle_items: list[dict], manifest: dict, output_dir: Path) -> str | None:
        template_style = self.template_config.get("subtitle_style") or {}
        style_config = dict((manifest.get("template_settings") or {}).get("subtitle_style") or {})
        style_config.update(template_style)
        font_size = int(style_config.get("font_size", 32))
        margin_v = int(style_config.get("margin_v", 96))
        outline = int(style_config.get("outline", 2))
        font_file = self._subtitle_font_file()
        text_dir = output_dir / "subtitle_text"
        text_dir.mkdir(parents=True, exist_ok=True)
        filters: list[str] = []
        for item in subtitle_items:
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            start = float(item.get("start_seconds", 0)) + 0.03
            end = float(item.get("end_seconds", start + 1.8)) - 0.03
            if end <= start:
                start = float(item.get("start_seconds", 0))
                end = float(item.get("end_seconds", start + 1.8))
            text_path = text_dir / f"subtitle_{int(item.get('index') or len(filters) + 1):03d}.txt"
            text_path.write_text(text, encoding="utf-8")
            filters.append(
                "drawtext="
                f"fontfile={self._escape_filter_path(font_file)}:"
                f"textfile={self._escape_filter_path(text_path)}:"
                f"fontcolor=white:fontsize={font_size}:"
                f"borderw={outline}:bordercolor=black:"
                "box=1:boxcolor=black@0.58:boxborderw=18:"
                "line_spacing=8:"
                "x=(w-text_w)/2:"
                f"y=h-{margin_v}-text_h:"
                f"enable='between(t\\,{start:.2f}\\,{end:.2f})'"
            )
        return ",".join(filters) if filters else None

    def _subtitle_font(self) -> tuple[str, Path | None]:
        candidates = [
            ("Hiragino Sans GB W6", Path("/System/Library/Fonts")),
            ("Heiti SC Medium", Path("/System/Library/Fonts")),
            ("STHeitiSC-Medium", Path("/System/Library/Fonts")),
            ("Arial Unicode MS", Path("/Library/Fonts")),
            ("DejaVu Sans", Path("/usr/share/fonts/truetype/dejavu")),
        ]
        for name, directory in candidates:
            if directory.exists():
                return name, directory
        return "DejaVu Sans", None

    def _subtitle_font_file(self) -> Path:
        candidates = [
            Path("/System/Library/Fonts/PingFang.ttc"),
            Path("/System/Library/Fonts/STHeiti Light.ttc"),
            Path("/Library/Fonts/Arial Unicode.ttf"),
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        ]
        for path in candidates:
            if path.exists():
                return path
        return candidates[-1]

    def _escape_filter_path(self, path: Path) -> str:
        return str(path.resolve()).replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


@lru_cache(maxsize=8)
def _supports_subtitles_filter(ffmpeg: str) -> bool:
    completed = subprocess.run(
        [ffmpeg, "-hide_banner", "-filters"],
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )
    return completed.returncode == 0 and " subtitles " in completed.stdout
