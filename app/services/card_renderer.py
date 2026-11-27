from pathlib import Path
from datetime import date
import os
import re
from textwrap import wrap

from PIL import Image, ImageDraw, ImageFont

from app.services.video_template_config import load_video_template_config


class CardRenderer:
    size = (1920, 1080)

    def __init__(self, template_config: dict | None = None):
        self.template_config = template_config or load_video_template_config()

    def render_cards(self, brief_payload: dict, output_dir: Path) -> list[dict]:
        sources = brief_payload["script"]["sources"]
        source_numbers = " ".join(f"[S{index}]" for index, _ in enumerate(sources, start=1))
        top_post = brief_payload["ranked_posts"][0] if brief_payload["ranked_posts"] else {}
        verdicts = sorted({item["verdict"] for item in brief_payload["fact_checks"]}) or ["unclear"]
        cards = [
            ("cover.png", "真相社交", brief_payload["title"], source_numbers, False),
            ("card_01_topic.png", "今日主线", top_post.get("summary", "No topic summary available."), source_numbers, False),
            ("card_02_fact_check.png", "事实安全阀", "核验状态：" + " / ".join(verdicts), source_numbers, False),
            ("card_03_timeline.png", "三个信号", self._timeline_text(brief_payload), source_numbers, False),
            ("card_04_sources.png", "公开来源与合规说明", self._sources_text(sources), "", True),
        ]
        rendered = []
        for filename, heading, body, source_numbers_text, is_sources_card in cards:
            path = output_dir / filename
            if filename == "cover.png" and self._use_ai_portrait_cover():
                self._render_cover_card(path, brief_payload, source_numbers_text)
                scene_type = "ai_portrait_cover"
            else:
                self._render_card(path, heading, body, source_numbers_text, is_sources_card)
                scene_type = "information_card"
            rendered.append(
                {
                    "filename": filename,
                    "path": str(path),
                    "label": "信息整理卡 / AI 生成示意图",
                    "scene_type": scene_type,
                    "is_sources_card": is_sources_card,
                    "corner_label_text": None,
                    "contains_source_summary": is_sources_card,
                    "contains_compliance_summary": is_sources_card,
                    "cover_mood": self._cover_mood(brief_payload) if filename == "cover.png" else None,
                }
            )
        return rendered

    def _use_ai_portrait_cover(self) -> bool:
        cover_style = self.template_config.get("cover_style") or {}
        return bool(cover_style.get("use_ai_trump_portrait", False))

    def _render_cover_card(self, path: Path, brief_payload: dict, source_numbers: str) -> None:
        mood = self._cover_mood(brief_payload)
        portrait_path = self._cover_asset_path(mood)
        if not portrait_path:
            self._render_card(path, "真相社交", brief_payload["title"], source_numbers, False)
            return
        with Image.open(portrait_path) as source:
            image = source.convert("RGB").resize(self.size, Image.Resampling.LANCZOS)
        overlay = Image.new("RGBA", self.size, (0, 0, 0, 0))
        overlay_draw = ImageDraw.Draw(overlay)
        for x in range(self.size[0]):
            strength = max(0, min(210, int(220 * (1 - x / 1180))))
            overlay_draw.line((x, 0, x, self.size[1]), fill=(5, 8, 16, strength))
        overlay_draw.rectangle((0, 0, self.size[0], self.size[1]), fill=(0, 0, 0, 24))
        image = Image.alpha_composite(image.convert("RGBA"), overlay).convert("RGB")
        draw = ImageDraw.Draw(image)
        title_font = self._font(92)
        title_font_small = self._font(78)
        label_font = self._font(42)
        tag_font = self._font(30)
        small_font = self._font(24)
        accent = (238, 194, 82) if mood != "conflict" else (238, 74, 74)

        draw.rounded_rectangle((74, 58, 338, 124), radius=14, fill=(0, 0, 0))
        draw.text((98, 70), "特朗普日更", fill=(255, 255, 255), font=label_font)
        date_label = self._cover_date_label(brief_payload)
        draw.text((78, 154), f"{date_label} · Truth Social 快讯", fill=accent, font=tag_font)
        if source_numbers and self.template_config.get("show_source_numbers", True):
            draw.text((78, 198), source_numbers[:64], fill=(220, 228, 242), font=small_font)

        headline_lines = self._cover_headline_lines(str(brief_payload.get("title") or "特朗普日更"))
        y = 286
        for line in headline_lines:
            font = title_font if len(line) <= 8 else title_font_small if len(line) <= 12 else self._font(66)
            draw.text((78, y), line, fill=(255, 255, 255), font=font, stroke_width=4, stroke_fill=(0, 0, 0))
            y += 102 if font == title_font else 90 if font == title_font_small else 78

        hook = self._cover_hook(brief_payload)
        hook_y = min(y + 34, 778)
        draw.rounded_rectangle((78, hook_y, 880, hook_y + 84), radius=10, fill=(0, 0, 0))
        draw.rectangle((78, hook_y, 94, hook_y + 84), fill=accent)
        draw.text((118, hook_y + 20), hook, fill=(255, 255, 255), font=tag_font)
        image.save(path, "PNG")

    def _cover_asset_path(self, mood: str) -> Path | None:
        cover_style = self.template_config.get("cover_style") or {}
        asset_dir = Path(str(cover_style.get("asset_dir") or "app/assets/trump_plus/covers"))
        candidates = [
            asset_dir / f"trump_{mood}.png",
            asset_dir / f"trump_{cover_style.get('default_mood', 'stern')}.png",
            asset_dir / "trump_stern.png",
        ]
        for candidate in candidates:
            if candidate.exists():
                return candidate
        return None

    def _cover_mood(self, brief_payload: dict) -> str:
        title = str(brief_payload.get("title") or "")
        source_text = " ".join(
            str(post.get("summary") or post.get("short_excerpt") or post.get("topic") or "")
            for post in brief_payload.get("ranked_posts", [])
        )
        text = f"{title} {source_text}".lower()
        title_lower = title.lower()
        strong_conflict_terms = ["施压", "攻防", "司法", "法院", "检察官", "战争", "移民", "关税", "预算", "filibuster", "tariff", "court", "war", "border"]
        if any(term in title_lower for term in strong_conflict_terms):
            return "conflict"
        conflict_terms = ["施压", "攻防", "司法", "法院", "检察官", "战争", "移民", "关税", "预算", "filibuster", "tariff", "court", "war", "border"]
        victory_terms = ["背书", "祝贺", "胜利", "赢", "冠军", "庆典", "烟花", "congratulations", "victory", "wins", "winner"]
        conflict_hits = sum(1 for term in conflict_terms if term in text)
        victory_hits = sum(1 for term in victory_terms if term in text)
        if conflict_hits >= victory_hits and conflict_hits > 0:
            return "conflict"
        if victory_hits > 0:
            return "victory"
        return str((self.template_config.get("cover_style") or {}).get("default_mood") or "stern")

    def _cover_headline_lines(self, title: str) -> list[str]:
        title = title.replace("特朗普日更｜", "").replace("特朗普日更：", "")
        pieces = [piece.strip(" ！!|｜") for piece in re.split(r"[！!|｜]", title) if piece.strip(" ！!|｜")]
        if not pieces:
            pieces = ["今日特朗普快讯"]
        translated = [self._translate_cover_piece(piece) for piece in pieces]
        cleaned = [piece for piece in translated if piece]
        return [self._trim_cover_line(piece) for piece in (cleaned[:3] or ["今日特朗普快讯"])]

    def _translate_cover_piece(self, piece: str) -> str:
        lowered = piece.lower()
        if "missouri supre" in lowered or ("missouri" in lowered and "map" in lowered):
            return "密苏里选区地图争议"
        if "maria bartiromo" in lowered or "i can’t believe ma" in lowered or "i can't believe ma" in lowered:
            return "玛丽亚节目变动"
        if "adam telle" in lowered or "acting secretary of the army" in lowered:
            return "陆军代理部长人事"
        if "carney" in lowered or "canadian" in lowered:
            return "加拿大经济攻防"
        latin_words = re.findall(r"[A-Za-z]+", piece)
        if len(latin_words) >= 2 and not re.search(r"[\u4e00-\u9fff]", piece):
            return ""
        return piece

    def _cover_date_label(self, brief_payload: dict) -> str:
        raw = os.getenv("TRUMPPLUS_TARGET_DATE", "").strip()
        if not raw:
            ranked_posts = brief_payload.get("ranked_posts") or []
            raw = str((ranked_posts[0] if ranked_posts else {}).get("published_at") or "")[:10]
        try:
            parsed = date.fromisoformat(raw)
        except ValueError:
            return raw or "今日"
        return f"{parsed.year}年{parsed.month}月{parsed.day}日"

    def _trim_cover_line(self, text: str) -> str:
        return text if len(text) <= 14 else text[:13] + "…"

    def _cover_hook(self, brief_payload: dict) -> str:
        count = len(brief_payload.get("ranked_posts") or [])
        if count >= 3:
            return f"{count}个爆点同时出现"
        if count == 2:
            return "两个信号，放在一起看"
        return "一个信号，先看方向"

    def _render_card(self, path: Path, heading: str, body: str, source_numbers: str, is_sources_card: bool) -> None:
        image = self._gradient_canvas()
        draw = ImageDraw.Draw(image)
        title_font = self._font(78)
        heading_font = self._font(36)
        body_font = self._font(50)
        small_font = self._font(28)
        draw.rounded_rectangle((64, 52, 390, 112), radius=12, fill=(0, 0, 0))
        draw.text((88, 62), "Trump Plus", fill=(255, 255, 255), font=heading_font)
        draw.text((88, 156), heading, fill=(146, 202, 255), font=heading_font)
        if source_numbers and self.template_config.get("show_source_numbers", True):
            draw.text((88, 220), source_numbers[:80], fill=(218, 178, 80), font=small_font)
        y = 320
        wrap_width = 34 if is_sources_card else 30
        max_lines = 9 if is_sources_card else 6
        for line in self._wrap(body, wrap_width, max_lines=max_lines):
            draw.text((120, y), line, fill=(255, 255, 255), font=body_font)
            y += 72
        if is_sources_card:
            draw.rectangle((0, 780, self.size[0], self.size[1]), fill=(26, 26, 46))
            draw.text((120, 830), "完整来源见 platform package / sources.json", fill=(255, 255, 255), font=body_font)
            draw.text((120, 920), "Manual publish only. No platform API. No direct scraper.", fill=(196, 205, 219), font=small_font)
        image.save(path, "PNG")

    def _font(self, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
        candidates = [
            "/System/Library/Fonts/PingFang.ttc",
            "/System/Library/Fonts/STHeiti Light.ttc",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "C:/Windows/Fonts/msyh.ttc",
            "C:/Windows/Fonts/arial.ttf",
        ]
        for candidate in candidates:
            try:
                return ImageFont.truetype(candidate, size)
            except OSError:
                continue
        return ImageFont.load_default()

    def _wrap(self, text: str, width: int, max_lines: int = 6) -> list[str]:
        lines: list[str] = []
        for paragraph in str(text).splitlines() or [str(text)]:
            lines.extend(wrap(paragraph, width=width) or [""])
        return lines[:max_lines]

    def _wrap_by_width(self, text: str, font: ImageFont.ImageFont, max_width: int, max_lines: int) -> list[str]:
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
        return lines[:max_lines] or [text[:12]]

    def _gradient_canvas(self) -> Image.Image:
        image = Image.new("RGB", self.size, (8, 12, 22))
        draw = ImageDraw.Draw(image)
        for y in range(self.size[1]):
            blend = y / max(1, self.size[1] - 1)
            color = (int(8 + 18 * blend), int(12 + 18 * blend), int(22 + 40 * blend))
            draw.line([(0, y), (self.size[0], y)], fill=color)
        return image

    def _timeline_text(self, brief_payload: dict) -> str:
        return "\n".join(
            f"{index}. {post.get('topic', 'topic')} - {post.get('published_at', '')[:10]}"
            for index, post in enumerate(brief_payload["ranked_posts"], start=1)
        )

    def _sources_text(self, sources: list[dict]) -> str:
        lines = [
            "本期为公开信息整理与 AI 辅助解析",
            "非真实新闻截图，已经人工审核",
        ]
        lines.extend(f"S{index}: {self._short_source(source.get('url', ''))}" for index, source in enumerate(sources[:6], start=1))
        lines.append("完整来源见 platform package / sources.json")
        return "\n".join(lines)

    def _short_source(self, url: str) -> str:
        return url.replace("https://", "").replace("http://", "")[:52]
