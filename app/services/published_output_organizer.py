from __future__ import annotations

import json
import os
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw, ImageFont


class PublishedOutputOrganizer:
    """Create the date-based manual-publish folder for a finished Trump Plus episode."""

    def __init__(self, base_dir: Path | None = None):
        self.base_dir = base_dir or Path("exports/published")

    def archive(
        self,
        brief_payload: dict[str, Any],
        final_video_payload: dict[str, Any],
        platform_output_dir: str | Path,
        *,
        publish_date: str | None = None,
    ) -> dict[str, Any]:
        date_text = publish_date or self.publish_date(brief_payload) or datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
        output_dir = self.base_dir / date_text
        output_dir.mkdir(parents=True, exist_ok=True)
        publish_dir = output_dir / "publish_package"
        supporting_dir = output_dir / "supporting_files"
        self._reset_output_dirs([publish_dir, supporting_dir])
        self._remove_obsolete_files(
            output_dir,
            [
                "final_video.mp4",
                "cover.png",
                "cover_home_4x3.png",
                "cover_original.png",
                "cover_manifest.json",
                "script.txt",
                "bilibili.json",
                "bilibili_upload_info.txt",
                "sources.json",
                "safety_review.json",
                "qa_report.json",
                "subtitle_audio_sync_report.json",
                "copy_compliance_report.json",
                "evidence_summary.json",
                "fact_check_quality_gate.json",
                "trace_manifest.json",
                "render_report.json",
                "subtitles.srt",
                "subtitles.json",
                "narration_segments.json",
                "scene_timeline.json",
                "metadata.json",
                "bilibili_title.txt",
                "bilibili_description.txt",
                "bilibili_tags.txt",
                "bilibili_pinned_comment.txt",
                "platform_package.zip",
            ],
        )
        platform_dir = Path(platform_output_dir)

        title = self.dated_title(brief_payload, date_text)
        video_source = platform_dir / "final_video.mp4"
        if not video_source.exists() and final_video_payload.get("video_path"):
            video_source = Path(str(final_video_payload["video_path"]))
        copied: dict[str, str] = {}
        self._copy_if_exists(video_source, publish_dir / "final_video.mp4", copied)

        source_cover = platform_dir / "cover.png"
        if source_cover.exists():
            self.render_large_text_cover(source_cover, publish_dir / "cover.png", brief_payload, date_text)
            self.render_home_recommend_cover(source_cover, publish_dir / "cover_home_4x3.png", brief_payload, date_text)
            cover_manifest = self.cover_manifest(brief_payload, date_text)
            (supporting_dir / "cover_manifest.json").write_text(
                json.dumps(cover_manifest, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            self._copy_if_exists(source_cover, supporting_dir / "cover_original.png", copied)
            copied["cover"] = str(publish_dir / "cover.png")
            copied["cover_home_4x3"] = str(publish_dir / "cover_home_4x3.png")
            copied["cover_manifest"] = str(supporting_dir / "cover_manifest.json")

        script_text = str((brief_payload.get("script") or {}).get("text") or brief_payload.get("script_text") or "")
        (supporting_dir / "script.txt").write_text(script_text, encoding="utf-8")
        copied["script"] = str(supporting_dir / "script.txt")

        bilibili = self._load_json(platform_dir / "bilibili.json", {})
        if bilibili:
            bilibili["title_options"] = self._dated_title_options(bilibili, title, date_text)
            bilibili["video_path"] = "final_video.mp4"
            bilibili["cover_path"] = "cover.png"
            bilibili["home_cover_path"] = "cover_home_4x3.png"
            (supporting_dir / "bilibili.json").write_text(json.dumps(bilibili, ensure_ascii=False, indent=2), encoding="utf-8")
            upload_info = self.bilibili_upload_info(bilibili, brief_payload, final_video_payload, date_text)
            (publish_dir / "bilibili_upload_info.txt").write_text(upload_info, encoding="utf-8")
            copied["bilibili"] = str(supporting_dir / "bilibili.json")
            copied["bilibili_upload_info"] = str(publish_dir / "bilibili_upload_info.txt")

        for filename in [
            "sources.json",
            "safety_review.json",
            "qa_report.json",
            "subtitle_audio_sync_report.json",
            "copy_compliance_report.json",
            "evidence_summary.json",
            "fact_check_quality_gate.json",
            "trace_manifest.json",
        ]:
            self._copy_if_exists(platform_dir / filename, supporting_dir / filename, copied)

        render_report = None
        if final_video_payload.get("report_path"):
            render_report = Path(str(final_video_payload["report_path"]))
        if render_report and render_report.exists():
            self._copy_if_exists(render_report, supporting_dir / "render_report.json", copied)
            final_dir = render_report.parent
            for filename in ["subtitles.srt", "subtitles.json", "narration_segments.json", "scene_timeline.json"]:
                self._copy_if_exists(final_dir / filename, supporting_dir / filename, copied)

        metadata = {
            "brief_id": brief_payload.get("id"),
            "publish_date": date_text,
            "title": title,
            "source_title": brief_payload.get("title"),
            "manual_publish_only": True,
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "publish_package_dir": str(publish_dir),
            "supporting_files_dir": str(supporting_dir),
            "files": copied,
        }
        (supporting_dir / "metadata.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
        (output_dir / "README.md").write_text(self._readme(title), encoding="utf-8")
        return {"output_dir": str(output_dir), "title": title, "files": copied}

    def bilibili_upload_info(
        self,
        bilibili: dict[str, Any],
        brief_payload: dict[str, Any],
        final_video_payload: dict[str, Any],
        publish_date: str,
    ) -> str:
        titles = [str(item).strip() for item in (bilibili.get("title_options") or []) if str(item).strip()]
        selected_title = titles[0] if titles else self.dated_title(brief_payload, publish_date)
        tags = [str(item).strip() for item in (bilibili.get("tags") or []) if str(item).strip()]
        duration = final_video_payload.get("duration_seconds") or final_video_payload.get("duration")
        duration_line = f"视频时长：{float(duration):.1f} 秒" if duration else "视频时长：见 render_report.json"
        title_options = "\n".join(f"{index}. {title}" for index, title in enumerate(titles[1:], start=1))
        if not title_options:
            title_options = "无"
        checklist = "\n".join(
            f"- {self._human_bilibili_text(str(item))}" for item in (bilibili.get("manual_publish_checklist") or [])
        )
        if not checklist:
            checklist = "- 人工确认视频、封面、来源、简介与字幕后再发布。"
        description = self._human_bilibili_text(str(bilibili.get("description") or "").strip())
        pinned_comment = self._human_bilibili_text(str(bilibili.get("pinned_comment") or "").strip())
        ai_disclosure = self._human_bilibili_text(str(bilibili.get("ai_disclosure") or "").strip())
        source_disclosure = self._human_bilibili_text(str(bilibili.get("source_disclosure") or "").strip())
        traffic_strategy = self._traffic_strategy_text(bilibili)
        return "\n".join(
            [
                "# B站上传填写清单",
                "",
                f"发布日期：{self._date_label(publish_date)}",
                f"Brief ID：{brief_payload.get('id')}",
                "",
                "## 文件",
                "",
                "视频：final_video.mp4",
                "封面：cover.png",
                "首页推荐封面：cover_home_4x3.png（4:3）",
                "字幕备份：../supporting_files/subtitles.srt（如需单独上传）",
                duration_line,
                "",
                "## 投稿填写",
                "",
                f"标题：{selected_title}",
                "",
                "备选标题：",
                title_options,
                "",
                "## 流量包装建议",
                "",
                traffic_strategy,
                "",
                "分区建议：资讯 / 国际，或按账号后台固定分区选择",
                "类型建议：自制 / 原创；发布前由账号所有者最终确认",
                f"标签：{'、'.join(tags)}",
                "",
                "简介：",
                description,
                "",
                "置顶评论：",
                pinned_comment,
                "",
                "动态文案（可选）：",
                f"{selected_title}。本期为公开信息整理与背景说明，来源见简介。",
                "",
                "## 合规说明",
                "",
                source_disclosure,
                ai_disclosure,
                "仅人工发布：本流程只生成素材包，不自动发布。",
                "",
                "## 上传前检查",
                "",
                checklist,
                "",
            ]
        )

    def _traffic_strategy_text(self, bilibili: dict[str, Any]) -> str:
        strategy = bilibili.get("traffic_strategy") or {}
        if not strategy:
            return "无；按默认标题和封面发布。"
        lines = []
        for label, key in [
            ("推荐标题", "recommended_title"),
            ("首屏定位", "positioning"),
            ("封面策略", "cover_text_style"),
            ("开头钩子", "opening_hook"),
        ]:
            value = self._human_bilibili_text(str(strategy.get(key) or "").strip())
            if value:
                lines.append(f"{label}：{value}")
        return "\n".join(lines) or "无；按默认标题和封面发布。"

    def _human_bilibili_text(self, text: str) -> str:
        replacements = {
            "Sources:": "来源：",
            "post_or_archive": "公开帖文/存档",
            "public source": "公开来源",
            "Manual publish only:": "仅人工发布：",
            "Manual publish only; no automatic posting.": "仅人工发布；本流程不会自动投稿。",
        }
        for old, new in replacements.items():
            text = text.replace(old, new)
        text = text.replace("仅人工发布： ", "仅人工发布：")
        return text

    def publish_date(self, brief_payload: dict[str, Any]) -> str:
        metadata = brief_payload.get("metadata_json") or {}
        for key in ["publish_date", "target_date", "date"]:
            value = metadata.get(key)
            if value:
                return str(value)[:10]
        env_date = os.getenv("TRUMPPLUS_TARGET_DATE")
        if env_date:
            return env_date[:10]
        ranked = brief_payload.get("ranked_posts") or []
        if ranked and ranked[0].get("published_at"):
            return str(ranked[0]["published_at"])[:10]
        return ""

    def dated_title(self, brief_payload: dict[str, Any], publish_date: str) -> str:
        topic = self._topic_from_brief(brief_payload)
        if not publish_date:
            return f"特朗普日更｜{topic}"
        date_label = self._date_label(publish_date)
        return f"特朗普日更｜{date_label}｜{topic}"

    def render_large_text_cover(self, source_cover: Path, target: Path, brief_payload: dict[str, Any], publish_date: str) -> None:
        with Image.open(source_cover) as source:
            image = source.convert("RGB").resize((1920, 1080), Image.Resampling.LANCZOS)
        overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
        draw_overlay = ImageDraw.Draw(overlay)
        draw_overlay.rectangle((0, 0, 1180, 1080), fill=(4, 8, 16, 255))
        for x in range(980, 1320):
            alpha = int(255 * max(0, 1 - (x - 980) / 340))
            draw_overlay.line((x, 0, x, 1080), fill=(4, 8, 16, alpha))
        draw_overlay.rectangle((0, 760, 1180, 1080), fill=(4, 8, 16, 255))
        draw_overlay.rectangle((1180, 760, 1920, 1080), fill=(0, 0, 0, 84))
        image = Image.alpha_composite(image.convert("RGBA"), overlay).convert("RGB")
        draw = ImageDraw.Draw(image)

        topic = self._topic_from_brief(brief_payload)
        lines = self._cover_lines(topic)
        accent = (255, 230, 44) if not any(term in topic for term in ["伊朗", "施压", "警告"]) else (255, 74, 64)
        date_label = self._date_label(publish_date)

        draw.rounded_rectangle((70, 58, 374, 126), radius=14, fill=(0, 0, 0))
        draw.text((96, 70), "特朗普日更", fill=(255, 255, 255), font=self._font(42))
        date_font = self._font(38)
        date_bbox = draw.textbbox((0, 0), date_label, font=date_font)
        date_width = date_bbox[2] - date_bbox[0]
        date_box = (70, 152, 118 + date_width + 56, 222)
        draw.rounded_rectangle(date_box, radius=35, fill=(255, 255, 255), outline=accent, width=4)
        draw.rectangle((70, 178, 86, 196), fill=accent)
        draw.text((118, 166), date_label, fill=(18, 24, 34), font=date_font)

        y = 286 if len(lines) >= 3 else 315
        for line in lines:
            font = self._font(132 if len(lines) >= 3 and len(line) <= 7 else 150 if len(line) <= 5 else 130 if len(line) <= 7 else 104)
            draw.text((76, y), line, fill=accent, font=font, stroke_width=7, stroke_fill=(0, 0, 0))
            y += 146 if len(lines) >= 3 else 164

        subline = self._cover_subline(topic)
        draw.text((82, 820), subline, fill=(255, 255, 255), font=self._font(70), stroke_width=5, stroke_fill=(0, 0, 0))
        target.parent.mkdir(parents=True, exist_ok=True)
        image.save(target, "PNG")

    def render_home_recommend_cover(self, source_cover: Path, target: Path, brief_payload: dict[str, Any], publish_date: str) -> None:
        width, height = 1600, 1200
        with Image.open(source_cover) as source:
            image = self._cover_crop(source.convert("RGB"), (width, height), focus_x=0.62)

        overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
        draw_overlay = ImageDraw.Draw(overlay)
        draw_overlay.rectangle((0, 0, 940, height), fill=(3, 7, 14, 255))
        for x in range(780, 1080):
            alpha = int(244 * max(0, 1 - (x - 780) / 300))
            draw_overlay.line((x, 0, x, height), fill=(3, 7, 14, alpha))
        draw_overlay.rectangle((0, 830, 1080, height), fill=(3, 7, 14, 248))
        image = Image.alpha_composite(image.convert("RGBA"), overlay).convert("RGB")
        draw = ImageDraw.Draw(image)

        topic = self._topic_from_brief(brief_payload)
        lines = self._cover_lines(topic)
        date_label = self._compact_date_label(publish_date)
        accent = (255, 230, 44)
        alert = (255, 74, 64)

        draw.rounded_rectangle((70, 58, 354, 128), radius=14, fill=(0, 0, 0))
        draw.text((98, 72), "特朗普日更", fill=(255, 255, 255), font=self._font(42))
        draw.rounded_rectangle((70, 154, 354, 218), radius=32, fill=(255, 255, 255), outline=alert, width=4)
        draw.text((105, 166), date_label, fill=(18, 24, 34), font=self._font(38))

        y = 300 if len(lines) >= 3 else 338
        for index, line in enumerate(lines[:3]):
            font = self._font(132 if len(lines) >= 3 else 174 if len(line) <= 5 else 150 if len(line) <= 7 else 124)
            color = accent if index == 0 else alert
            draw.text((72, y), line, fill=color, font=font, stroke_width=8, stroke_fill=(0, 0, 0))
            y += 158 if len(lines) >= 3 else 190

        subline = self._cover_subline(topic)
        draw.rounded_rectangle((70, 930, 830, 1034), radius=10, fill=(0, 0, 0))
        draw.rectangle((70, 930, 92, 1034), fill=alert)
        draw.text((122, 952), subline, fill=(255, 255, 255), font=self._font(64), stroke_width=4, stroke_fill=(0, 0, 0))

        target.parent.mkdir(parents=True, exist_ok=True)
        image.save(target, "PNG")

    def _cover_crop(self, source: Image.Image, target_size: tuple[int, int], *, focus_x: float) -> Image.Image:
        target_width, target_height = target_size
        scale = max(target_width / source.width, target_height / source.height)
        resized = source.resize((int(source.width * scale + 0.5), int(source.height * scale + 0.5)), Image.Resampling.LANCZOS)
        max_left = max(0, resized.width - target_width)
        left = int(max_left * min(1.0, max(0.0, focus_x)))
        top = max(0, (resized.height - target_height) // 2)
        return resized.crop((left, top, left + target_width, top + target_height))

    def cover_manifest(self, brief_payload: dict[str, Any], publish_date: str) -> dict[str, Any]:
        topic = self._topic_from_brief(brief_payload)
        return {
            "publish_date": publish_date,
            "date_label": self._date_label(publish_date),
            "topic": topic,
            "headline_lines": self._cover_lines(topic),
            "subline": self._cover_subline(topic),
            "bottom_fine_print": False,
            "home_cover": {
                "filename": "cover_home_4x3.png",
                "size": [1600, 1200],
                "aspect_ratio": "4:3",
                "bottom_fine_print": False,
            },
        }

    def _copy_if_exists(self, source: Path, target: Path, copied: dict[str, str]) -> None:
        if source.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            copied[target.name] = str(target)

    def _reset_output_dirs(self, dirs: list[Path]) -> None:
        for path in dirs:
            if path.exists():
                shutil.rmtree(path)
            path.mkdir(parents=True, exist_ok=True)

    def _remove_obsolete_files(self, output_dir: Path, filenames: list[str]) -> None:
        for filename in filenames:
            path = output_dir / filename
            if path.is_file():
                path.unlink()

    def _dated_title_options(self, bilibili: dict[str, Any], title: str, publish_date: str) -> list[str]:
        options = [title]
        for option in bilibili.get("title_options") or []:
            cleaned = self._topic_text(str(option))
            dated = f"特朗普日更｜{self._date_label(publish_date)}｜{cleaned}"
            if dated not in options:
                options.append(dated)
        return options[:3]

    def _topic_text(self, title: str) -> str:
        title = re.sub(r"【?20\d{2}年\d{1,2}月\d{1,2}日】?", "", title)
        title = title.replace("特朗普日更｜", "").replace("特朗普日更：", "")
        title = re.sub(r"^\d{4}年\d{1,2}月\d{1,2}日[｜| ]*", "", title)
        title = title.strip(" ｜|!！。")
        return title or "今日 Truth Social 重点"

    def _topic_from_brief(self, brief_payload: dict[str, Any]) -> str:
        candidates = [
            self._topic_text(str(brief_payload.get("title") or "")),
            self._topic_text(str((brief_payload.get("script") or {}).get("title") or "")),
        ]
        for candidate in candidates:
            if self._is_publishable_topic(candidate):
                return candidate
        narration_topic = self._topic_from_narration(brief_payload)
        if narration_topic:
            return narration_topic
        ranked = brief_payload.get("ranked_posts") or []
        for post in ranked:
            for key in ["topic", "summary", "short_excerpt"]:
                candidate = self._topic_text(str(post.get(key) or ""))
                if self._is_publishable_topic(candidate):
                    return candidate[:36]
        return "今日 Truth Social 重点"

    def _topic_from_narration(self, brief_payload: dict[str, Any]) -> str:
        script = brief_payload.get("script") or {}
        texts = [str(segment.get("text") or "") for segment in script.get("segments") or []]
        if not texts and script.get("text"):
            texts = [str(script["text"])]
        joined = "\n".join(texts)
        labels: list[str] = []
        for pattern in [
            r"先看这条，([^。！？\n]{4,24})",
            r"第[一二三四\d]+个信号，([^。！？\n]{4,24})",
            r"围绕([^。！？，,\n]{4,24})",
        ]:
            for match in re.finditer(pattern, joined):
                label = self._topic_text(match.group(1))
                if self._is_publishable_topic(label) and label not in labels:
                    labels.append(label)
                if len(labels) >= 3:
                    break
            if len(labels) >= 3:
                break
        return "！".join(labels[:3])

    def _is_publishable_topic(self, topic: str) -> bool:
        normalized = topic.strip().lower()
        if not normalized:
            return False
        if normalized in {"source-reviewed public item", "real truth social low risk updates", "公开发帖"}:
            return False
        ascii_letters = len(re.findall(r"[A-Za-z]", topic))
        chinese_chars = len(re.findall(r"[\u4e00-\u9fff]", topic))
        return not (ascii_letters >= 3 and ascii_letters > chinese_chars)

    def _cover_lines(self, topic: str) -> list[str]:
        if "霍尔木兹" in topic:
            return ["霍尔木兹", "安全警告"]
        if "白宫工程" in topic:
            return ["白宫工程", "争议升级"]
        if "贝森特" in topic and "伊朗" in topic:
            return ["贝森特", "施压伊朗"]
        if "油价叙事" in topic and "FBI记录争议" in topic:
            return ["油价叙事", "FBI记录争议"]
        if "高尔夫" in topic:
            return ["今天只发", "高尔夫"]
        if "安大略湖" in topic or "Lake America" in topic:
            if "委内瑞拉" in topic:
                return ["改名争议", "石油协议"]
            return ["安大略湖", "改名争议"]
        if "委内瑞拉" in topic:
            return ["委内瑞拉", "石油协议"]
        pieces = [piece.strip() for piece in re.split(r"[！!｜|，,]", topic) if piece.strip()]
        if len(pieces) >= 3:
            return [self._trim_line(piece) for piece in pieces[:3]]
        if len(pieces) >= 2:
            return [self._trim_line(pieces[0]), self._trim_line(pieces[1])]
        text = pieces[0] if pieces else topic
        return [self._trim_line(text[:6]), self._trim_line(text[6:12] or "重点速读")]

    def _cover_subline(self, topic: str) -> str:
        if "霍尔木兹" in topic:
            return "加拿大法语争议也升温"
        if "白宫工程" in topic:
            return "特朗普今天说了什么"
        if "贝森特" in topic:
            return "财政制裁与伊朗经济压力"
        if "油价叙事" in topic and "FBI记录争议" in topic:
            return "能源价格与旧案争议"
        if "高尔夫" in topic:
            return "轻内容，也要讲清楚"
        if "安大略湖" in topic or "Lake America" in topic:
            if "委内瑞拉" in topic:
                return "纽约州长、加拿大与拉美能源"
            return "纽约州长与加拿大争议"
        if "委内瑞拉" in topic:
            return "特朗普原帖的能源大说法"
        if "世贸中心" in topic and "加拿大" in topic:
            return "五条真实社交更新"
        return "今天重点速读"

    def _trim_line(self, text: str) -> str:
        return text if len(text) <= 8 else text[:8]

    def _date_label(self, publish_date: str) -> str:
        parsed = datetime.strptime(publish_date[:10], "%Y-%m-%d")
        return f"{parsed.year}年{parsed.month}月{parsed.day}日"

    def _compact_date_label(self, publish_date: str) -> str:
        parsed = datetime.strptime(publish_date[:10], "%Y-%m-%d")
        return f"{parsed.year}.{parsed.month:02d}.{parsed.day:02d}"

    def _font(self, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
        for candidate in [
            "/System/Library/Fonts/PingFang.ttc",
            "/System/Library/Fonts/STHeiti Light.ttc",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "C:/Windows/Fonts/msyh.ttc",
        ]:
            try:
                return ImageFont.truetype(candidate, size)
            except OSError:
                continue
        return ImageFont.load_default()

    def _load_json(self, path: Path, default: Any) -> Any:
        if not path.exists():
            return default
        return json.loads(path.read_text(encoding="utf-8"))

    def _readme(self, title: str) -> str:
        return "\n".join(
            [
                "# Trump Plus Manual Publish Package",
                "",
                f"Title: {title}",
                "",
                "Upload-ready files are in `publish_package/`:",
                "- `final_video.mp4`",
                "- `cover.png`",
                "- `cover_home_4x3.png`",
                "- `bilibili_upload_info.txt`",
                "",
                "Audit, source, script, subtitle, QA, and render reports are in `supporting_files/`.",
                "Manual publish only. No platform upload API is called by this archive step.",
                "",
            ]
        )
