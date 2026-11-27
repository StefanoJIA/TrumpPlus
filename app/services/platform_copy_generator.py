from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from app.services.published_output_organizer import PublishedOutputOrganizer


class PlatformCopyGenerator:
    generic_topics = {
        "source-reviewed public item",
        "real truth social low risk updates",
        "公开发帖",
    }

    def __init__(self, profile_path: Path | None = None):
        self.profile_path = profile_path or Path("app/config/platform_profiles.yaml")

    def load_profiles(self) -> dict[str, dict[str, Any]]:
        return yaml.safe_load(self.profile_path.read_text(encoding="utf-8"))

    def generate_all(self, brief_payload: dict[str, Any], final_video: dict[str, Any]) -> dict[str, dict[str, Any]]:
        profiles = self.load_profiles()
        return {
            platform: self.generate(platform, profile, brief_payload, final_video)
            for platform, profile in profiles.items()
        }

    def generate(
        self,
        platform: str,
        profile: dict[str, Any],
        brief_payload: dict[str, Any],
        final_video: dict[str, Any],
    ) -> dict[str, Any]:
        topic = self._topic(brief_payload)
        max_chars = int(profile["title_max_chars"])
        labels = self._title_labels(topic)
        count = max(len(brief_payload.get("ranked_posts") or []), len(labels))
        label_text = "、".join(labels[:3]) or "今日信号"
        multi_signal_title = (
            f"特朗普不只是发帖：{label_text}同时出现"
            if len(labels) > 1
            else f"特朗普不只是发帖：{label_text}"
        )
        count_title = (
            f"今日特朗普日更：{count}个信号放在一起看"
            if count > 1
            else f"本期重点：{label_text}"
        )
        traffic_titles = self._traffic_title_options(topic, labels, count)
        dated_title = PublishedOutputOrganizer().dated_title(brief_payload, PublishedOutputOrganizer().publish_date(brief_payload))
        title_options = self._unique_trimmed(
            [
                self._trim(dated_title, max_chars),
                self._trim(multi_signal_title, max_chars),
                self._trim(count_title, max_chars),
                *[self._trim(title, max_chars) for title in traffic_titles],
            ],
            max_items=5,
        )
        source_disclosure = self._source_disclosure(brief_payload.get("script", {}).get("sources") or [])
        ai_disclosure = "AI 辅助整理 / 人工审核；画面为信息整理卡 / AI 生成示意图，不是假截图。"
        one_line_hook = self._one_line_hook(topic, labels, count)
        description = self._trim(
            "\n".join(
                [
                    "本视频为公开政治社交媒体信息的中立整理与背景说明，不构成投票建议或政治动员。",
                    f"一句话版：{one_line_hook}",
                    f"本期关注：{topic}。",
                    "来源与证据见说明/评论区；未获足够证据支持的内容不会写作确认性结论。",
                    source_disclosure,
                    ai_disclosure,
                    "Manual publish only: 平台发布前必须由编辑再次核对来源、字幕、封面和免责声明。",
                ]
            ),
            int(profile["description_max_chars"]),
        )
        checklist = [
            "Manual publish only: 不调用平台自动发布 API。",
            "确认 brief 已 approved，且 safety_review 非 blocked。",
            "确认简介保留来源说明和 AI 辅助整理 / 人工审核提示。",
            "确认标题无夸张误导词，不做支持或反对任何候选人、政党或政治行动的动员。",
            "确认封面为信息整理卡 / AI 生成示意图，不是假 Truth Social 截图。",
            "确认 final_video.mp4 可播放，含画面、字幕和音频轨道。",
        ]
        tags = self._tags(platform, profile)
        return {
            "platform": platform,
            "title_options": title_options,
            "description": description,
            "pinned_comment": f"{source_disclosure}\n{ai_disclosure}\nManual publish only; no automatic posting.",
            "tags": tags,
            "source_disclosure": source_disclosure,
            "ai_disclosure": ai_disclosure,
            "cover_selection": "Use cover.png first. It is an AI-generated Trump editorial illustration with headline overlay, not a real photo, fake screenshot, or platform UI.",
            "video_path": final_video.get("video_path"),
            "manual_publish_checklist": checklist,
            "traffic_strategy": {
                "positioning": "用反差、疑问和具体事件提高首屏点击；不使用无证断言、阴谋论或政治动员话术。",
                "recommended_title": title_options[1] if len(title_options) > 1 else title_options[0],
                "cover_text_style": "大字只放一个矛盾点或事件名，副标题补一句反差判断。",
                "opening_hook": one_line_hook,
            },
            "policy_notes": {
                "automatic_publishing": False,
                "neutral_non_persuasive_copy": True,
                "requires_manual_review_before_publish": True,
            },
        }

    def _topic(self, brief_payload: dict[str, Any]) -> str:
        title = self._clean_topic(str(brief_payload.get("title") or ""))
        if title and title.lower() not in self.generic_topics and not self._looks_like_english_fallback(title):
            return title
        script_title = self._clean_topic(str((brief_payload.get("script") or {}).get("title") or ""))
        if script_title and script_title.lower() not in self.generic_topics and not self._looks_like_english_fallback(script_title):
            return script_title
        narration_topic = self._topic_from_narration(brief_payload)
        if narration_topic:
            return narration_topic
        ranked = brief_payload.get("ranked_posts") or []
        if ranked:
            topic = self._clean_topic(str(ranked[0].get("topic") or ""))
            if topic and topic.lower() not in self.generic_topics and not self._looks_like_english_fallback(topic):
                return topic
            summary = self._clean_topic(str(ranked[0].get("summary") or ranked[0].get("short_excerpt") or ""))
            if summary and not self._looks_like_english_fallback(summary):
                return self._trim(summary, 36)
        return "特朗普日更"

    def _clean_topic(self, text: str) -> str:
        text = re.sub(r"\s+", " ", text).strip()
        text = text.replace("特朗普日更｜", "").replace("特朗普日更：", "")
        text = re.sub(r"^RT\s+@\s*realDonaldTrump\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\bPresident\s+DONALD\s+J\.\s+TRUMP\b", "", text, flags=re.IGNORECASE)
        text = re.sub(r"https?://\S+", "", text)
        return re.sub(r"\s+", " ", text).strip(" ｜|!！；;，,。")

    def _title_labels(self, topic: str) -> list[str]:
        topic = topic.replace("特朗普日更｜", "").replace("特朗普日更：", "")
        labels = [item.strip(" ！!|｜") for item in re.split(r"[！!|｜]", topic) if item.strip(" ！!|｜")]
        return labels[:3]

    def _traffic_title_options(self, topic: str, labels: list[str], count: int) -> list[str]:
        label_text = "、".join(labels[:3]) or topic or "今日更新"
        if "高尔夫" in topic:
            return [
                "特朗普今天只发高尔夫？这条轻内容也有信息量",
                "不是政策，是账号节奏：特朗普高尔夫视频怎么讲",
            ]
        if count > 1:
            return [
                f"今天这{count}条别分开看：{label_text}",
                f"{count}条更新放一起看，味道就变了：{label_text}",
            ]
        return [
            f"一条发帖能看出什么？{label_text}",
            f"特朗普今天这条，重点不是表态：{label_text}",
        ]

    def _one_line_hook(self, topic: str, labels: list[str], count: int) -> str:
        label_text = "、".join(labels[:3]) or topic or "今日更新"
        if "高尔夫" in topic:
            return "今天不是大新闻，但能看出特朗普账号怎样用轻内容维持存在感。"
        if count > 1:
            return f"今天不是逐条念帖，而是把{count}个更新放在一起看它们共同推什么。"
        return f"今天只抓一条：先确认原帖，再拆它为什么值得讲，哪里不能过度解读。"

    def _unique_trimmed(self, options: list[str], *, max_items: int) -> list[str]:
        unique: list[str] = []
        for option in options:
            cleaned = option.strip()
            if cleaned and cleaned not in unique:
                unique.append(cleaned)
            if len(unique) >= max_items:
                break
        return unique

    def _topic_from_narration(self, brief_payload: dict[str, Any]) -> str:
        script = brief_payload.get("script") or {}
        texts = [str(segment.get("text") or "") for segment in script.get("segments") or []]
        if not texts and script.get("text"):
            texts = [str(script["text"])]
        joined = "\n".join(texts)
        labels: list[str] = []
        patterns = [
            r"先看这条，([^。！？\n]{4,24})",
            r"第[一二三四\d]+个信号，([^。！？\n]{4,24})",
            r"围绕([^。！？，,\n]{4,24})",
        ]
        for pattern in patterns:
            for match in re.finditer(pattern, joined):
                label = self._clean_topic(match.group(1))
                if label and not self._looks_like_english_fallback(label) and label not in labels:
                    labels.append(label)
                if len(labels) >= 3:
                    break
            if len(labels) >= 3:
                break
        return "！".join(labels[:3])

    def _looks_like_english_fallback(self, text: str) -> bool:
        normalized = text.strip().lower()
        if not normalized:
            return True
        if normalized in self.generic_topics:
            return True
        ascii_letters = len(re.findall(r"[A-Za-z]", text))
        chinese_chars = len(re.findall(r"[\u4e00-\u9fff]", text))
        return ascii_letters >= 3 and ascii_letters > chinese_chars

    def _source_disclosure(self, sources: list[dict[str, Any]]) -> str:
        if not sources:
            return "Sources: missing; package must not be published until sources are restored."
        lines = ["Sources:"]
        for index, source in enumerate(sources, start=1):
            url = source.get("url") or source.get("source_url") or "missing-url"
            source_type = source.get("type") or "public source"
            lines.append(f"S{index}: {source_type} - {url}")
        return "\n".join(lines)

    def _tags(self, platform: str, profile: dict[str, Any]) -> list[str]:
        base = ["公开信息整理", "事实核验", "国际新闻", "政治社交媒体", "AI辅助整理", "人工审核"]
        platform_tag = {
            "bilibili": "B站短视频",
            "xiaohongshu": "小红书笔记",
            "douyin": "短视频资讯",
            "youtube_shorts": "YouTubeShorts",
        }.get(platform)
        if platform_tag:
            base.append(platform_tag)
        return base[: int(profile["tag_max_count"])]

    def _trim(self, text: str, max_chars: int) -> str:
        if len(text) <= max_chars:
            return text
        return text[: max(0, max_chars - 1)].rstrip() + "…"
