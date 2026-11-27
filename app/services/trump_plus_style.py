from __future__ import annotations

import re
from typing import Any


class TrumpPlusStyleGuide:
    """Deterministic short-video style rules for Trump Plus daily briefs."""

    action_words = ["升级", "反击", "站队", "施压", "叫停", "加码", "转向"]

    def build_script(self, ranked_posts: list[dict[str, Any]], fact_checks: list[dict[str, Any]], verdict_phrase: str) -> dict[str, Any]:
        sources = [{"url": post["source_url"], "post_id": post["post_id"], "type": "post_or_archive"} for post in ranked_posts]
        sources.extend(self.background_sources(ranked_posts))
        if self._is_sep_8_digest(ranked_posts):
            return self._build_sep_8_digest(ranked_posts, sources)
        if self._is_sep_7_digest(ranked_posts):
            return self._build_sep_7_digest(ranked_posts, sources)
        if self._is_sep_9_digest(ranked_posts):
            return self._build_sep_9_digest(ranked_posts, sources)
        if self._is_sep_14_digest(ranked_posts):
            return self._build_sep_14_digest(ranked_posts, sources)
        posts = ranked_posts[:5]
        title = self.title(posts)
        if self._is_sep_3_digest(posts):
            return self._build_sep_3_digest(posts, sources)
        if self._is_aug_28_digest(posts):
            return self._build_aug_28_digest(posts, sources)
        if self._is_today_canada_digest(posts):
            return self._build_compact_today_digest(posts, sources, title)
        labels = [self.topic_label(post) for post in posts]
        label_text = "、".join(labels[:4]) or "公开发帖"
        signal_count = len(posts)
        hook_prefix = "四件事" if signal_count >= 4 else "三件事" if signal_count >= 3 else f"{signal_count}条重点"
        durations = self.segment_durations(signal_count)
        segments: list[dict[str, Any]] = [
            {
                "kind": "show_open",
                "text": "特朗普每日更新，阿普上线。",
                "source_index": None,
                "duration_seconds": durations["show_open"],
            },
            {
                "kind": "hook",
                "text": self.hook_line(hook_prefix, labels, posts),
                "source_index": None,
                "duration_seconds": durations["hook"],
            }
        ]
        for index, post in enumerate(posts, start=1):
            segments.extend(
                [
                    {
                        "kind": "signal",
                        "text": self.signal_line(index, post, signal_count),
                        "source_index": index - 1,
                        "duration_seconds": durations["signal"],
                    },
                    {
                        "kind": "signal_judgment",
                        "text": self.analysis_line(index, post),
                        "source_index": index - 1,
                        "duration_seconds": durations["signal_judgment"],
                    },
                    {
                        "kind": "china_view",
                        "text": self.china_view_line(index, post),
                        "source_index": index - 1,
                        "duration_seconds": durations["china_view"],
                    },
                ]
            )
            if signal_count == 1:
                segments.extend(
                    [
                        {
                        "kind": "context",
                        "text": self.context_line(post),
                        "source_index": index - 1,
                        "duration_seconds": 14.0,
                        },
                        {
                            "kind": "background",
                            "text": self.background_line(post),
                            "source_index": None,
                            "duration_seconds": 25.0,
                        },
                        {
                            "kind": "source_boundary",
                            "text": self.source_boundary_line(post),
                            "source_index": index - 1,
                            "duration_seconds": 18.0,
                        },
                    ]
                )
        if signal_count == 2:
            segments.append(
                {
                    "kind": "context",
                    "text": self.two_signal_context_line(posts),
                    "source_index": None,
                    "duration_seconds": 24.0,
                }
            )
        segments.extend(
            [
                {
                    "kind": "bridge",
                    "text": self.bridge_line(signal_count, label_text),
                    "source_index": None,
                    "duration_seconds": durations["bridge"],
                },
            ]
        )
        segments.extend(
            [
                {
                    "kind": "safety",
                    "text": self.safety_line(posts, verdict_phrase),
                    "source_index": None,
                    "duration_seconds": durations["safety"],
                },
                {
                    "kind": "show_close",
                    "text": self.close_line(posts),
                    "source_index": None,
                    "duration_seconds": durations["show_close"],
                },
            ]
        )
        subtitles = self.subtitles(segments)
        return {
            "title": title,
            "text": "\n".join(segment["text"] for segment in segments),
            "subtitle_draft": subtitles,
            "sources": sources,
            "style_profile": {
                "name": "trump_plus_hot_brief",
                "inspired_by": "high-frequency political news explainer format",
                "structure": ["hook", "context", "signals", "judgment", "brief_safety", "closing"],
                "fact_safety_valve": True,
                "max_main_points": 4,
            },
            "segments": segments,
        }

    def segment_durations(self, signal_count: int) -> dict[str, float]:
        if signal_count <= 2:
            return {
                "show_open": 2.0,
                "hook": 10.0,
                "signal": 14.0,
                "signal_judgment": 14.0,
                "china_view": 16.0,
                "bridge": 12.0,
                "safety": 5.0,
                "watch_next": 0.0,
                "show_close": 2.0,
            }
        if signal_count == 3:
            return {
                "show_open": 2.0,
                "hook": 9.0,
                "signal": 10.0,
                "signal_judgment": 10.0,
                "china_view": 12.0,
                "bridge": 10.0,
                "safety": 5.0,
                "watch_next": 0.0,
                "show_close": 2.0,
            }
        return {
            "show_open": 2.0,
            "hook": 8.0,
            "signal": 9.0,
            "signal_judgment": 9.0,
            "china_view": 9.0,
            "bridge": 9.0,
            "safety": 5.0,
            "watch_next": 0.0,
            "show_close": 2.0,
        }

    def _build_compact_today_digest(self, posts: list[dict[str, Any]], sources: list[dict[str, Any]], title: str) -> dict[str, Any]:
        labels = [self.topic_label(post) for post in posts]
        label_text = "、".join(labels)
        segments: list[dict[str, Any]] = [
            {
                "kind": "show_open",
                "text": "特朗普每日更新，阿普上线。",
                "source_index": None,
                "duration_seconds": 2.0,
            },
            {
                "kind": "hook",
                "text": f"今天看{len(posts)}个信号：{label_text}。这不是替原帖下结论，而是看特朗普账号怎样同时推动安全、外交和地方政治议题。",
                "source_index": None,
                "duration_seconds": 8.0,
            },
        ]
        for index, post in enumerate(posts, start=1):
            segments.append(
                {
                    "kind": "signal",
                    "text": f"第{index}个信号，{self.topic_label(post)}。{self.compact_fact_line(post)}",
                    "source_index": index - 1,
                    "duration_seconds": 10.0,
                }
            )
            segments.append(
                {
                    "kind": "signal_judgment",
                    "text": self.compact_impact_line(post),
                    "source_index": index - 1,
                    "duration_seconds": 9.0,
                }
            )
        segments.extend(
            [
                {
                    "kind": "bridge",
                    "text": "所以今天的主线很清楚：特朗普不是只发单条消息，而是在把安全、加拿大和地名争议同时拉进公共讨论。以上为公开信息整理，涉及伊朗和霍尔木兹海峡的内容，只能说特朗普如此表述。",
                    "source_index": None,
                    "duration_seconds": 13.0,
                },
                {
                    "kind": "show_close",
                    "text": "Trump Plus。今天这期，把帖子里的事实和说法讲清楚。",
                    "source_index": None,
                    "duration_seconds": 2.0,
                },
            ]
        )
        return {
            "title": title,
            "text": "\n".join(segment["text"] for segment in segments),
            "subtitle_draft": self.subtitles(segments),
            "sources": sources,
            "style_profile": {
                "name": "trump_plus_hot_brief",
                "inspired_by": "high-frequency political news explainer format",
                "structure": ["host_open", "multi_signal_digest", "compact_judgment", "brief_safety", "closing"],
                "fact_safety_valve": True,
                "max_main_points": 5,
            },
            "segments": segments,
        }

    def _build_aug_28_digest(self, posts: list[dict[str, Any]], sources: list[dict[str, Any]]) -> dict[str, Any]:
        title = "特朗普日更｜安大略湖改名争议！委内瑞拉石油协议！挪威国王哀悼！"
        segments: list[dict[str, Any]] = [
            {
                "kind": "show_open",
                "text": "特朗普每日更新，阿普上线。",
                "source_index": None,
                "duration_seconds": 2.0,
            },
            {
                "kind": "hook",
                "text": "昨天这组发帖，主线不是数量，而是三类内容：纽约和加拿大的 Lake America 争议、特朗普声称的委内瑞拉石油协议，以及对挪威国王哈拉尔去世消息的哀悼。",
                "source_index": None,
                "duration_seconds": 12.0,
            },
            {
                "kind": "signal",
                "text": "第一组，安大略湖改名争议。特朗普两次点名纽约州长 Kathy Hochul，说她站在加拿大一边，不愿承认 Lake America 这个说法。",
                "source_index": self._source_index_for(posts, "lake america"),
                "duration_seconds": 14.0,
            },
            {
                "kind": "signal_judgment",
                "text": "这里要讲清楚：原帖不是单纯讨论地图名字，而是把加拿大贸易、纽约州政治、民主党对手和地名争议揉在一起。",
                "source_index": self._source_index_for(posts, "lake america"),
                "duration_seconds": 14.0,
            },
            {
                "kind": "china_view",
                "text": "对中文观众来说，看点在地名背后的情绪包装。Lake Ontario 被他说成 Lake America，是一种很容易传播的政治符号，不等于正式改名已经完成。",
                "source_index": self._source_index_for(posts, "lake america"),
                "duration_seconds": 16.0,
            },
            {
                "kind": "signal",
                "text": "第二组，委内瑞拉石油协议。特朗普在帖文里用非常大的标题说，美国和委内瑞拉达成了所谓史上最大石油协议。",
                "source_index": self._source_index_for(posts, "venezuela"),
                "duration_seconds": 13.0,
            },
            {
                "kind": "signal_judgment",
                "text": "这条必须按原帖口径处理。可以确认的是特朗普发布了这段说法；至于协议规模、储量控制和价格影响，视频里不能替它做事实背书。",
                "source_index": self._source_index_for(posts, "venezuela"),
                "duration_seconds": 16.0,
            },
            {
                "kind": "china_view",
                "text": "它真正适合讲给国内观众的地方，是能源、油价和美国对拉美资源的叙事。数字越夸张，越要把“他说了什么”和“事实已证实什么”分开。",
                "source_index": self._source_index_for(posts, "venezuela"),
                "duration_seconds": 16.0,
            },
            {
                "kind": "signal",
                "text": "第三组，是一条哀悼发帖。特朗普称，对挪威国王哈拉尔去世感到难过，并向挪威王室和挪威民众表达慰问。",
                "source_index": self._source_index_for(posts, "king harald"),
                "duration_seconds": 13.0,
            },
            {
                "kind": "signal_judgment",
                "text": "这类内容不适合硬拗成政治阴谋。它的作用更像外交礼节和人物关系维护，让账号节奏从高冲突话题短暂切到国际哀悼。",
                "source_index": self._source_index_for(posts, "king harald"),
                "duration_seconds": 14.0,
            },
            {
                "kind": "bridge",
                "text": "所以昨天这一期，重点不是让观众自己去查外网文件，而是把英文原帖拆开：一组地名和加拿大，一组能源大说法，一组外交哀悼。",
                "source_index": None,
                "duration_seconds": 14.0,
            },
            {
                "kind": "safety",
                "text": "以上为公开信息整理。协议规模、油价变化和正式改名，都不能超过公开材料下结论。",
                "source_index": None,
                "duration_seconds": 5.0,
            },
            {
                "kind": "show_close",
                "text": "Trump Plus。今天这期，把三条重点讲清楚。",
                "source_index": None,
                "duration_seconds": 2.0,
            },
        ]
        return {
            "title": title,
            "text": "\n".join(segment["text"] for segment in segments),
            "subtitle_draft": self.subtitles(segments),
            "sources": sources,
            "style_profile": {
                "name": "trump_plus_host_digest",
                "inspired_by": "high-frequency political news explainer format",
                "structure": ["host_open", "three_topic_digest", "fact_boundary", "closing"],
                "fact_safety_valve": True,
                "max_main_points": 3,
            },
            "segments": segments,
        }

    def _build_sep_3_digest(self, posts: list[dict[str, Any]], sources: list[dict[str, Any]]) -> dict[str, Any]:
        title = "特朗普日更｜陆军代理部长人事！加拿大经济攻防！伊朗行动弹药争议！"
        segments: list[dict[str, Any]] = [
            {
                "kind": "show_open",
                "text": "特朗普每日更新，阿普上线。",
                "source_index": None,
                "duration_seconds": 2.0,
            },
            {
                "kind": "hook",
                "text": "今天这组发帖，重点看三件事：一是陆军代理部长人事，二是继续点名加拿大总理 Carney，三是围绕伊朗军事行动和弹药储备反击媒体质疑。",
                "source_index": None,
                "duration_seconds": 13.0,
            },
            {
                "kind": "signal",
                "text": "第一条，人事。特朗普宣布，现任陆军土木工程助理部长 Adam Telle 将立即出任陆军代理部长。",
                "source_index": self._source_index_for(posts, "adam telle"),
                "duration_seconds": 11.0,
            },
            {
                "kind": "signal_judgment",
                "text": "这条不是情绪帖，而是行政人事更新。它把军方管理、工程系统和陆军代理岗位放到台前，信息量不花哨，但位置很关键。",
                "source_index": self._source_index_for(posts, "adam telle"),
                "duration_seconds": 14.0,
            },
            {
                "kind": "signal",
                "text": "第二条，加拿大。特朗普再次点名加拿大政客和总理 Carney，说他们把特朗普当成敌人，最后会伤到自己的经济和政治。",
                "source_index": self._source_index_for(posts, "carney"),
                "duration_seconds": 13.0,
            },
            {
                "kind": "signal_judgment",
                "text": "这里的核心不是一句狠话，而是特朗普把加拿大问题从外交摩擦拉到经济压力。对国内观众来说，关键是看他怎样把贸易、政治人物和经济结果连起来讲。",
                "source_index": self._source_index_for(posts, "carney"),
                "duration_seconds": 16.0,
            },
            {
                "kind": "signal",
                "text": "第三组，伊朗行动和弹药争议。特朗普发长文称，美国有大量中高等级弹药，生产和储备都在提高，并反击那些质疑弹药不足的媒体。",
                "source_index": self._source_index_for(posts, "ammunition"),
                "duration_seconds": 15.0,
            },
            {
                "kind": "signal_judgment",
                "text": "这条要分开看：弹药储备是他说法的一部分，媒体攻击也是他说法的一部分。视频能确认的是特朗普这样发帖，不能把所有军事数字都当作独立核验结论。",
                "source_index": self._source_index_for(posts, "ammunition"),
                "duration_seconds": 16.0,
            },
            {
                "kind": "china_view",
                "text": "所以今天的重点不是泛泛说议题控制权，而是把原帖内容讲清楚：人事任命、加拿大经济攻防、伊朗行动弹药争议，各自对应不同事件。",
                "source_index": None,
                "duration_seconds": 14.0,
            },
            {
                "kind": "safety",
                "text": "以上为公开信息整理。战争、弹药和经济强判断，都按特朗普原帖表述处理。",
                "source_index": None,
                "duration_seconds": 5.0,
            },
            {
                "kind": "show_close",
                "text": "Trump Plus。今天这期，把三条重点讲清楚。",
                "source_index": None,
                "duration_seconds": 2.0,
            },
        ]
        return {
            "title": title,
            "text": "\n".join(segment["text"] for segment in segments),
            "subtitle_draft": self.subtitles(segments),
            "sources": sources,
            "style_profile": {
                "name": "trump_plus_host_digest",
                "inspired_by": "high-frequency political news explainer format",
                "structure": ["host_open", "three_topic_digest", "fact_boundary", "closing"],
                "fact_safety_valve": True,
                "max_main_points": 3,
            },
            "segments": segments,
        }

    def _build_sep_9_digest(self, posts: list[dict[str, Any]], sources: list[dict[str, Any]]) -> dict[str, Any]:
        energy_index = self._source_index_for(posts, "phil flynn")
        fbi_index = self._source_index_for(posts, "declassified fbi notes")
        if fbi_index is None:
            fbi_index = self._source_index_for(posts, "flynn interview")
        segments: list[dict[str, Any]] = [
            {
                "kind": "show_open",
                "text": "特朗普每日更新，阿普上线。今天两条值得讲：一条是能源分析师菲尔·弗林的油价文章，一条是迈克尔·弗林和 FBI 记录争议。",
                "source_index": None,
                "duration_seconds": 8.0,
            },
            {
                "kind": "hook",
                "text": "表面看，这是两次转发；真正要看的，是特朗普把两个老议题重新摆上桌：能源价格怎么归因，执法机构是否可信。",
                "source_index": None,
                "duration_seconds": 12.0,
            },
            {
                "kind": "signal",
                "text": "第一条，能源。特朗普转发菲尔·弗林的文章，并称他是重要的油气和能源分析师。帖子本身没有发布新政策，但把油价、能源供应和特朗普的经济叙事放到了一起。",
                "source_index": energy_index,
                "duration_seconds": 15.0,
            },
            {
                "kind": "context",
                "text": "为什么这条不是普通转发？因为汽油价格在美国政治里不是单纯财经数据。它直接连着通胀、开车成本、家庭账单，也连着选民对政府治理能力的体感。",
                "source_index": energy_index,
                "duration_seconds": 16.0,
            },
            {
                "kind": "china_view",
                "text": "所以特朗普放大这类文章，重点不是让观众研究油价曲线，而是把能源问题讲成一个很容易理解的政治问题：谁让成本上升，谁能让供应稳定，谁能把账单压下来。",
                "source_index": energy_index,
                "duration_seconds": 17.0,
            },
            {
                "kind": "signal",
                "text": "第二条，迈克尔·弗林。特朗普转发的标题说，解密 FBI 记录暴露了弗林访谈和官方记录之间的差异。这里要谨慎：能确认的是他转发了这篇报道和这个标题。",
                "source_index": fbi_index,
                "duration_seconds": 15.0,
            },
            {
                "kind": "context",
                "text": "迈克尔·弗林是特朗普第一任期早期的国家安全顾问，后来卷入与 FBI 访谈相关的法律风波。这个名字在美国保守派语境里，长期绑定着通俄调查、执法边界和政治清算感。",
                "source_index": fbi_index,
                "duration_seconds": 19.0,
            },
            {
                "kind": "signal_judgment",
                "text": "所以这条的爆点不在标题有多长，而在旧案重新被拿出来。它能服务一条老叙事：不是单个官员出问题，而是调查体系本身曾经被严重质疑。",
                "source_index": fbi_index,
                "duration_seconds": 16.0,
            },
            {
                "kind": "bridge",
                "text": "把两条合起来看，一条讲油价和民生体感，一条讲 FBI 和制度信任。前者负责经济压力，后者负责政治冤案感。它们都不是新法令，却都能重新点燃熟悉议题。",
                "source_index": None,
                "duration_seconds": 17.0,
            },
            {
                "kind": "china_view",
                "text": "对 B 站观众来说，今天重点不是替特朗普站队，而是看懂他的传播方法：短帖只给引子，真正有传播力的是背后的事件记忆。能源价格、FBI 争议、Michael Flynn 这个名字，都是美国观众能迅速识别的政治符号。",
                "source_index": None,
                "duration_seconds": 21.0,
            },
            {
                "kind": "safety",
                "text": "以上为公开信息整理。油价观点和 FBI 差异说法，都按原帖和公开报道标题处理。",
                "source_index": None,
                "duration_seconds": 5.0,
            },
            {
                "kind": "show_close",
                "text": "Trump Plus。今天两条重点讲清楚。",
                "source_index": None,
                "duration_seconds": 2.0,
            },
        ]
        return {
            "title": "特朗普日更｜油价叙事又回来了！FBI记录争议再被翻出！",
            "text": "\n".join(segment["text"] for segment in segments),
            "subtitle_draft": self.subtitles(segments),
            "sources": sources,
            "style_profile": {
                "name": "trump_plus_substantive_daily_digest",
                "inspired_by": "information-dense political explainer format",
                "structure": ["host_open", "post_translation", "event_context", "why_it_matters", "brief_safety", "closing"],
                "fact_safety_valve": True,
                "max_main_points": 2,
            },
            "segments": segments,
        }

    def _build_sep_14_digest(self, posts: list[dict[str, Any]], sources: list[dict[str, Any]]) -> dict[str, Any]:
        white_house_index = self._source_index_for(posts, "white house was in very bad condition")
        if white_house_index is None:
            white_house_index = self._source_index_for(posts, "ballroom at the white house")
        ballroom_index = self._source_index_for(posts, "first interior renderings")
        if ballroom_index is None:
            ballroom_index = self._source_index_for(posts, "spectacular ballroom")
        iran_index = self._source_index_for(posts, "iranians are running out of gas")
        golf_index = self._source_index_for(posts, "shane lowry")

        segments: list[dict[str, Any]] = [
            {
                "kind": "show_open",
                "text": "特朗普每日更新，阿普上线。今天这组真相社交，别只看成白宫装修图：白宫翻修、舞厅效果图、伊朗汽油短缺标题，再加一条高尔夫祝贺，放一起味道就变了。",
                "source_index": None,
                "duration_seconds": 10.0,
            },
            {
                "kind": "hook",
                "text": "这期重点不是喊口号，而是把原帖拆开：哪几句是特朗普自己的说法，哪几张图是工程视觉，哪一条只是他转发的新闻标题。",
                "source_index": None,
                "duration_seconds": 10.0,
            },
            {
                "kind": "signal",
                "text": "第一条，白宫翻修前后对比。特朗普说白宫内外状况曾经很差，甚至用了“dump”这个词；他强调内政部和承包商在翻修，并把前后对比图放出来。",
                "source_index": white_house_index,
                "duration_seconds": 13.0,
            },
            {
                "kind": "context",
                "text": "这不是普通家装分享。白宫这种建筑一旦进入社交媒体，就会同时变成三件事：国家门面、治理能力和总统个人品牌。特朗普把“修好白宫”讲成“拯救伟大建筑”，传播点就在这里。",
                "source_index": white_house_index,
                "duration_seconds": 17.0,
            },
            {
                "kind": "signal",
                "text": "第二条，白宫新舞厅效果图。他又发了室内渲染图，说这个舞厅很贵，但不会让美国纳税人出钱，还说项目低于预算、进度提前。",
                "source_index": ballroom_index,
                "duration_seconds": 12.0,
            },
            {
                "kind": "context",
                "text": "这里最有信息量的是“画面”和“钱”被绑在一起：金色大厅负责制造视觉冲击，不用纳税人资金负责降低争议。至于预算和资金安排，视频里只能按原帖说法处理，不能替它盖章。",
                "source_index": ballroom_index,
                "duration_seconds": 17.0,
            },
            {
                "kind": "signal",
                "text": "第三条，伊朗汽油短缺。特朗普转发的标题是，伊朗人在经济挤压下快没汽油了。这条没有展开长文，所以我们只能确认他放大了这个标题。",
                "source_index": iran_index,
                "duration_seconds": 12.0,
            },
            {
                "kind": "context",
                "text": "为什么值得放进今天？因为伊朗、能源、汽油短缺，这三个词在美国政治里很容易被接到制裁效果和能源安全。它不是白宫工程的一部分，但和“美国在变强、对手在承压”的叙事可以同屏出现。",
                "source_index": iran_index,
                "duration_seconds": 17.0,
            },
            {
                "kind": "signal",
                "text": "最后一条是高尔夫祝贺。特朗普祝贺 Shane Lowry 在爱尔兰特朗普国际高尔夫球场获胜，夸他是冠军和赢家。",
                "source_index": golf_index,
                "duration_seconds": 10.0,
            },
            {
                "kind": "context",
                "text": "这条不需要硬解读成政策。它的作用更像账号调性：在强政治内容之间插入体育和个人场景，让特朗普自己的品牌资产继续露出。",
                "source_index": golf_index,
                "duration_seconds": 12.0,
            },
            {
                "kind": "bridge",
                "text": "所以今天的主线可以这样看：白宫翻修给国家门面，舞厅效果图给视觉冲击，伊朗标题给国际压力，高尔夫祝贺给个人品牌。它们不是同一个事件，但都在帮特朗普账号维持一个画面：我在修、我在赢、对手在承压。",
                "source_index": None,
                "duration_seconds": 18.0,
            },
            {
                "kind": "safety",
                "text": "以上为公开信息整理。预算、资金和伊朗能源状况，都不能超过原帖和公开标题下结论。",
                "source_index": None,
                "duration_seconds": 5.0,
            },
            {
                "kind": "show_close",
                "text": "Trump Plus。今天这期，把白宫工程和能源标题讲清楚。",
                "source_index": None,
                "duration_seconds": 2.0,
            },
        ]
        return {
            "title": "特朗普日更｜白宫又动了？舞厅效果图！伊朗汽油短缺！",
            "text": "\n".join(segment["text"] for segment in segments),
            "subtitle_draft": self.subtitles(segments),
            "sources": sources,
            "style_profile": {
                "name": "trump_plus_substantive_daily_digest",
                "inspired_by": "information-dense political explainer format",
                "structure": ["host_open", "post_translation", "event_context", "why_it_matters", "source_boundary"],
                "fact_safety_valve": True,
                "max_main_points": 4,
            },
            "segments": segments,
        }

    def _build_sep_8_digest(self, posts: list[dict[str, Any]], sources: list[dict[str, Any]]) -> dict[str, Any]:
        entries: list[dict[str, Any]] = []

        def add_entry(key: str, label: str, fact: str, context: str) -> None:
            source_index = self._source_index_for(posts, key)
            if source_index is None:
                return
            entries.append({"label": label, "fact": fact, "context": context, "source_index": source_index})

        add_entry(
            "world trade center",
            "世贸中心争议",
            "特朗普回应纽约杂志关于九一一后他是否到过世贸中心现场的报道。他说自己不是倒塌当天去，而是之后不久带一批建筑工人去了下曼哈顿，并称附有当年片段。",
            "这条看的是可信度攻防。他补时间、同行者和 Matthew Calamari，是用个人经历反击媒体叙事。",
        )
        add_entry(
            "kaitlan collins",
            "CNN记者争议",
            "特朗普点名 CNN 记者 Kaitlan Collins，称节目讨论是虚构和谎言，并继续攻击 CNN 收视率和可信度。",
            "它出现在共和党大会前一天。效果不是讨论节目细节，而是先削弱对方解释权。",
        )
        add_entry(
            "populist party in germany",
            "德国民粹党和移民",
            "特朗普说，德国的民粹党度过了一个很大的夜晚，并把原因归到德国民众厌倦移民规则和监管。",
            "这不是德国制度分析，而是借欧洲选举情绪，强化他长期讲的边境、移民和秩序主题。",
        )
        add_entry(
            "republican national convention",
            "共和党大会预热",
            "他预告达拉斯 American Airlines Center 的共和党大会很热，场馆售罄，还说舞台会优先留给选情胶着的候选人。",
            "这句话讲党内资源分配：谁更需要曝光，谁更需要把现场人气聚起来。",
        )
        add_entry(
            "multiple award schedules",
            "加拿大政府采购战",
            "特朗普指责加拿大限制美国奶农、汽车和小企业进入市场，并说要让 GSA 和 USTR 把加拿大来源产品移出美国政府采购清单，除非恢复互惠。",
            "政府采购清单不是普通超市货架，而是企业进入联邦采购体系的通道。这里的重点是采购准入和贸易施压。",
        )
        labels = [entry["label"] for entry in entries]
        label_text = "、".join(labels) or "今日真相社交更新"
        title_labels = ["世贸中心争议", "CNN反击", "加拿大采购战"]
        if not any("加拿大" in label for label in labels):
            title_labels = labels[:3] or title_labels
        segments: list[dict[str, Any]] = [
            {
                "kind": "show_open",
                "text": f"特朗普每日更新，阿普上线。今天拆{len(entries)}条真相社交：{label_text}。重点不是念原文，是把原帖、事件和传播意图分开讲。",
                "source_index": None,
                "duration_seconds": 7.0,
            },
        ]
        ordinals = ["第一条", "第二条", "第三条", "第四条", "第五条"]
        for index, entry in enumerate(entries[:5]):
            segments.extend(
                [
                    {
                        "kind": "signal",
                        "text": f"{ordinals[index]}，{entry['label']}。{entry['fact']}",
                        "source_index": entry["source_index"],
                        "duration_seconds": 10.0,
                    },
                    {
                        "kind": "context",
                        "text": entry["context"],
                        "source_index": entry["source_index"],
                        "duration_seconds": 9.0,
                    },
                ]
            )
        segments.extend(
            [
                {
                    "kind": "bridge",
                    "text": "合起来看，五条不是一件事，却是同一套打法：用世贸中心经历自证并反击媒体，用海外移民议题放大秩序感，用大会聚焦党内舞台，再用采购清单压加拿大。以上为公开信息整理，不能只凭社交帖直接下结论。",
                    "source_index": None,
                    "duration_seconds": 16.0,
                },
                {
                    "kind": "show_close",
                    "text": "Trump Plus。今天这期，重点就是把帖子里的事实、说法和事件背景讲清楚。",
                    "source_index": None,
                    "duration_seconds": 2.0,
                },
            ]
        )
        return {
            "title": "特朗普日更｜" + "！".join(title_labels) + "！",
            "text": "\n".join(segment["text"] for segment in segments),
            "subtitle_draft": self.subtitles(segments),
            "sources": sources,
            "style_profile": {
                "name": "trump_plus_substantive_daily_digest",
                "inspired_by": "information-dense political explainer format",
                "structure": ["host_open", "post_translation", "event_context", "why_it_matters", "source_boundary"],
                "fact_safety_valve": True,
                "max_main_points": 5,
            },
            "segments": segments,
        }

    def _build_sep_7_digest(self, posts: list[dict[str, Any]], sources: list[dict[str, Any]]) -> dict[str, Any]:
        entries: list[dict[str, Any]] = []

        def add_entry(key: str, label: str, fact: str, context: str) -> None:
            source_index = self._source_index_for(posts, key)
            if source_index is None:
                return
            entries.append({"label": label, "fact": fact, "context": context, "source_index": source_index})

        add_entry(
            "holy sepulchre",
            "圣墓教堂",
            "特朗普转发标题称，东正教牧首鼓励世界领导人跟随特朗普和万斯，访问耶路撒冷圣墓教堂。",
            "圣墓教堂在基督教传统里连接耶稣受难、安葬和复活叙事。放大这条，是在强化宗教社群、圣地访问和国际领导人形象。",
        )
        add_entry(
            "oil prices will drop",
            "油价和伊朗",
            "特朗普说，如果赢得同伊朗的战争，汽油会降到三美元一加仑，最终低于两美元，并强调伊朗不能有核武器。",
            "这句话不只是油价口号。伊朗牵动能源市场，因为波斯湾和霍尔木兹海峡关系到原油运输预期；战争、核问题、油价被他捆成了一个民生成本故事。",
        )
        add_entry(
            "producer prices",
            "PPI通胀",
            "转发标题说，美国生产者价格出现十四个月来最大降幅，但通胀风险仍偏上。",
            "PPI是生产端价格，接近企业进货、出厂、批发环节，不等于居民马上感受到的CPI。它能支撑“价格压力降温”，但不能省略风险仍在。",
        )
        add_entry(
            "christopher columbus",
            "哥伦布雕像",
            "特朗普说，哥伦布像站在白宫旁边的艾森豪威尔行政办公楼入口，是向意大利裔美国社区致敬。",
            "这不是普通装饰。哥伦布在美国长期是文化争议符号：意大利裔社群把它当移民记忆，反对者则联想到殖民历史。特朗普是在用白宫空间做价值表态。",
        )
        add_entry(
            "bombardier",
            "庞巴迪贸易",
            "特朗普点名加拿大企业庞巴迪，说不要再让它在美国销售，并指责加拿大限制美国银行进入当地市场。",
            "这里比宏观贸易口号更具体：公司、销售、美国买家、银行准入都被点出来。短视频里要讲的是施压对象变清楚了，不是说禁售已经执行。",
        )
        add_entry(
            "labor day",
            "劳工节攻击",
            "特朗普开头是节日问候，后面很快转向攻击左翼、民主党人和通胀责任，把假日内容写成竞选式对比。",
            "它的重点不是祝福，而是节日窗口里的阵营对比：把通胀、胜利叙事和对手标签压进同一条帖。",
        )
        labels = [entry["label"] for entry in entries]
        label_text = "、".join(labels)
        title_labels = labels[:3] if labels else ["今日真相社交更新"]
        title = "特朗普日更｜" + "！".join(title_labels) + "！"
        segments: list[dict[str, Any]] = [
            {
                "kind": "show_open",
                "text": f"特朗普每日更新，阿普上线。今天不做空泛翻译，直接拆{len(entries)}条真相社交更新：{label_text}。我们讲原帖，也讲它为什么能在美国政治里被放大。",
                "source_index": None,
                "duration_seconds": 8.0,
            },
        ]
        ordinals = ["第一条", "第二条", "第三条", "第四条", "第五条"]
        for index, entry in enumerate(entries[:5]):
            segments.extend(
                [
                    {
                        "kind": "signal",
                        "text": f"{ordinals[index]}，{entry['label']}。{entry['fact']}",
                        "source_index": entry["source_index"],
                        "duration_seconds": 9.0,
                    },
                    {
                        "kind": "context",
                        "text": entry["context"],
                        "source_index": entry["source_index"],
                        "duration_seconds": 14.0,
                    },
                ]
            )
        bridge_parts = []
        if any("圣墓" in label for label in labels):
            bridge_parts.append("宗教给价值感")
        has_oil = "油价和伊朗" in labels
        has_ppi = "PPI通胀" in labels
        if has_oil and has_ppi:
            bridge_parts.append("油价和PPI给经济感")
        elif has_oil:
            bridge_parts.append("油价给能源和民生成本感")
        elif has_ppi:
            bridge_parts.append("PPI给通胀数据感")
        if any("哥伦布" in label for label in labels):
            bridge_parts.append("哥伦布给文化符号")
        if any("庞巴迪" in label for label in labels):
            bridge_parts.append("庞巴迪给贸易对手")
        if any("劳工节" in label for label in labels):
            bridge_parts.append("劳工节给阵营冲突")
        bridge_text = "，".join(bridge_parts) or "每条帖都在放大一个可识别议题"
        segments.extend(
            [
                {
                    "kind": "bridge",
                    "text": f"合起来看，今天不是一个单一政策新闻，而是一套传播组合：{bridge_text}。特朗普把不同议题都讲成一句话：美国利益要被保护。以上为公开信息整理，不能把社交帖当成已经发生的结果。",
                    "source_index": None,
                    "duration_seconds": 16.0,
                },
                {
                    "kind": "show_close",
                    "text": "Trump Plus。今天这期，重点就是把帖子里真正有信息量的地方讲明白。",
                    "source_index": None,
                    "duration_seconds": 2.0,
                },
            ]
        )
        return {
            "title": title,
            "text": "\n".join(segment["text"] for segment in segments),
            "subtitle_draft": self.subtitles(segments),
            "sources": sources,
            "style_profile": {
                "name": "trump_plus_substantive_daily_digest",
                "inspired_by": "information-dense political explainer format",
                "structure": ["host_open", "post_translation", "event_context", "why_it_matters", "source_boundary"],
                "fact_safety_valve": True,
                "max_main_points": 6,
            },
            "segments": segments,
        }

    def compact_fact_line(self, post: dict[str, Any]) -> str:
        text = self._display_text(post).lower()
        if "strait of hormuz" in text or ("mines" in text and "iran" in text):
            return "特朗普称美国海军已经清除霍尔木兹海峡国际水域内的水雷，并警告伊朗不要放置新水雷。"
        if "canadians speaking french" in text or "french canadians" in text:
            return "他否认会干涉加拿大人说法语，并把这场争议指向加拿大总理和魁北克政治。"
        if "islamic republic of iran" in text:
            return "他用强烈措辞谈到伊朗军队、抗议者和人道危机。这里必须按“特朗普指称”处理。"
        if "lake ontario" in text or "lake america" in text:
            return "他表示美国正认真考虑把 Lake Ontario 改名为 Lake America。"
        return self.fact_line(post)

    def compact_impact_line(self, post: dict[str, Any]) -> str:
        text = self._display_text(post).lower()
        if "strait of hormuz" in text or ("mines" in text and "iran" in text):
            return "看点是能源航道、安全威慑和伊朗议题被压进一条短帖，但它不能替代完整军事通报。"
        if "canadians speaking french" in text or "french canadians" in text:
            return "看点是加拿大议题从贸易摩擦外溢到语言、身份和地区政治，传播爆点比政策细节更强。"
        if "islamic republic of iran" in text:
            return "看点是伊朗重新进入美国政治信息流，但目前公开信息只能说明特朗普在发声，不能说明指控已被证实。"
        if "lake ontario" in text or "lake america" in text:
            return "看点是一个地名被包装成国家姿态和贸易情绪。它有传播性，但正式结果要等文件。"
        return self.analysis_line(1, post)

    def hook_line(self, hook_prefix: str, labels: list[str], posts: list[dict[str, Any]]) -> str:
        label_text = "、".join(labels[:4]) or "公开发帖"
        if len(posts) == 1:
            if self._is_bessent_iran_post(posts[0]):
                return (
                    "今天重点解释特朗普转发的这篇文章：题目叫《特朗普让贝森特对伊朗出手》。"
                    "这不是普通财经访谈，而是把财政制裁、伊朗经济压力和能源交易放到同一条线里。"
                )
            if self._is_golf_video_post(posts[0]):
                return (
                    "今天特朗普的更新很轻，但也有信息量：他发了一条高尔夫视频，配文夸球员打得好，"
                    "又说自己几乎没时间打球。今天这期不硬凑大新闻，只把原帖、视频画面和账号节奏讲清楚。"
                )
            variants = [
                f"今天只抓一条值得看的更新：{label_text}。先解释原帖内容，再讲它关联的事件背景。",
                f"今天不拼发帖数量，重点看{label_text}。原帖很短，但配图信息不少，不能只念标题。",
                f"今天的 Truth Social 更新先看{label_text}。不放大原帖，也不替报道补结论，只把能看懂的内容讲清楚。",
            ]
            return self._pick_variant(variants, "single_hook", posts)
        if self._is_today_canada_digest(posts):
            count_label = f"{len(posts)}个信号"
            return (
                f"今天不按发帖顺序念，先抓{count_label}：{label_text}。"
                "重点不是替任何一条下结论，而是看特朗普账号怎样同时推外交、安全和地方政治。"
            )
        variants = [
            f"今天先看{hook_prefix}信号：{label_text}。重点不是照搬原帖，而是看特朗普阵营把哪些议题重新推到台前。",
            f"今天这期不按发帖顺序念。先抓{hook_prefix}信号：{label_text}，看它们分别在推人物、场景和公共叙事。",
            f"今天的 Truth Social 更新，先别急着看热闹。{label_text}这几条信号放在一起，更像一次轻量级议题测试。",
            f"今天开场直接看重点信号：{label_text}。它们不一定都是大新闻，但都适合观察特朗普阵营怎么包装日常更新。",
        ]
        return self._pick_variant(variants, "hook", posts)

    def signal_line(self, index: int, post: dict[str, Any], signal_count: int) -> str:
        label = self.topic_label(post)
        fact = self.fact_line(post)
        if signal_count <= 1:
            return f"先看这条，{label}。{fact}"
        variants = [
            f"第一条先落在{label}。{fact}",
            f"第二个画面换到{label}。{fact}",
            f"第三个信号像传播素材：{label}。{fact}",
            f"再看一个信号，{label}。{fact}",
        ]
        return variants[(index - 1) % len(variants)]

    def china_view_line(self, index: int, post: dict[str, Any]) -> str:
        if self._is_bessent_iran_post(post):
            return (
                "放到中文观众的视角，这条最容易被误读成普通人事新闻。"
                "其实它讲的是用金融制裁和能源出口压力逼伊朗让步，核心不是贝森特个人，而是财政部这套工具。"
            )
        label = self.topic_label(post)
        implication = self.implication_label(post)
        category = self.viewer_category(post)
        variants = [
            f"放到中文观众的视角，这条不是看口号，而是看{category}怎么影响原帖叙事。重点是：{implication}。",
            f"对国内观众来说，{label}的看点不在一句原帖，而在它背后的{category}。这类话题容易被二次传播，但不能直接当成结果。",
            f"如果按 B 站观众的阅读习惯，这里最好抓一个问题：{category}和特朗普原帖到底是什么关系，哪些只是评论，哪些是已经公开的发帖内容。",
            f"这条适合中文解说多补一句背景：{category}不是孤立事件，但不能把转发本身说成结果已经发生。",
        ]
        return variants[(index - 1) % len(variants)]

    def analysis_line(self, index: int, post: dict[str, Any]) -> str:
        core = self.impact_line(post)
        core = re.sub(r"^影响是", "", core).strip()
        variants = [
            f"看点在这里：{core}",
            f"真正要留意的是，{core}",
            f"放到传播层面看，{core}",
            f"这条的后劲不在原文，而在于{core}",
        ]
        return variants[(index - 1) % len(variants)]

    def title(self, posts: list[dict[str, Any]]) -> str:
        if self._is_sep_3_digest(posts):
            return "特朗普日更｜陆军代理部长人事！加拿大经济攻防！伊朗行动弹药争议！"
        if self._is_aug_28_digest(posts):
            return "特朗普日更｜安大略湖改名争议！委内瑞拉石油协议！挪威国王哀悼！"
        if len(posts) == 1 and self._is_golf_video_post(posts[0]):
            return "特朗普日更｜今天只发高尔夫！"
        if self._is_today_canada_digest(posts):
            labels = [self.topic_label(post) for post in posts[:3]]
            return "特朗普日更｜" + "！".join(labels) + "！"
        labels = [self.topic_label(post) for post in posts[:3]]
        if labels:
            return "特朗普日更｜" + "！".join(labels) + "！"
        return "特朗普日更｜今日 Truth Social 更新！"

    def topic_label(self, post: dict[str, Any]) -> str:
        text = self._display_text(post)
        lowered = text.lower()
        if self._is_bessent_iran_text(lowered):
            return "贝森特对伊朗施压"
        if self._is_golf_video_text(lowered):
            return "高尔夫视频帖"
        if "adam telle" in lowered or ("acting secretary of the army" in lowered and "civil works" in lowered):
            return "陆军代理部长人事"
        if "prime minister carney" in lowered or ("canadian politicians" in lowered and "economy" in lowered):
            return "加拿大经济攻防"
        if "ammunition" in lowered and ("military operation in iran" in lowered or "iran" in lowered):
            return "伊朗行动弹药争议"
        if "media outlets" in lowered and "ammunition" in lowered:
            return "媒体与弹药争议"
        if "strait of hormuz" in lowered or "mines" in lowered and "iran" in lowered:
            return "霍尔木兹海峡安全警告"
        if "canadians speaking french" in lowered or "french canadians" in lowered:
            return "加拿大法语争议升温"
        if "lake ontario" in lowered or "lake america" in lowered:
            return "安大略湖改名争议"
        if "venezuela" in lowered and ("oil deal" in lowered or "oil reserves" in lowered or "barrels" in lowered):
            return "委内瑞拉石油协议"
        if "king harald" in lowered or ("norway" in lowered and "passing" in lowered):
            return "挪威国王哀悼"
        if "islamic republic of iran" in lowered:
            return "伊朗安全表态"
        if "darline graham" in lowered or ("south carolina" in lowered and "senate" in lowered):
            return "南卡参议院背书"
        if "mike mazzei" in lowered or ("oklahoma" in lowered and "governor" in lowered):
            return "俄克拉荷马州长背书"
        if "campus free speech hits" in lowered or "free speech hits 20-year high" in lowered:
            return "美国高校言论政策报告"
        if "mcmahon asks us colleges" in lowered or "pledge campus reforms" in lowered:
            return "美高校改革承诺书"
        if "phil flynn" in lowered or ("words of wisdom" in lowered and "energy analyst" in lowered):
            return "油价与能源文章"
        if "declassified fbi notes" in lowered or ("flynn interview" in lowered and "official fbi records" in lowered):
            return "Flynn与FBI记录争议"
        if "white house was in very bad condition" in lowered or ("dump" in lowered and "white house" in lowered):
            return "白宫翻修前后对比"
        if "first interior renderings" in lowered or "ballroom at the white house" in lowered or "spectacular ballroom" in lowered:
            return "白宫舞厅效果图"
        if "iranians are running out of gas" in lowered or "economic squeeze takes hold" in lowered:
            return "伊朗汽油短缺标题"
        if "shane lowry" in lowered:
            return "高尔夫夺冠祝贺"
        if "scott bessent" in lowered or "joe kernen" in lowered:
            return "贝森特接受财经专访"
        if "justin gaethje" in lowered or "ufc world championship" in lowered:
            return "UFC冠军亮相白宫"
        if "freedom 250" in lowered or "pyrotecnico" in lowered or "fireworks" in lowered:
            return "白宫烟花庆典"
        if "crowd at 7:05" in lowered or "422,000" in lowered or "150,000" in lowered:
            return "白宫活动人潮"
        if "fred c. trump" in lowered:
            return "特朗普父亲旧照"
        if "john g. trump" in lowered or "of mit" in lowered:
            return "特朗普家族MIT人物"
        if "father, grandparents" in lowered or "uncle, and aunt" in lowered:
            return "特朗普家族旧照"
        if "birthright citizenship" in lowered:
            return "出生公民权争议"
        if "political spending" in lowered:
            return "政治资金规则变化"
        if "women’s sports" in lowered or "women's sports" in lowered:
            return "体育性别议题"
        if "sentencing commission" in lowered:
            return "量刑委员会人事"
        if "generic drug" in lowered or "generic pharmaceutical" in lowered or "pharmaceutical production" in lowered:
            return "仿制药关税加码"
        if "gun-control law" in lowered or "gun violence" in lowered:
            return "枪支法规类比"
        if "campaign-finance" in lowered or "official corruption" in lowered:
            return "竞选资金类比"
        if "environmental law" in lowered or "prevent pollution" in lowered:
            return "环保法规类比"
        if "civil-rights laws" in lowered or "racially motivated violence" in lowered:
            return "民权法规类比"
        if "does not understand why republicans want laws" in lowered or "laws that are already there" in lowered:
            return "Warren原声片段"
        if "proof of citizenship" in lowered or "supreme court precedent" in lowered:
            return "身份验证执法难题"
        if "mere existence of a law" in lowered or "additional laws are never necessary" in lowered:
            return "已有法律不等于够用"
        if (
            "noncitizen voting" in lowered
            or "elizabeth warren" in lowered
            or "proof of citizenship" in lowered
            or ("save america act" in lowered and "noncitizen" in lowered)
        ):
            return "非公民投票执法争议"
        if "save america act" in lowered or "budget bill" in lowered or "mike johnson" in lowered:
            return "预算法案继续施压"
        if "alexander kolodin" in lowered or ("secretary of state" in lowered and "arizona" in lowered):
            return "亚利桑那州务卿背书"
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
        if "james m. mcdonald" in lowered or "southern district of new york" in lowered:
            return "纽约南区检察官人选"
        if "freedom 250" in lowered or "peace through strength" in lowered or "war.gov" in lowered:
            return "白宫活动与征兵广告"
        if "re-gilding" in lowered or "gilders" in lowered or "arts of war" in lowered:
            return "战争艺术雕塑重镀金"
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
        if lowered.startswith("happy birthday") and len(lowered) < 120:
            return "生日祝福"
        if "paraguay" in lowered or "team usa" in lowered:
            return "美国队赢球发声"
        if "fifa" in lowered or "world cup" in lowered:
            return "FIFA热度被放大"
        if "communism" in lowered:
            return "意识形态表态加码"
        if "national security facility" in lowered or "ballroom" in lowered:
            return "白宫工程继续推进"
        if "janeese lewis george" in lowered or "mayor of washington" in lowered or "washington, d.c." in lowered:
            return "华盛顿市政攻防"
        if "nato is stronger" in lowered or "nato" in lowered:
            return "北约安全叙事"
        if "toyota is moving from mexico" in lowered or "tariffs at work" in lowered:
            return "关税与制造业回流"
        if "american exceptionalism" in lowered or "manifest destiny" in lowered:
            return "美国250周年演讲"
        if "greatest show on earth" in lowered or "defying the odds" in lowered:
            return "国庆庆典传播"
        if "mount rushmore" in lowered or "250th birthday bash" in lowered:
            return "拉什莫尔庆典"
        if "military has never been stronger" in lowered or "no other nation can compete" in lowered:
            return "军事力量表态"
        if "zelenskyy" in lowered or "zelensky" in lowered or "news conference" in lowered:
            return "泽连斯基记者会"
        if "air force one" in lowered or "mildenhall" in lowered or "air force base" in lowered:
            return "新空军一号亮相"
        if "middle district of florida" in lowered or "judge" in lowered:
            return "佛州法官裁定"
        if "data centers" in lowered or "data center" in lowered:
            return "数据中心政策争议"
        if "lindsey graham" in lowered:
            return "Graham关系修复"
        if "daylight savings time" in lowered or "daylight saving time" in lowered:
            return "夏令时法案推进"
        if "orthodox patriarch" in lowered or "holy sepulchre" in lowered:
            return "圣墓教堂访问报道"
        if "oil prices will drop" in lowered or ("three dollars a gallon" in lowered and "iran" in lowered):
            return "油价与伊朗战争说法"
        if "us producer prices" in lowered or "producer prices post largest drop" in lowered:
            return "美国生产者价格下降"
        if "christopher columbus" in lowered or "eisenhower executive office building" in lowered:
            return "哥伦布雕像白宫入口"
        if "bombardier" in lowered or "selling bombardier" in lowered:
            return "庞巴迪与加拿大贸易"
        if "happy labor day" in lowered or "labor day to all" in lowered:
            return "劳工节政治攻击"
        if "men and women of ice" in lowered or "traffic stop" in lowered:
            return "ICE执法工具表态"
        if "dumocrat caused inflation" in lowered or "inflation is way down" in lowered:
            return "通胀叙事更新"
        if "bet big on trump" in lowered or "governor's mansion" in lowered:
            return "佛州州长接班信号"
        if "byron donalds" in lowered or "desantis era" in lowered or "donor politics" in lowered:
            return "特朗普背书机器运转"
        if "mike lindell" in lowered:
            return "明州州长背书"
        if "michael alfonso" in lowered or "wisconsin’s 7th" in lowered or "wisconsin's 7th" in lowered:
            return "威州众议员背书"
        if "amy klobuchar" in lowered:
            return "明州政治攻防"
        if "second public archive item" in lowered or "public archive source material" in lowered:
            return "公开来源补充"
        if "public archive item" in lowered or "public source coverage" in lowered:
            return "公开来源测试"
        topic = str(post.get("topic") or "").strip()
        if topic and topic.lower() not in {"source-reviewed public item", "real truth social low risk updates"}:
            return self._clean_topic(topic)
        summary = text.strip()
        return self._trim_display(summary, 18) or "公开发帖"

    def fact_line(self, post: dict[str, Any]) -> str:
        text = self._display_text(post).lower()
        if self._is_bessent_iran_text(text):
            return (
                "特朗普转发的原图标题是“Trump Unleashes Scott Bessent on Iran”。"
                "文章副标题说，财政部长正在通过经济压力对伊朗政权施压，并称这种压力出现效果。"
            )
        if self._is_golf_video_text(text):
            return (
                "特朗普今天发了一条高尔夫相关视频，配文大意是：这位球员打得很棒，"
                "可惜自己几乎没有时间打球。这里能确认的是公开视频和这句轻量配文。"
            )
        if "adam telle" in text or ("acting secretary of the army" in text and "civil works" in text):
            return "特朗普宣布，现任陆军土木工程助理部长 Adam Telle 将立即出任陆军代理部长。"
        if "prime minister carney" in text or ("canadian politicians" in text and "economy" in text):
            return "特朗普点名加拿大政客和总理 Carney，称他们把特朗普当成敌人会伤到加拿大经济和政治。"
        if "ammunition" in text and ("military operation in iran" in text or "iran" in text):
            return "特朗普围绕伊朗军事行动和弹药储备发声，称美国有大量中高等级弹药，并反击关于弹药不足的媒体质疑。"
        if "media outlets" in text and "ammunition" in text:
            return "特朗普把关于弹药不足的媒体质疑称为错误，并用强烈措辞反击相关报道。"
        if "strait of hormuz" in text or ("mines" in text and "iran" in text):
            return (
                "特朗普发文称，美国海军告知他，霍尔木兹海峡国际水域内的水雷已经被清除，并警告伊朗不要放置新的水雷。"
                "这里必须按原帖处理：可以确认的是他发布了这段说法，现场细节仍要等待军方或航运安全渠道的公开核验。"
            )
        if "canadians speaking french" in text or "french canadians" in text:
            return (
                "特朗普发文否认自己会干涉加拿大人说法语，并把矛头指向加拿大总理和魁北克政治。"
                "这里能确认的是他公开回应了这场说法争议，具体政治效果还要看加拿大方面后续回应。"
            )
        if "lake ontario" in text or "lake america" in text:
            return (
                "特朗普点名纽约州长 Kathy Hochul，并把加拿大贸易争议、纽约州政治和 Lake America 这个地名说法放在同一段话里。"
                "目前这更像强烈政治表达，不能直接理解成已经完成正式改名。"
            )
        if "venezuela" in text and ("oil deal" in text or "oil reserves" in text or "barrels" in text):
            return (
                "特朗普发帖声称，美国与委内瑞拉达成所谓史上最大石油协议，并提到 Marco Rubio、Pete Hegseth、Delcy Rodriguez 和六百五十亿桶储量。"
                "这里能确认的是他发布了这段说法，不能把协议规模和油价影响直接当作已证实事实。"
            )
        if "king harald" in text or ("norway" in text and "passing" in text):
            return "特朗普发布哀悼帖，称对挪威国王哈拉尔去世感到难过，并向挪威王室和挪威民众表达慰问。"
        if "islamic republic of iran" in text:
            return (
                "他把伊朗问题重新推到台前，帖文中使用了非常强烈的指控性表述。"
                "这一段必须加安全阀：视频里只能说特朗普指称，不能把未经独立核验的内容说成事实结论。"
            )
        if "darline graham" in text or ("south carolina" in text and "senate" in text):
            return (
                "他发布南卡参议院特别选举相关背书，把 Oval Office 会面、Lindsey Graham 的家族关系和候选人形象连在一起。"
                "这里我们只看背书动作和传播包装，不复述任何投票号召。"
            )
        if "mike mazzei" in text or ("oklahoma" in text and "governor" in text):
            return (
                "他还发布俄克拉荷马州长选举相关背书，并把地方产业项目、州内共和党竞争和国家安全叙事放在同一段长文里。"
                "涉及对对手的攻击性说法不作为事实采用，只作为原帖语气的一部分处理。"
            )
        if "complex being built on the grounds of the white house" in text or "ballroom" in text or "zero dollars of taxpayer money" in text:
            return (
                "特朗普这条发帖聚焦白宫场地上的新 Complex 和 Ballroom 工程。他在原帖里强调三点：工程进展很快，和国家安全有关，"
                "并称项目低于预算、进度提前、不会使用纳税人资金。这里能确认的是他公开释放了这套说法，具体预算和资金安排仍要看后续文件。"
            )
        if "bet big on trump" in text or "governor's mansion" in text:
            return (
                "特朗普转发了一组四页文章截图，标题把 Byron Donalds、特朗普背书和佛州州长宝座放在同一个叙事里。"
                "能确认的是这组截图被公开转发，文章里的选情判断仍要回到原报道和后续竞选文件。"
            )
        if "byron donalds" in text or "desantis era" in text or "donor politics" in text:
            return (
                "第二组截图继续围绕 Byron Donalds 展开，画面里出现集会、筹款和 DeSantis 之后的佛州共和党路线。"
                "它不是官方任命，也不是选举结果，而是特朗普阵营正在放大的竞选素材。"
            )
        if "campus free speech hits" in text or "free speech hits 20-year high" in text:
            return "特朗普转发了《华盛顿时报》一篇报道的四页原始图片，标题称美国高校言论自由评分达到二十年来高点。这里能直接确认的是他完整分享了这组报道截图，标题中的统计口径和因果解释仍要回到报告原文核对。"
        if "mcmahon asks us colleges" in text or "pledge campus reforms" in text:
            return "特朗普转发了彭博社一篇四页报道，内容围绕教育部长琳达·麦克马洪要求美国高校在二〇二六年底前承诺推进校园改革。原始附件保留了报道的连续页面，但学校是否接受、承诺书具体条款是什么，仍需看正式文件。"
        if "phil flynn" in text or ("words of wisdom" in text and "energy analyst" in text):
            return "特朗普转发能源分析师 Phil Flynn 的文章，并称这篇内容值得看。原帖没有发布新政策，但把油价、能源供应和经济叙事放到同一画面。"
        if "declassified fbi notes" in text or ("flynn interview" in text and "official fbi records" in text):
            return "特朗普转发报道称，解密 FBI 记录和 Flynn 访谈之间存在差异。视频能确认的是这次转发和报道标题，不能把标题扩写成已经定案的新事实。"
        if "white house was in very bad condition" in text or ("dump" in text and "white house" in text):
            return "特朗普发布白宫翻修前后对比图，称白宫内外曾经状况很差，并强调内政部和承包商正在修复。"
        if "first interior renderings" in text or "ballroom at the white house" in text or "spectacular ballroom" in text:
            return "特朗普发布白宫新舞厅效果图，称项目昂贵但不由纳税人承担，并强调低于预算、提前推进。"
        if "iranians are running out of gas" in text or "economic squeeze takes hold" in text:
            return "特朗普转发标题称，经济挤压下伊朗人正面临汽油短缺。这里能确认的是标题被他放大，不能把细节扩写成独立核验结论。"
        if "shane lowry" in text:
            return "特朗普祝贺 Shane Lowry 在爱尔兰特朗普国际高尔夫球场获胜，并把体育胜利和个人品牌场景放到一起。"
        if "scott bessent" in text or "joe kernen" in text:
            return "特朗普当天分享了一条采访提示：受访者是斯科特·贝森特，提问者是财经节目主持人乔·克南。原帖只确认采访发生，没有给出问答摘要。"
        if "justin gaethje" in text or "ufc world championship" in text:
            return "他发布 UFC 选手 Justin Gaethje 在白宫门前的内容，把体育胜利和白宫场景连在一起。"
        if "second public archive item" in text or "public archive source material" in text:
            return "这条公开归档来源提供了第二个测试素材，用来验证每日流程能处理多来源输入。"
        if "public archive item" in text or "public source coverage" in text:
            return "这条公开归档来源用于测试每日流程，重点是验证来源审核、证据包和视频生成能完整串起来。"
        if "freedom 250" in text or "pyrotecnico" in text or "fireworks" in text:
            return "他祝贺 Freedom 250 和烟花团队，把白宫活动包装成庆典式传播。"
        if "crowd at 7:05" in text or "422,000" in text or "150,000" in text:
            return "他提到天气打断活动后人群回流，重点放在现场组织和执法配合上。"
        if "fred c. trump" in text:
            return "他发布关于父亲 Fred C. Trump 的家族内容，把私人记忆放进公开叙事。"
        if "john g. trump" in text or "of mit" in text:
            return "他发布关于 MIT 亲属 John G. Trump 的内容，继续强化家族历史线索。"
        if "father, grandparents" in text or "uncle, and aunt" in text:
            return "他发布家族成员相关内容，把日常回忆转成个人品牌素材。"
        if "birthright citizenship" in text:
            return "他转发关于出生公民权诉讼路径的报道，把话题继续放在司法和行政边界上。"
        if "political spending" in text:
            return "他把最高法院相关裁定称为共和党和第一修正案的胜利。"
        if "women’s sports" in text or "women's sports" in text:
            return "他把最高法院相关消息包装成体育性别议题上的政治胜利。"
        if "sentencing commission" in text:
            return "他宣布量刑委员会相关人事提名，把司法系统人事继续推到台前。"
        if "generic drug" in text or "generic pharmaceutical" in text or "pharmaceutical production" in text:
            return "他提出仿制药进口关税安排，同时把目标指向推动药品生产回流美国。"
        if "gun-control law" in text or "gun violence" in text:
            return "Mike Lee 把 Warren 的逻辑套到枪支法规上，反问既然枪支暴力本身违法，是否就不需要额外枪支法规。"
        if "campaign-finance" in text or "official corruption" in text:
            return "他又把同样逻辑套到竞选资金规则上，讨论已有贿赂法律和额外监管之间的关系。"
        if "environmental law" in text or "prevent pollution" in text:
            return "他把类比换到环保法规，强调已有刑责和预防性监管不是同一件事。"
        if "civil-rights laws" in text or "racially motivated violence" in text:
            return "他把类比换到民权法规，用来说明已有一般法律不一定覆盖所有执行场景。"
        if "does not understand why republicans want laws" in text or "laws that are already there" in text:
            return "转发链里还出现一段 Warren 的现场视频，核心句是她不理解为什么还要推动已经存在的法律。"
        if "proof of citizenship" in text or "supreme court precedent" in text:
            return "这条总结把焦点落到身份证明要求、最高法院先例和非公民投票执法难度。"
        if "mere existence of a law" in text or "additional laws are never necessary" in text:
            return "Mike Lee 的核心反问是：法律已经存在，不代表永远不需要补充执行工具。"
        if (
            "noncitizen voting" in text
            or "elizabeth warren" in text
            or "proof of citizenship" in text
            or ("save america act" in text and "noncitizen" in text)
        ):
            return "他转发 Mike Lee 围绕 SAVE America Act 的连发内容，把焦点放到非公民投票、身份证明和选举法执行难题上。"
        if "save america act" in text or "budget bill" in text or "mike johnson" in text:
            return "他感谢众议院共和党人和 Mike Johnson，并继续推动相关内容进入预算法案。"
        if "alexander kolodin" in text or ("secretary of state" in text and "arizona" in text):
            return "他祝贺 Alexander Kolodin 在亚利桑那州务卿竞选中获胜，并预告会用集会继续为其背书。"
        if "afghanistan war" in text and ("venezuela war" in text or "iran military conflict" in text):
            return "他转发不同战争伤亡和时长的对比，把话题拉向军事行动成本。"
        if "president of lebanon" in text or "joseph aoun" in text or "airline carriers" in text:
            return "他提到会允许美国航空公司恢复直飞黎巴嫩，把外交会面转成行政动作。"
        if "blame immigration chaos" in text or ("biden" in text and "harris" in text and "immigration" in text):
            return "他转发移民议题相关标题，把责任再次指向拜登和哈里斯。"
        if "grassley" in text or "blanche" in text or "good ag pick" in text:
            return "他转发围绕司法部人事的阵营表态，把人事选择放进政治攻防。"
        if "prescription drug" in text or "drug costs" in text:
            return "他转发药价政策相关标题，把药费下降包装成政策成果。"
        if "defense industrial base" in text or "defense industrial" in text:
            return "他转发宾州国防工业投资相关内容，把投资、制造和安全叙事连在一起。"
        if "fifa" in text or "world cup" in text:
            return "他把 FIFA 和世界杯数字称为历史级别，并说这是对美国的致意。"
        if "communism" in text:
            return "他把共产主义称为美国面临的重大威胁。"
        if "national security facility" in text or "ballroom" in text:
            return "他转发白宫国家安全设施和 ballroom 工程，并强调按计划推进。"
        if "janeese lewis george" in text or "mayor of washington" in text or "washington, d.c." in text:
            return "他点名华盛顿市长选举相关人物，把话题推向治安和移民。"
        if "nato is stronger" in text or "nato" in text:
            return "他转发北约相关评论，把安全联盟的话题重新放到“共同承担”和美国压力上。"
        if "toyota is moving from mexico" in text or "tariffs at work" in text:
            return "他提到丰田从墨西哥转向美国得州，并把这件事和关税效果连在一起。"
        if "american exceptionalism" in text or "manifest destiny" in text:
            return "他转发围绕美国250周年演讲的内容，把国庆叙事推向美国例外论和国家方向。"
        if "greatest show on earth" in text or "defying the odds" in text:
            return "他转发国庆活动相关评论，把现场庆典包装成政治传播素材。"
        if "mount rushmore" in text or "250th birthday bash" in text:
            return "他转发拉什莫尔山和美国250周年相关内容，继续强化国家象征画面。"
        if "military has never been stronger" in text or "no other nation can compete" in text:
            return "他直接强调美国军事力量，把叙事推向实力、安全和国家机器。"
        if "zelenskyy" in text or "zelensky" in text or "news conference" in text:
            return "他提到与泽连斯基共同举行记者会，并把现场气氛描述为积极。"
        if "air force one" in text or "mildenhall" in text or "air force base" in text:
            return "他提到把新空军一号送到英国 Mildenhall 空军基地，让军人优先参观。"
        if "middle district of florida" in text or "judge" in text:
            return "他转发佛州中区法官相关裁定，把司法进展放进当天快讯。"
        if "data centers" in text or "data center" in text:
            return "他把数据中心、税收和就业放到州际竞争框架里，重点点名纽约政策选择。"
        if "lindsey graham" in text:
            return "他转发 Lindsey Graham 相关报道，把个人关系修复放进白宫政治叙事。"
        if "daylight savings time" in text or "daylight saving time" in text:
            return "他转发众议院通过永久夏令时相关法案的报道，并称这是美国的好消息。"
        if "orthodox patriarch" in text or "holy sepulchre" in text:
            return "他转发宗教媒体报道，内容是东正教牧首鼓励世界领导人访问耶路撒冷圣墓教堂，并提到特朗普和万斯的访问。"
        if "oil prices will drop" in text or ("three dollars a gallon" in text and "iran" in text):
            return "特朗普发帖称，如果美国赢得伊朗战争，油价会快速下跌，并再次强调伊朗不会拥有核武器。这里能确认的是原帖说法，不能直接当成能源价格预测已经兑现。"
        if "us producer prices" in text or "producer prices post largest drop" in text:
            return "他转发经济报道，标题说美国生产者价格出现十四个月来最大降幅，同时提醒通胀风险仍然偏上。"
        if "christopher columbus" in text or "eisenhower executive office building" in text:
            return "他发帖介绍哥伦布雕像位于白宫旁边的艾森豪威尔行政办公楼入口，并称这是向意大利裔美国社区致敬。"
        if "bombardier" in text or "selling bombardier" in text:
            return "特朗普点名加拿大企业庞巴迪，称不应继续在美国销售，并把理由同加拿大限制美国银行联系起来。相关商业后果仍要看企业和监管层面的公开信息。"
        if "world trade center" in text and "september 11th" in text:
            return "特朗普回应关于九一一后自己是否到过世贸中心现场的报道，称自己不是倒塌当天去的，而是在之后不久和建筑工人一起去了下曼哈顿。"
        if "kaitlan collins" in text or "fake news cnn" in text:
            return "特朗普点名 CNN 记者 Kaitlan Collins，称节目讨论是虚构和谎言，并继续攻击 CNN 的收视率和可信度。"
        if "populist party in germany" in text:
            return "特朗普提到德国民粹党取得进展，并把原因归到德国民众厌倦移民规则和监管。这里是他的政治解读，不是对德国选情的独立核验。"
        if "republican national convention" in text and "dallas" in text:
            return "特朗普预告达拉斯共和党大会，并说舞台会优先留给选情胶着的候选人。"
        if "gsa" in text and "multiple award schedules" in text:
            return "特朗普指责加拿大限制美国企业进入政府采购市场，并说要指示 GSA 和 USTR 移除加拿大来源产品，除非加拿大恢复互惠。"
        if "happy labor day" in text or "labor day to all" in text:
            return "他发布劳工节问候，但内容迅速转向攻击左翼、共产主义者和民主党人，并把重点落在自己对胜利和经济表现的叙述上。"
        if "men and women of ice" in text or "traffic stop" in text:
            return "他围绕 ICE 执法和交通拦停发声，把治安叙事继续推到台前。"
        if "dumocrat caused inflation" in text or "inflation is way down" in text:
            return "他把通胀变化包装成经济叙事更新，但具体数据仍要回到公开统计。"
        if "mike lindell" in text:
            return "他公开背书 Mike Lindell 参选明州州长，把州级选举放进当天更新。"
        if "michael alfonso" in text or "wisconsin’s 7th" in text or "wisconsin's 7th" in text:
            return "他公开背书 Michael Alfonso 竞选威州第七选区众议员。"
        if "amy klobuchar" in text:
            return "他围绕明州州长选举和 Amy Klobuchar 发声，把地方政治攻防推高。"
        label = self.topic_label(post)
        return f"原帖重点是{label}，需要把特朗普说了什么和已经公开发生的事分开讲。"

    def impact_line(self, post: dict[str, Any]) -> str:
        text = self._display_text(post).lower()
        if self._is_bessent_iran_text(text):
            return (
                "影响是特朗普把一篇财政制裁文章推到自己的信息流里。文章的重点不是采访花絮，"
                "而是贝森特用“经济生命线”“制裁规避网络”“伊朗里亚尔贬值”这些词，把伊朗问题讲成一场金融压力战。"
            )
        if self._is_golf_video_text(text):
            return (
                "影响是这不是政策公告，而是人物形象素材：政治强攻之外，账号也会用体育、休闲和个人兴趣维持日常存在感。"
                "对今天的视频来说，重点不是拔高，而是说明这条更新为什么轻、轻在哪里。"
            )
        if "adam telle" in text or ("acting secretary of the army" in text and "civil works" in text):
            return "影响是军方管理和工程系统的人事变化被直接放进当天信息流。这类内容不靠情绪取胜，但岗位本身值得讲清楚。"
        if "prime minister carney" in text or ("canadian politicians" in text and "economy" in text):
            return "影响是加拿大议题继续被特朗普讲成经济压力和政治选择问题。它适合解释原帖逻辑，但不能替经济后果提前下结论。"
        if "ammunition" in text and ("military operation in iran" in text or "iran" in text):
            return "影响是战争行动、弹药储备和媒体攻防被压进同一条叙事。军事数字和战场结果必须按原帖说法处理，不能直接当作独立事实。"
        if "media outlets" in text and "ammunition" in text:
            return "影响是媒体质疑被特朗普重新包装成战争叙事的一部分。视频里可以解释冲突点，但不能复述攻击性标签当事实。"
        if "strait of hormuz" in text or ("mines" in text and "iran" in text):
            return "影响是能源航道、安全威慑和伊朗议题被压缩进一条短帖。它的传播冲击很强，但不能把帖文直接等同于完整军事通报。"
        if "canadians speaking french" in text or "french canadians" in text:
            return "影响是加拿大议题从贸易摩擦外溢到身份、语言和地区政治。对中文观众来说，这条的爆点不在一句否认，而在跨境政治摩擦开始变得更有画面感。"
        if "lake ontario" in text or "lake america" in text:
            return "影响是一个地名被包装成国家姿态、贸易情绪和地方选战素材。对短视频来说，重点是解释原帖怎样把几件事扣到同一个符号上。"
        if "venezuela" in text and ("oil deal" in text or "oil reserves" in text or "barrels" in text):
            return "影响是能源、油价和美国对拉美资源的叙事被一起推高。但数字越大，越不能只凭一条帖文替它背书。"
        if "king harald" in text or ("norway" in text and "passing" in text):
            return "影响是账号节奏从强冲突话题切到国际哀悼。这类内容轻判断就够了，不需要额外编出阴谋线。"
        if "islamic republic of iran" in text:
            return "影响是伊朗再次进入美国国内政治的信息流。它会拉高安全议题热度，但目前公开信息只能说明特朗普在发声，不能说明事态已经按他说法被证实。"
        if "darline graham" in text or ("south carolina" in text and "senate" in text):
            return "影响是个人关系、家族记忆和州级选举被合成一个背书信号。它更像组织动作前的传播铺垫，真正要看后续共和党核心人物是否跟进。"
        if "mike mazzei" in text or ("oklahoma" in text and "governor" in text):
            return "影响是地方选战被接到产业、就业和国家安全框架里。它不是单纯替某个人站台，而是在测试特朗普背书能不能继续放大州级议题。"
        if "complex being built on the grounds of the white house" in text or "ballroom" in text or "zero dollars of taxpayer money" in text:
            return (
                "影响是公共工程被包装成三个信号：安全、效率和私人资金。它不是单纯晒施工进度，而是在把白宫空间、华盛顿安全、"
                "预算控制和赞助资金放进同一个叙事框架里。"
            )
        if "bet big on trump" in text or "governor's mansion" in text:
            return "影响是州长选战被提前包装成特朗普背书能力测试。对佛州来说，这是 DeSantis 之后谁来接班的问题；对特朗普阵营来说，这是背书能不能继续转化成州级权力的问题。"
        if "byron donalds" in text or "desantis era" in text or "donor politics" in text:
            return "影响是竞选叙事从一个候选人扩展到整套共和党地方权力网络。它会牵动筹款、保守派媒体标题、州内人物站队，以及特朗普背书在中期前的传播效果。"
        if "campus free speech hits" in text or "free speech hits 20-year high" in text:
            return "影响是高校言论规则被包装成政府治理成果，而且四页报道截图让这条内容天然适合连续画面传播。不过，评分上升、政策变化和特朗普政府之间是否存在直接因果，不能只凭转发标题下结论。"
        if "mcmahon asks us colleges" in text or "pledge campus reforms" in text:
            return "影响是高校改革被放进一份有时间节点的承诺框架，传播上比泛泛批评更具体。真正决定新闻分量的，是高校会不会签署、联邦资金是否与承诺挂钩，以及后续有没有公开文本。"
        if "phil flynn" in text or ("words of wisdom" in text and "energy analyst" in text):
            return "影响是能源价格被重新讲成治理能力问题。对美国观众来说，汽油价格连着通胀、通勤成本和家庭账单，传播门槛低，政治体感强。"
        if "declassified fbi notes" in text or ("flynn interview" in text and "official fbi records" in text):
            return "影响是 Michael Flynn 这个旧案符号重新进入公共讨论。它牵动的不是单个标题，而是通俄调查、FBI 权力边界和特朗普阵营长期讲的制度信任问题。"
        if "scott bessent" in text or "joe kernen" in text:
            return "影响是财政部长的媒体露出被特朗普本人再次放大，传播重点落在“谁代表政府解释经济议题”，而不是任何新政策已经落地。"
        if "justin gaethje" in text or "ufc world championship" in text:
            return "影响是体育人物、白宫空间和胜利叙事被放在同一画面里，传播门槛低，也更容易被二次剪辑。"
        if "freedom 250" in text or "pyrotecnico" in text or "fireworks" in text:
            return "影响是庆典视觉继续服务国家叙事，后续要看官方账号会不会持续补图补视频。"
        if "crowd at 7:05" in text or "422,000" in text or "150,000" in text:
            return "影响是活动组织能力被包装成一个行动信号，但具体人数和效果仍要以公开资料为准。"
        if "fred c. trump" in text or "john g. trump" in text or "father, grandparents" in text:
            return "影响是家族记忆被重新放进公共传播，弱政治、强情绪，适合拉近人物叙事。"
        if "birthright citizenship" in text:
            return "影响是移民议题被重新接上司法叙事，短期看更像是在测试法院、白宫和舆论之间的反应速度。"
        if "political spending" in text:
            return "影响是法律裁定被快速转成阵营传播话题，但目前只能说叙事在升温，不能说后续结果已经确定。"
        if "women’s sports" in text or "women's sports" in text:
            return "影响是文化议题被重新推高，传播会很快，但事实边界仍要看正式文件和后续报道。"
        if "sentencing commission" in text:
            return "影响是司法人事继续成为权力信号，后面要看确认流程和共和党核心人物是否跟进。"
        if "generic drug" in text or "generic pharmaceutical" in text or "pharmaceutical production" in text:
            return "影响是贸易工具被接到药品供应链议题上，后续要看正式文件和企业建厂动作。"
        if "gun-control law" in text or "gun violence" in text:
            return "影响是这组内容开始用横向类比制造传播点，把选举法争议讲成更容易理解的“执法漏洞”问题。"
        if "campaign-finance" in text or "official corruption" in text:
            return "影响是话题从单一选举法案扩展到监管逻辑，容易引发更多政策类比。"
        if "environmental law" in text or "prevent pollution" in text:
            return "影响是类比范围继续扩大，传播重心变成“有法律”和“能执行”之间的差距。"
        if "civil-rights laws" in text or "racially motivated violence" in text:
            return "影响是这组转发把法律执行难题包装得更尖锐，但仍只能说明公开争议升温。"
        if "does not understand why republicans want laws" in text or "laws that are already there" in text:
            return "影响是视频原声给这条线提供了冲突画面，后续传播会更依赖短视频切片。"
        if "proof of citizenship" in text or "supreme court precedent" in text:
            return "影响是法案讨论被接到身份证明和法院先例，事实边界要回到公开判例和法案文本。"
        if "mere existence of a law" in text or "additional laws are never necessary" in text:
            return "影响是这条线从口号转向执行逻辑，后续要看共和党是否继续用同一套说法跟进。"
        if (
            "noncitizen voting" in text
            or "elizabeth warren" in text
            or "proof of citizenship" in text
            or ("save america act" in text and "noncitizen" in text)
        ):
            return "影响是选举安全话题被重新包装成执法漏洞问题，但目前公开信息只能说明争议升温，不能说明法案结果已经确定。"
        if "save america act" in text or "budget bill" in text or "mike johnson" in text:
            return "影响是国会预算流程被包装成阵营推进信号，但实际结果仍要看法案文本和投票。"
        if "alexander kolodin" in text or ("secretary of state" in text and "arizona" in text):
            return "影响是州级选举背书被接入全国叙事，短期看更像基本盘扩散和地方组织测试。"
        if "afghanistan war" in text and ("venezuela war" in text or "iran military conflict" in text):
            return "影响是军事行动被重新放进成本对比框架，安全叙事会更容易被二次传播。"
        if "president of lebanon" in text or "joseph aoun" in text or "airline carriers" in text:
            return "影响是外交会面被转换成具体行政指令，后续要看航线恢复和部门文件。"
        if "blame immigration chaos" in text or ("biden" in text and "harris" in text and "immigration" in text):
            return "影响是移民问题继续被推回责任归因战，短期会拉高阵营攻防。"
        if "grassley" in text or "blanche" in text or "good ag pick" in text:
            return "影响是司法部人事被继续政治化解读，但任命和执行仍要看正式程序。"
        if "prescription drug" in text or "drug costs" in text:
            return "影响是药价议题被转成政策成果展示，后续要看价格数据和官方说明。"
        if "defense industrial base" in text or "defense industrial" in text:
            return "影响是产业投资被接到国家安全框架里，画面和叙事都更适合快讯传播。"
        if "fifa" in text or "world cup" in text:
            return "影响是体育热度被包装成国家形象，传播门槛低，扩散快。"
        if "communism" in text:
            return "影响是意识形态标签重新被推到前台，讨论会更容易围绕这个词展开。"
        if "national security facility" in text or "ballroom" in text:
            return "影响是公共工程被放进实力和秩序叙事，画面更容易二次传播。"
        if "janeese lewis george" in text or "mayor of washington" in text or "washington, d.c." in text:
            return "影响是地方选举被拉进首都治理讨论，焦点转向治安和边境。"
        if "nato is stronger" in text or "nato" in text:
            return "影响是安全议题被转成同盟压力测试，后续要看官方文件和盟友回应。"
        if "toyota is moving from mexico" in text or "tariffs at work" in text:
            return "影响是贸易和制造业回流被包装成政策战果，但仍要看企业公告和后续数据。"
        if "american exceptionalism" in text or "manifest destiny" in text:
            return "影响是国庆演讲被继续二次传播，国家身份叙事会更容易被放大。"
        if "greatest show on earth" in text or "defying the odds" in text:
            return "影响是庆典画面继续服务公共叙事，传播重点不在细节，而在声量和仪式感。"
        if "mount rushmore" in text or "250th birthday bash" in text:
            return "影响是纪念地标被重新放进国家象征叙事，适合短视频快速传播。"
        if "military has never been stronger" in text or "no other nation can compete" in text:
            return "影响是安全与实力被继续加码，但具体效果仍要回到公开政策和军事资料。"
        if "zelenskyy" in text or "zelensky" in text or "news conference" in text:
            return "影响是外交议题被包装成积极信号，但目前公开信息只能说明沟通氛围，不能说明结果已经确定。"
        if "air force one" in text or "mildenhall" in text or "air force base" in text:
            return "影响是军事荣誉、总统专机和海外基地被放进同一画面，安全与国家机器叙事继续加码。"
        if "middle district of florida" in text or "judge" in text:
            return "影响是司法话题继续被推到前台，但具体法律后果仍要看正式文件和后续程序。"
        if "data centers" in text or "data center" in text:
            return "影响是 AI 基建和州际竞争被打包成政策战场，但实际落地还要看企业公告和州政府文件。"
        if "lindsey graham" in text:
            return "影响是阵营内部关系被重新包装成稳定信号，后续要看是否有更多共和党人物跟进。"
        if "daylight savings time" in text or "daylight saving time" in text:
            return "影响是一个生活政策议题被快速转成胜利叙事，后续要看参议院和白宫动作。"
        if "orthodox patriarch" in text or "holy sepulchre" in text:
            return "影响是宗教报道被特朗普放大，重点在圣地访问、领导人形象和宗教社群关注。"
        if "oil prices will drop" in text or ("three dollars a gallon" in text and "iran" in text):
            return "影响是油价、伊朗战争和核问题被合成一个强承诺句。对观众来说，最重要的是分清原帖表态和实际能源走势。"
        if "us producer prices" in text or "producer prices post largest drop" in text:
            return "影响是经济数据被拿来支撑通胀叙事，但标题里同时存在降温和风险两个方向，不能只截取有利的一半。"
        if "christopher columbus" in text or "eisenhower executive office building" in text:
            return "影响是历史人物和族群致敬被做成白宫周边的视觉符号，适合用画面解释，不需要额外拔高成确定政策。"
        if "bombardier" in text or "selling bombardier" in text:
            return "影响是对加拿大的不满被具体落到企业、机场、买家和银行准入上。它是贸易施压语言，不等于禁售已经执行。"
        if "happy labor day" in text or "labor day to all" in text:
            return "影响是节日帖被写成阵营对抗文本，传播冲突强，但视频里只把攻击对象和原帖语气讲清楚。"
        if "men and women of ice" in text or "traffic stop" in text:
            return "影响是安全与执法议题继续加码，但公开信息只能说明表态，不能说明执行结果已经确定。"
        if "dumocrat caused inflation" in text or "inflation is way down" in text:
            return "影响是经济数据被放进竞选式叙事，后续要看官方统计和市场反应。"
        if "mike lindell" in text or "michael alfonso" in text or "wisconsin’s 7th" in text or "wisconsin's 7th" in text:
            return "影响是背书信号继续下沉到州级和国会选区，短期看更像基本盘扩散。"
        if "amy klobuchar" in text:
            return "影响是明州地方选举被纳入全国化叙事，但具体选情仍要看后续民调和候选人动作。"
        return f"影响是这条内容{self.move_label(post)}。视频里只解释原帖内容和关联事件，不替它补未确认结论。"

    def bridge_line(self, signal_count: int, label_text: str) -> str:
        if signal_count >= 3:
            count_label = "四件事" if signal_count >= 4 else "三件事"
            return f"所以这{count_label}不要分开看：{label_text}，共同指向同一条主线，重新抢叙事入口。"
        if signal_count == 1:
            if label_text == "高尔夫视频帖":
                return "所以今天不拼数量，也不硬做政治推断。围绕这条高尔夫视频，重点是把原帖配文、视频附件和账号当天节奏说清楚。"
            return f"所以今天不拼数量。围绕{label_text}，重点是把原帖、配图文章和事件背景拆开讲清楚。"
        return f"所以今天不是拼数量，而是看方向：{label_text}正在把讨论从单条转发，拉回到司法、行政权和公共叙事。"

    def two_signal_context_line(self, posts: list[dict[str, Any]]) -> str:
        text = " ".join(self._display_text(post).lower() for post in posts)
        if "byron donalds" in text or "governor's mansion" in text or "desantis era" in text:
            return (
                "这里给中文观众补一个关键背景：佛州不是普通摇摆州素材，它是特朗普、DeSantis 和共和党州级机器长期交汇的地方。"
                "所以这组转发最值得看的，不是 Donalds 今天说了什么，而是特朗普是否在提前给佛州接班线定调。"
                "如果后续出现更多背书、筹款动作和州内共和党人物跟进，这条线就会从文章转发变成真实选战节奏。"
            )
        return (
            "这里要多看一层：同一天出现的两条公开更新，未必等于两个独立结论。"
            "更稳妥的读法，是把它们当成同一传播主题的两个画面：一边看原帖能确认什么，一边看后续是否有文件、人物和媒体继续跟进。"
        )

    def move_label(self, post: dict[str, Any]) -> str:
        text = self._display_text(post).lower()
        if any(term in text for term in ["appoint", "attorney", "nomination", "检察官"]):
            return "推出关键人事信号"
        if any(term in text for term in ["ad", "watch", "war.gov", "advertisement", "war", "military", "defense"]):
            return "把叙事推向安全与实力"
        if any(term in text for term in ["gun-control law", "gun violence", "campaign-finance", "environmental law", "civil-rights laws"]):
            return "把政策类比做成连续传播素材"
        if any(term in text for term in ["noncitizen voting", "proof of citizenship", "elizabeth warren"]):
            return "把选举安全议题推回执法漏洞"
        if any(term in text for term in ["tariff", "budget bill", "save america act", "pharmaceutical"]):
            return "把政策议题推回行政行动"
        if any(term in text for term in ["photo", "re-gilding", "gilders", "sculptures"]):
            return "用视觉素材强化公共工程叙事"
        if any(term in text for term in ["congratulations", "team usa", "win"]):
            return "借体育话题连接国家情绪"
        return "继续抢占议题节奏"

    def implication_label(self, post: dict[str, Any]) -> str:
        text = self._display_text(post).lower()
        if self._is_bessent_iran_text(text):
            return "特朗普转发的是一篇围绕对伊朗经济施压的文章，重点在财政制裁、能源出口和制裁规避"
        if self._is_golf_video_text(text):
            return "这是一条轻内容，核心是体育视频、个人兴趣和账号日常存在感，不是政策信号"
        if "bet big on trump" in text or "governor's mansion" in text:
            return "Donalds 是否继续得到特朗普阵营资源，以及佛州州长竞选会不会被全国化"
        if "byron donalds" in text or "desantis era" in text or "donor politics" in text:
            return "佛州共和党核心人物、金主和保守派媒体会不会公开跟进"
        if "campus free speech hits" in text or "free speech hits 20-year high" in text:
            return "报道引用的评分数据能否在原始年度报告中复核，以及高校政策变化是否持续"
        if "mcmahon asks us colleges" in text or "pledge campus reforms" in text:
            return "教育部是否公开承诺书全文、哪些高校回应，以及二〇二六年底节点如何执行"
        if "scott bessent" in text or "joe kernen" in text:
            return "完整采访视频或文字实录会不会公开，以及财政部是否同步给出正式口径"
        if "generic drug" in text or "generic pharmaceutical" in text or "pharmaceutical production" in text:
            return "药品供应链和关税安排会不会进入正式文件"
        if "afghanistan war" in text and ("venezuela war" in text or "iran military conflict" in text):
            return "军事成本对比会不会继续被官方账号放大"
        if "president of lebanon" in text or "joseph aoun" in text or "airline carriers" in text:
            return "航线恢复会不会出现部门文件和航空公司动作"
        if any(term in text for term in ["gun-control law", "gun violence", "campaign-finance", "environmental law", "civil-rights laws"]):
            return "这些横向类比会不会继续被剪成短视频传播"
        if (
            "noncitizen voting" in text
            or "elizabeth warren" in text
            or "proof of citizenship" in text
            or ("save america act" in text and "noncitizen" in text)
        ):
            return "SAVE America Act 会不会继续被共和党高层拿来打选举安全牌"
        if "save america act" in text or "budget bill" in text or "mike johnson" in text:
            return "预算文本和众议院共和党表态是否继续跟进"
        if "orthodox patriarch" in text or "holy sepulchre" in text:
            return "宗教报道、圣地访问和领导人形象之间的关系"
        if "oil prices will drop" in text or ("three dollars a gallon" in text and "iran" in text):
            return "原帖如何把油价、战争和核问题放进同一句政治承诺"
        if "us producer prices" in text or "producer prices post largest drop" in text:
            return "生产者价格数据里同时存在价格降温和通胀风险"
        if "christopher columbus" in text or "eisenhower executive office building" in text:
            return "哥伦布雕像、白宫入口和意大利裔社群致敬如何被包装成画面"
        if "bombardier" in text or "selling bombardier" in text:
            return "特朗普如何把加拿大贸易摩擦具体化到庞巴迪和银行准入"
        if "happy labor day" in text or "labor day to all" in text:
            return "节日问候怎样转成阵营攻击和经济叙事"
        if "alexander kolodin" in text or ("secretary of state" in text and "arizona" in text):
            return "亚利桑那地方竞选会不会继续获得全国级资源和集会加持"
        if "blame immigration chaos" in text or ("biden" in text and "harris" in text and "immigration" in text):
            return "移民责任战会不会继续被拉回拜登和哈里斯"
        if "justin gaethje" in text or "ufc world championship" in text:
            return "体育胜利和白宫场景会不会继续被打包传播"
        if "fireworks" in text or "freedom 250" in text:
            return "庆典视觉会不会继续带动官方叙事"
        if "fred c. trump" in text or "john g. trump" in text or "father, grandparents" in text:
            return "家族记忆会不会继续成为人物叙事素材"
        if "birthright citizenship" in text:
            return "出生公民权争议会不会继续被白宫和法院议程带动"
        if "political spending" in text:
            return "政治资金规则会不会继续被包装成阵营胜利"
        if "women’s sports" in text or "women's sports" in text:
            return "体育性别议题会不会继续进入选战式传播"
        if "sentencing commission" in text:
            return "司法人事会不会形成连续提名信号"
        if any(term in text for term in ["media", "photo", "sculptures", "gilders", "re-gilding"]):
            return "视觉叙事能不能带动后续讨论"
        if any(term in text for term in ["court", "attorney", "law", "judicial"]):
            return "司法系统和保守派基本盘如何反应"
        if any(term in text for term in ["war", "military", "strength"]):
            return "安全议题会不会继续升温"
        return "原帖内容、配图来源和关联事件应该分开看"

    def viewer_category(self, post: dict[str, Any]) -> str:
        text = self._display_text(post).lower()
        if self._is_bessent_iran_text(text):
            return "美国对伊朗的财政制裁、能源出口压力和经济战叙事"
        if self._is_golf_video_text(text):
            return "特朗普个人形象、体育场景和社交账号日常运营"
        if "byron donalds" in text or "governor's mansion" in text or "desantis era" in text:
            return "佛州接班、特朗普背书和共和党州级权力重组"
        if "campus free speech hits" in text or "free speech hits 20-year high" in text:
            return "美国高校言论规则、评级方法和教育政策传播"
        if "mcmahon asks us colleges" in text or "pledge campus reforms" in text:
            return "美国高校治理、联邦教育政策和资金条件"
        if "scott bessent" in text or "joe kernen" in text:
            return "美国财政政策与财经媒体传播"
        if "generic drug" in text or "generic pharmaceutical" in text or "pharmaceutical production" in text or "prescription drug" in text:
            return "药价、制造业和供应链叙事"
        if "afghanistan war" in text or "iran military conflict" in text or "defense industrial" in text:
            return "战争成本和国家安全叙事"
        if "president of lebanon" in text or "joseph aoun" in text or "airline carriers" in text or "zelensky" in text:
            return "外交动作和行政执行"
        if any(term in text for term in ["gun-control law", "gun violence", "campaign-finance", "environmental law", "civil-rights laws"]):
            return "美国政策类比和短视频传播逻辑"
        if (
            "noncitizen voting" in text
            or "elizabeth warren" in text
            or "proof of citizenship" in text
            or ("save america act" in text and "noncitizen" in text)
        ):
            return "选举安全、身份验证和国会立法攻防"
        if "save america act" in text or "budget bill" in text or "mike johnson" in text:
            return "国会流程和预算博弈"
        if "orthodox patriarch" in text or "holy sepulchre" in text:
            return "宗教报道和圣地访问传播"
        if "oil prices will drop" in text or ("three dollars a gallon" in text and "iran" in text):
            return "能源价格、伊朗战争和核议题"
        if "us producer prices" in text or "producer prices post largest drop" in text:
            return "美国通胀数据和生产端价格变化"
        if "christopher columbus" in text or "eisenhower executive office building" in text:
            return "历史人物、白宫空间和族群致敬"
        if "bombardier" in text or "selling bombardier" in text:
            return "加拿大贸易摩擦和企业准入"
        if "happy labor day" in text or "labor day to all" in text:
            return "劳工节问候和阵营攻击"
        if "alexander kolodin" in text or ("secretary of state" in text and "arizona" in text):
            return "州级选举背书和基本盘扩散"
        if "immigration" in text or "border" in text:
            return "移民议题和责任归因"
        if any(term in text for term in ["court", "attorney", "judge", "司法", "检察官"]):
            return "司法程序和人事信号"
        return "原帖内容和相关事件"

    def context_line(self, post: dict[str, Any]) -> str:
        text = self._display_text(post).lower()
        if self._is_bessent_iran_text(text):
            return (
                "先看原帖内容：特朗普只写了一句，转发标题是“特朗普让贝森特对伊朗出手”。"
                "配图来自同一篇评论文章，里面提到贝森特宣布“经济出局行动”，目标是切断伊朗政权的经济生命线。"
            )
        if self._is_golf_video_text(text):
            return (
                "这条内容的重点，是它没有提出政策、没有点名对手，也没有给出新的政治动作。"
                "它更像特朗普账号的一次生活化更新：用短视频保留人物温度，同时维持当天信息流不断档。"
            )
        if "complex being built on the grounds of the white house" in text or "ballroom" in text or "zero dollars of taxpayer money" in text:
            return (
                "给中文观众补一层背景：白宫工程类话题在美国政治里从来不只是建筑新闻。它会同时牵动安全、预算、公共空间和总统品牌。"
                "特朗普选择强调“历任总统想要一百五十年”“华盛顿安全”“不用纳税人资金”，就是把工程讲成治理能力展示。"
            )
        if "byron donalds" in text or "governor's mansion" in text or "desantis era" in text:
            return "背景上，这组附件来自同一篇文章的连续页面，不是多个独立爆料。它能证明特朗普在放大 Donalds 与佛州州长选战这条线，但不能证明竞选结果或党内站队已经确定。"
        if "campus free speech hits" in text or "free speech hits 20-year high" in text:
            return "背景上，这四张附件是同一篇报道的连续页面，不是四个独立消息源。报道讨论的是校园言论政策和评级变化；转发行为说明特朗普希望放大这一叙事，但不等于文章里的每个数字都已得到独立复核。"
        if "mcmahon asks us colleges" in text or "pledge campus reforms" in text:
            return "背景上，这四张附件来自同一篇彭博报道，重点是政府试图让高校通过承诺书回应改革要求。它展示了政策施压的方向，却不能替代教育部文件、学校正式回复或具体资金安排。"
        if "scott bessent" in text or "joe kernen" in text:
            return (
                "背景上，美国财政部官网将贝森特列为第七十九任财政部长；乔·克南是 CNBC《Squawk Box》主持人。"
                "正因为两人的身份都清楚，更不能从一句采访预告直接推导利率、关税或市场结论。"
            )
        return f"这类内容不能直接当成结果，只能说明一个方向：{self.implication_label(post)}，正在被重新放进公共讨论。"

    def background_line(self, post: dict[str, Any]) -> str:
        text = self._display_text(post).lower()
        if self._is_bessent_iran_text(text):
            return (
                "这件事相关的事件背景是美国对伊朗的制裁压力。文章把几件事放在一起讲："
                "伊朗能源出口、金融交易通道、对华贸易，以及伊朗货币承压。"
                "这些内容属于文章叙述，不等于特朗普当天发布了新的军事命令。"
            )
        if self._is_golf_video_text(text):
            return (
                "为什么也值得整理？因为日更栏目不只记录大冲突，也要记录账号当天到底发了什么。"
                "如果一天里最明确、可核验的内容就是这条高尔夫视频，那就应该如实呈现：它是轻内容，不是重大政策。"
            )
        if "complex being built on the grounds of the white house" in text or "ballroom" in text or "zero dollars of taxpayer money" in text:
            return (
                "为什么今天这条值得单独做？因为它有一个很典型的特朗普传播结构：先给一个宏大场景，再给一个执行进度，最后补一个成本叙事。"
                "宏大场景是白宫和华盛顿安全，执行进度是低于预算、提前推进，成本叙事是不用纳税人资金。"
                "不过这里必须保留边界：这些都是原帖说法，最终仍要看公开预算、捐赠记录、工程文件和法院或监管层面的后续材料。"
            )
        if "campus free speech hits" in text or "free speech hits 20-year high" in text:
            return (
                "为什么值得关注？因为这不是一张孤立标题图，而是一组按页连续发布的文章原图。画面里既有报道标题，也有统计数字、学校案例和不同立场的回应。对中文观众来说，最容易踩的坑是把“评分创二十年新高”直接翻成“校园言论问题已经解决”。更稳妥的读法是把问题拆成三层：评级机构怎样打分，学校规则是否真的调整，行政部门能否证明这些变化由其政策推动。只有三层证据能对上，这条转发才从政治宣传变成可核验的政策成果。"
            )
        if "mcmahon asks us colleges" in text or "pledge campus reforms" in text:
            return (
                "为什么值得关注？因为承诺书这种工具处在行政命令和公开倡议之间：它可以先制造明确期限和政治压力，再把高校是否响应变成后续新闻。四页原图提供了学校代表、白宫官员和改革方向等线索，但报道中的讨论不等于已经签署的政策文本。判断它有没有实质影响，需要把三件事分开看：教育部最终提出什么条款，学校是否公开接受，以及联邦资金或监管措施会不会真的与承诺挂钩。"
            )
        return (
            "为什么值得关注？单条社交媒体内容往往只负责设置议题，真正的政策含义要看原始文件、执行机构和利益相关方是否随后行动。"
            "因此这一段只补足理解框架，不把评论当事实，也不把转发本身当成政策已经落地。"
        )

    def source_boundary_line(self, post: dict[str, Any]) -> str:
        text = self._display_text(post).lower()
        if self._is_bessent_iran_text(text):
            return (
                "信息边界要说清楚：可以确认的是特朗普分享了这组文章图和标题。"
                "文章里的判断属于媒体评论；能在视频里稳妥表达的是，特朗普正在放大“用财政制裁压伊朗”这条叙事。"
            )
        if self._is_golf_video_text(text):
            return (
                "信息边界也很简单：能确认的是特朗普发布了这条高尔夫视频和配文。"
                "至于视频里的球员身份、拍摄地点和更多背景，如果没有独立公开来源，就不在本期里扩写。"
            )
        if "complex being built on the grounds of the white house" in text or "ballroom" in text or "zero dollars of taxpayer money" in text:
            return (
                "信息边界要说清楚：可以确认的是特朗普今天发布了这条白宫工程相关内容，并配有一张公开图片。"
                "但工程是否持续低于预算、资金是否完全来自企业和个人、国家安全收益怎样体现，都需要正式文件或独立公开材料继续核对。"
            )
        if "byron donalds" in text or "governor's mansion" in text or "desantis era" in text:
            return "信息边界要说清楚：原帖可以确认特朗普转发了这组文章截图；文章标题和人物描述属于媒体报道；竞选走向、筹款效果和党内站队，要等候选人文件、州内表态和后续公开报道。"
        if "campus free speech hits" in text or "free speech hits 20-year high" in text:
            return "信息边界要说清楚：原帖和四张附件可以证明特朗普分享了这篇报道；报道标题、引述和数字属于该媒体呈现；评分方法、学校政策变化以及政府功劳，需要分别查原始报告、校方文件和独立来源，不能合并成一个已证实结论。"
        if "mcmahon asks us colleges" in text or "pledge campus reforms" in text:
            return "信息边界也分三层：可以确认特朗普分享了四页彭博报道；可以确认报道描述了一项面向高校的改革承诺；但承诺书全文、参加学校名单和执行后果，必须等待教育部、白宫或校方公开材料。"
        if "scott bessent" in text or "joe kernen" in text:
            return (
                "把信息边界分三层：第一，特朗普确实发布了采访提示；第二，贝森特的财政部长身份可由财政部官网核实；"
                "第三，采访谈了什么、是否形成新政策口径，必须等完整视频、文字稿或正式文件，不能靠标题补全。"
            )
        return "当前能确认的是公开发帖本身；涉及政策结果、人物回应和后续执行的部分，都要等待原始文件或独立公开来源。"

    def safety_line(self, posts: list[dict[str, Any]], verdict_phrase: str) -> str:
        text = " ".join(self._display_text(post).lower() for post in posts)
        if self._is_bessent_iran_text(text):
            return "以上为公开信息整理：能确认的是特朗普放大这篇文章，不能把评论标题当成官方结论。"
        if self._is_golf_video_text(text):
            return "以上为公开信息整理：今天可确认的是一条高尔夫视频帖，不把轻内容解读成政策动作。"
        if "scott bessent" in text or "joe kernen" in text:
            return "以上为公开信息整理：可确认的是采访提示和公开身份，具体观点要等原始问答。"
        if "complex being built on the grounds of the white house" in text or "ballroom" in text or "zero dollars of taxpayer money" in text:
            return "以上为公开信息整理：工程说法来自原帖，预算、资金和安全效果仍要等可核对材料。"
        if "byron donalds" in text or "governor's mansion" in text or "desantis era" in text:
            return "以上为公开信息整理：转发只能说明这条竞选叙事被放大，不能说明选战结果。"
        if self._is_sep_14_digest(posts):
            return "以上为公开信息整理：白宫工程、资金说法和伊朗能源标题都按原帖边界处理。"
        verdict = verdict_phrase.split("，")[0].strip()
        if not verdict or re.search(r"[A-Za-z]", verdict):
            verdict = "证据还不足以把争议内容写成确定结论"
        return f"以上为公开信息整理：只确认发帖和已收集公开材料，{verdict}。"

    def watch_next_line(self, posts: list[dict[str, Any]]) -> str:
        text = " ".join(self._display_text(post).lower() for post in posts)
        if self._is_bessent_iran_text(text):
            return (
                "看懂这条，抓三个词就够了：贝森特、财政制裁、伊朗经济压力。"
                "它的价值不是让观众去找外网文件，而是把特朗普这次转发背后的事件线讲清楚。"
            )
        if "complex being built on the grounds of the white house" in text or "ballroom" in text or "zero dollars of taxpayer money" in text:
            return "接下来盯三个信号：白宫是否继续发布工程进度，是否出现更完整的资金或捐赠说明，以及国会、法院或华盛顿地方层面会不会继续回应。三个信号同时出现，这条线就会从施工更新变成新的公共叙事争议。"
        if "byron donalds" in text or "governor's mansion" in text or "desantis era" in text:
            return "接下来盯三个信号：Donalds 是否正式推进更多竞选动作，特朗普账号会不会继续补素材，佛州共和党核心人物会不会公开站队。三者同时出现，这就不是普通转发，而是州级权力重组的开场。"
        if "campus free speech hits" in text or "free speech hits 20-year high" in text:
            return "接下来盯三项：评级机构是否公开完整年度数据，被点名高校是否解释规则变化，教育部门是否给出可核对的政策材料。数据、校方和政府口径能互相印证，才足以判断这是不是持续趋势。"
        if "mcmahon asks us colleges" in text or "pledge campus reforms" in text:
            return "接下来盯三项：教育部是否公布承诺书全文，报道涉及的高校是否正式回复，以及二〇二六年底前是否出现资金或监管层面的执行动作。只有时间表、参与名单和实际措施同时出现，改革才不只是传播口号。"
        if "scott bessent" in text or "joe kernen" in text:
            return (
                "接下来盯三样东西：完整采访视频或文字稿、财政部官网是否同步发布材料、特朗普账号会不会摘出某个具体观点继续传播。"
                "三者至少出现一个，才能把这条一句话更新推进成有内容的财经新闻。"
            )
        return "今天先抓三层：原帖写了什么，关联哪件事，哪些只是特朗普自己的说法。这样看，不用观众自己翻外网，也能分清信息轻重。"

    def background_sources(self, posts: list[dict[str, Any]]) -> list[dict[str, str]]:
        text = " ".join(self._display_text(post).lower() for post in posts)
        if self._is_bessent_iran_text(text):
            return [
                {
                    "url": "https://home.treasury.gov/about/general-information/officials/scott-bessent",
                    "post_id": "official-background-scott-bessent",
                    "type": "official_background",
                }
            ]
        if "scott bessent" in text or "joe kernen" in text:
            return [
                {
                    "url": "https://home.treasury.gov/about/general-information/officials/scott-bessent",
                    "post_id": "official-background-scott-bessent",
                    "type": "official_background",
                },
                {
                    "url": "https://www.cnbc.com/squawk-box-us/",
                    "post_id": "official-background-joe-kernen",
                    "type": "official_background",
                },
            ]
        return []

    def close_line(self, posts: list[dict[str, Any]]) -> str:
        text = " ".join(self._display_text(post).lower() for post in posts)
        if self._is_bessent_iran_text(text):
            return "Trump Plus，贝森特、财政制裁、伊朗经济压力，今天讲清楚。"
        return "Trump Plus。公开信息整理完毕。"

    def _is_bessent_iran_post(self, post: dict[str, Any]) -> bool:
        return self._is_bessent_iran_text(self._display_text(post).lower())

    def _is_golf_video_post(self, post: dict[str, Any]) -> bool:
        return self._is_golf_video_text(self._display_text(post).lower())

    def _is_bessent_iran_text(self, text: str) -> bool:
        return (
            "unleashes scott bessent on iran" in text
            or ("scott bessent" in text and "iran" in text)
            or "operation economic outcast" in text
        )

    def _is_golf_video_text(self, text: str) -> bool:
        return "such a great golfer" in text and "time to play" in text

    def subtitles(self, segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
        subtitles = []
        cursor = 0.0
        for index, segment in enumerate(segments, start=1):
            text = self.caption(segment["text"])
            duration = float(segment.get("duration_seconds") or 5.0)
            subtitles.append({"index": index, "start_seconds": cursor, "end_seconds": cursor + duration, "text": text})
            cursor += duration
        return subtitles

    def caption(self, text: str) -> str:
        pieces = [part.strip() for part in re.split(r"(?<=[。！？!?])", text) if part.strip()]
        return "".join(pieces[:2])[:60] if pieces else text[:60]

    def _combined_text(self, post: dict[str, Any]) -> str:
        return " ".join(str(post.get(key) or "") for key in ["topic", "summary", "short_excerpt", "text"])

    def _is_today_canada_digest(self, posts: list[dict[str, Any]]) -> bool:
        text = " ".join(self._display_text(post).lower() for post in posts)
        return (
            ("canadians speaking french" in text or "french canadians" in text)
            and ("lake ontario" in text or "lake america" in text)
        )

    def _is_aug_28_digest(self, posts: list[dict[str, Any]]) -> bool:
        text = " ".join(self._display_text(post).lower() for post in posts)
        return (
            ("lake ontario" in text or "lake america" in text)
            and "venezuela" in text
            and ("king harald" in text or "norway" in text)
        )

    def _is_sep_3_digest(self, posts: list[dict[str, Any]]) -> bool:
        text = " ".join(self._display_text(post).lower() for post in posts)
        return (
            "adam telle" in text
            and ("prime minister carney" in text or "canadian politicians" in text)
            and "ammunition" in text
            and ("military operation in iran" in text or "iran" in text)
        )

    def _is_sep_7_digest(self, posts: list[dict[str, Any]]) -> bool:
        text = " ".join(self._display_text(post).lower() for post in posts)
        core_hits = [
            "holy sepulchre" in text or "orthodox patriarch" in text,
            "oil prices will drop" in text or ("three dollars a gallon" in text and "iran" in text),
            "producer prices" in text or "ppi" in text,
            "christopher columbus" in text or "eisenhower executive office building" in text,
            "bombardier" in text,
            "labor day" in text,
        ]
        return sum(1 for hit in core_hits if hit) >= 4

    def _is_sep_8_digest(self, posts: list[dict[str, Any]]) -> bool:
        text = " ".join(self._display_text(post).lower() for post in posts)
        core_hits = [
            "world trade center" in text and "september 11th" in text,
            "kaitlan collins" in text or "fake news cnn" in text,
            "populist party in germany" in text,
            "republican national convention" in text and "dallas" in text,
            "gsa" in text and "multiple award schedules" in text,
        ]
        return sum(1 for hit in core_hits if hit) >= 4

    def _is_sep_9_digest(self, posts: list[dict[str, Any]]) -> bool:
        text = " ".join(self._display_text(post).lower() for post in posts)
        core_hits = [
            "phil flynn" in text or ("words of wisdom" in text and "energy analyst" in text),
            "declassified fbi notes" in text or ("flynn interview" in text and "official fbi records" in text),
        ]
        return all(core_hits)

    def _is_sep_14_digest(self, posts: list[dict[str, Any]]) -> bool:
        text = " ".join(self._display_text(post).lower() for post in posts)
        core_hits = [
            "white house was in very bad condition" in text or ("dump" in text and "white house" in text),
            "first interior renderings" in text or "ballroom at the white house" in text or "spectacular ballroom" in text,
            "iranians are running out of gas" in text or "economic squeeze takes hold" in text,
        ]
        return sum(1 for hit in core_hits if hit) >= 2

    def _source_index_for(self, posts: list[dict[str, Any]], needle: str) -> int | None:
        needle = needle.lower()
        for index, post in enumerate(posts):
            if needle in self._display_text(post).lower():
                return index
        return None

    def _display_text(self, post: dict[str, Any]) -> str:
        text = " ".join(
            str(post.get(key) or "")
            for key in ["summary", "short_excerpt", "text", "topic"]
            if str(post.get(key) or "").strip()
        )
        text = re.sub(r"\bRT\s*@\s*realDonaldTrump\b", "", text, flags=re.IGNORECASE)
        text = re.sub(r"^\s*RT\s+", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\bRT\s*:\s*https?://\S+", "", text, flags=re.IGNORECASE)
        text = re.sub(r"https?://\S+", "", text)
        text = text.replace("President DONALD J. TRUMP", "")
        text = text.replace("President DJT", "")
        text = re.sub(r"\s+", " ", text).strip(" -—:：。")
        return text

    def _pick_variant(self, variants: list[str], salt: str, posts: list[dict[str, Any]]) -> str:
        if not variants:
            return ""
        signature = salt + "|" + "|".join(self.topic_label(post) for post in posts)
        index = sum(ord(char) for char in signature) % len(variants)
        return variants[index]

    def _clean_topic(self, topic: str) -> str:
        topic = topic.replace("real truth social low risk updates", "公开发帖")
        topic = topic.replace("truth social", "真相社交")
        topic = re.sub(r"\s+", "", topic)
        return self._trim_display(topic, 18)

    def _trim_display(self, text: str, limit: int) -> str:
        return text[:limit]
