import json
import re
from pathlib import Path


class SubtitleGenerator:
    def __init__(self, max_chars: int = 22):
        self.max_chars = max(12, max_chars)
        self.unbreakable_terms = {
            "白宫",
            "表态",
            "治理",
            "议题",
            "特朗普",
            "Truth",
            "Social",
            "FIFA",
            "ballroom",
        }

    def generate(
        self,
        script_text: str,
        output_dir: Path,
        duration_target_seconds: float = 60,
        script_segments: list[dict] | None = None,
    ) -> dict:
        if script_segments:
            items = self._items_from_segments(script_segments, float(duration_target_seconds))
        else:
            chunks = self._merge_short_chunks(self._chunk_text(script_text))
            if not chunks:
                chunks = [{"text": script_text[: self.max_chars] or "Daily Truth Brief", "source_segment": None}]
            items = self._items_for_duration(chunks, float(duration_target_seconds))

        srt_text = self.to_srt(items)
        srt_path = output_dir / "subtitles.srt"
        json_path = output_dir / "subtitles.json"
        srt_path.write_text(srt_text, encoding="utf-8")
        json_path.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"items": items, "srt_path": str(srt_path), "json_path": str(json_path)}

    def _chunks_from_segments(self, script_segments: list[dict] | None) -> list[dict]:
        chunks: list[dict] = []
        for segment in script_segments or []:
            text = str(segment.get("text") or "")
            for chunk in self._chunk_text(text):
                chunks.append({"text": chunk["text"], "source_segment": segment.get("index")})
        return chunks

    def _items_from_segments(self, script_segments: list[dict], duration_target_seconds: float) -> list[dict]:
        target = max(0.1, float(duration_target_seconds))
        prepared_segments = []
        fallback_chunks: list[dict] = []
        for segment in script_segments:
            chunks = []
            for chunk in self._merge_short_chunks(self._chunk_text(str(segment.get("text") or ""))):
                item = {"text": chunk["text"], "source_segment": segment.get("index")}
                chunks.append(item)
                fallback_chunks.append(item)
            if chunks:
                prepared_segments.append(
                    {
                        "duration_seconds": max(0.0, float(segment.get("duration_seconds") or 0)),
                        "chunks": chunks,
                    }
                )
        if not prepared_segments:
            return self._items_for_duration(
                fallback_chunks or [{"text": "Daily Truth Brief", "source_segment": None}],
                target,
            )

        duration_sum = sum(segment["duration_seconds"] for segment in prepared_segments)
        chunk_sum = sum(len(segment["chunks"]) for segment in prepared_segments)
        cursor = 0.0
        items: list[dict] = []
        for segment_index, segment in enumerate(prepared_segments, start=1):
            if segment_index == len(prepared_segments):
                segment_end = target
            elif duration_sum > 0:
                cursor_target = cursor + target * (segment["duration_seconds"] / duration_sum)
                segment_end = min(target, cursor_target)
            else:
                cursor_target = cursor + target * (len(segment["chunks"]) / max(1, chunk_sum))
                segment_end = min(target, cursor_target)
            items.extend(self._items_for_duration_window(segment["chunks"], cursor, segment_end, len(items) + 1))
            cursor = segment_end
        return self._merge_tail_item(items)

    def items_from_word_boundaries(
        self,
        script_segments: list[dict],
        alignment_segments: list[dict],
    ) -> list[dict]:
        """Build subtitles from measured TTS word boundaries.

        Word-boundary timestamps are authoritative. Script text is only used to
        restore punctuation and spacing that speech services omit from boundary
        events.
        """
        alignment_by_index = {
            int(segment.get("index") or index): segment
            for index, segment in enumerate(alignment_segments, start=1)
        }
        items: list[dict] = []
        for fallback_index, script_segment in enumerate(script_segments, start=1):
            segment_index = int(script_segment.get("index") or fallback_index)
            alignment = alignment_by_index.get(segment_index) or {}
            boundaries = [dict(item) for item in alignment.get("boundaries") or []]
            if not boundaries:
                continue
            tokens = self._restore_boundary_display_text(str(script_segment.get("text") or ""), boundaries)
            groups = self._group_boundary_tokens(tokens)
            segment_end = float(alignment.get("end_seconds") or groups[-1][-1]["end_seconds"])
            for group_index, group in enumerate(groups):
                text = "".join(str(token.get("display_text") or token.get("text") or "") for token in group).strip()
                if not text:
                    continue
                next_start = (
                    float(groups[group_index + 1][0]["start_seconds"])
                    if group_index + 1 < len(groups)
                    else segment_end
                )
                start = float(group[0]["start_seconds"])
                spoken_end = float(group[-1]["end_seconds"])
                end = max(spoken_end, next_start)
                items.append(
                    {
                        "index": len(items) + 1,
                        "start_seconds": round(start, 3),
                        "end_seconds": round(end, 3),
                        "text": self._two_line_text(text),
                        "source_segment": segment_index,
                        "alignment_mode": "word_boundary",
                        "boundary_count": len(group),
                    }
                )
        return items

    def _restore_boundary_display_text(self, script_text: str, boundaries: list[dict]) -> list[dict]:
        cursor = 0
        restored: list[dict] = []
        for boundary in boundaries:
            token = str(boundary.get("text") or "")
            position = script_text.find(token, cursor) if token else -1
            if position < 0 and token:
                position = script_text.lower().find(token.lower(), cursor)
            prefix = ""
            if position >= 0:
                gap = script_text[cursor:position]
                if restored:
                    restored[-1]["display_text"] += gap
                else:
                    prefix = gap
                cursor = position + len(token)
            restored.append({**boundary, "display_text": prefix + token})
        if restored and cursor < len(script_text):
            restored[-1]["display_text"] += script_text[cursor:]
        return restored

    def _group_boundary_tokens(self, tokens: list[dict]) -> list[list[dict]]:
        groups: list[list[dict]] = []
        current: list[dict] = []
        max_display_chars = self.max_chars * 2
        for token in tokens:
            candidate = current + [token]
            candidate_text = "".join(str(item.get("display_text") or item.get("text") or "") for item in candidate)
            current_text = "".join(str(item.get("display_text") or item.get("text") or "") for item in current)
            should_split = bool(current) and len(candidate_text) > max_display_chars
            if should_split:
                groups.append(current)
                current = [token]
            else:
                current = candidate
            current_text = "".join(str(item.get("display_text") or item.get("text") or "") for item in current)
            if len(current_text) >= self.max_chars and current_text.rstrip().endswith(("。", "！", "？", "；", ".", "!", "?", ";")):
                groups.append(current)
                current = []
        if current:
            groups.append(current)
        return groups

    def _chunk_text(self, text: str) -> list[dict]:
        normalized = self._normalize_text(text)
        sentences = re.findall(r"[^。！？!?]+[。！？!?]?", normalized)
        merged: list[dict] = []
        for sentence in sentences:
            merged.extend({"text": item} for item in self._split_fixed(sentence, self.max_chars))
        return [item for item in merged if item["text"]]

    def _normalize_text(self, text: str) -> str:
        normalized = str(text or "").replace("\n", "。")
        normalized = re.sub(r"^\s*Trump\s+Plus[。.!！]?\s*", "", normalized, flags=re.IGNORECASE)
        normalized = re.sub(r"\s+", " ", normalized).strip()
        normalized = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", normalized)
        normalized = re.sub(r"\s+([，。！？；：、,.!?;:])", r"\1", normalized)
        normalized = re.sub(r"([（【《])\s+", r"\1", normalized)
        normalized = re.sub(r"\s+([）】》])", r"\1", normalized)
        return normalized

    def _split_fixed(self, text: str, max_chars: int) -> list[str]:
        chunks: list[str] = []
        for sentence in [part for part in re.split(r"(?<=[，。！？；;：:、])", text) if part]:
            if len(sentence) <= max_chars:
                chunks.append(sentence)
                continue
            chunks.extend(self._split_long_sentence(sentence, max_chars))
        return chunks

    def _split_long_sentence(self, text: str, max_chars: int) -> list[str]:
        chunks: list[str] = []
        remaining = text
        while len(remaining) > max_chars:
            split_at = self._safe_split_at(remaining, max_chars)
            chunks.append(remaining[:split_at])
            remaining = remaining[split_at:]
        if remaining:
            chunks.append(remaining)
        return chunks

    def _merge_short_chunks(self, chunks: list[dict]) -> list[dict]:
        merged: list[dict] = []
        for chunk in chunks:
            text = str(chunk.get("text") or "")
            if (
                merged
                and (len(text) <= 10 or len(str(merged[-1].get("text") or "")) <= 8)
                and len(str(merged[-1].get("text") or "") + text) <= self.max_chars * 2
                and not str(merged[-1].get("text") or "").endswith(("：", ":", "、"))
            ):
                merged[-1]["text"] = str(merged[-1].get("text") or "") + text
                continue
            merged.append(dict(chunk))
        return merged

    def _items_for_duration(self, chunks: list[dict], duration_target_seconds: float) -> list[dict]:
        target = max(0.1, float(duration_target_seconds))
        return self._items_for_duration_window(chunks, 0.0, target, 1)

    def _items_for_duration_window(
        self,
        chunks: list[dict],
        start_seconds: float,
        end_seconds: float,
        first_index: int,
    ) -> list[dict]:
        target = max(float(start_seconds), float(end_seconds))
        window = max(0.01, target - float(start_seconds))
        weights = [max(4, len(str(chunk.get("text") or ""))) for chunk in chunks]
        total_weight = max(1, sum(weights))
        cursor = float(start_seconds)
        items: list[dict] = []
        for offset, (chunk, weight) in enumerate(zip(chunks, weights)):
            index = first_index + offset
            start = round(cursor, 3)
            if offset == len(chunks) - 1:
                end = round(target, 3)
            else:
                cursor += window * (weight / total_weight)
                end = round(cursor, 3)
            if end <= start:
                end = round(start + 0.01, 3)
            items.append(
                {
                    "index": index,
                    "start_seconds": start,
                    "end_seconds": end,
                    "text": self._two_line_text(chunk["text"]),
                    "source_segment": chunk.get("source_segment"),
                }
            )
        return items

    def _merge_tail_item(self, items: list[dict]) -> list[dict]:
        if len(items) < 2:
            return items
        last = items[-1]
        previous = items[-2]
        last_duration = float(last.get("end_seconds", 0)) - float(last.get("start_seconds", 0))
        combined_text = f"{str(previous.get('text') or '').replace(chr(10), '')}{str(last.get('text') or '').replace(chr(10), '')}"
        if last_duration >= 1.5 or len(combined_text) > self.max_chars * 2:
            return items
        previous["text"] = self._two_line_text(combined_text)
        previous["end_seconds"] = last["end_seconds"]
        merged = items[:-1]
        for index, item in enumerate(merged, start=1):
            item["index"] = index
        return merged

    def _two_line_text(self, text: str) -> str:
        text = str(text).strip()
        line_limit = self.max_chars
        if len(text) <= line_limit:
            return text
        display_text = text
        split_at = self._two_line_break_index(display_text, line_limit)
        first = display_text[:split_at]
        second = display_text[split_at:]
        if second[:1] in "，。！？；;,.!?":
            first += second[:1]
            second = second[1:]
        return f"{first}\n{second}" if second else first

    def _two_line_break_index(self, text: str, line_limit: int) -> int:
        candidates = range(1, len(text))
        best_index = None
        best_score = float("inf")
        ideal = max(1, len(text) // 2)
        for index in candidates:
            previous = text[index - 1]
            current = text[index]
            splits_ascii_word = (
                previous.isascii()
                and current.isascii()
                and (previous.isalnum() or previous in "_-")
                and (current.isalnum() or current in "_-")
            )
            first_overflow = max(0, index - line_limit)
            second_overflow = max(0, len(text) - index - line_limit)
            score = abs(index - ideal) + (1000 if splits_ascii_word else 0) + (first_overflow + second_overflow) * 20
            if previous in "，。！？；;：:、,.!?":
                score -= 8
            if current in "，。！？；;：:、,.!?":
                score -= 3
            if previous.isspace() or current.isspace() or previous in "《（【" or current in "》）】":
                score -= 5
            if score < best_score:
                best_score = score
                best_index = index
        return best_index or min(line_limit, max(1, len(text) - 1))

    def _line_break_index(self, text: str) -> int:
        lower_bound = max(6, int(self.max_chars * 0.45))
        candidates = [index + 1 for index, char in enumerate(text[: self.max_chars]) if char in "，。！？；;：:、,.!?" and index + 1 >= lower_bound]
        if candidates:
            return candidates[-1]
        return self._safe_split_at(text, self.max_chars)

    def _safe_split_at(self, text: str, split_at: int) -> int:
        split_at = min(max(1, split_at), len(text))
        if split_at >= len(text):
            return split_at
        for term in self.unbreakable_terms:
            start = max(0, split_at - len(term) + 1)
            end = min(split_at + len(term), len(text))
            window = text[start:end]
            offset = window.find(term)
            if offset < 0:
                continue
            term_start = start + offset
            term_end = term_start + len(term)
            if term_start < split_at < term_end:
                return term_start if term_start >= max(1, int(self.max_chars * 0.5)) else term_end
        if text[split_at - 1].isascii() and text[split_at].isascii() and (text[split_at - 1].isalnum() or text[split_at - 1] in "_-") and (text[split_at].isalnum() or text[split_at] in "_-"):
            left = split_at
            while left > 0 and text[left - 1].isascii() and (text[left - 1].isalnum() or text[left - 1] in "_-"):
                left -= 1
            if left >= max(1, int(self.max_chars * 0.5)):
                return left
            right = split_at
            while right < len(text) and text[right].isascii() and (text[right].isalnum() or text[right] in "_-"):
                right += 1
            if right <= self.max_chars + 8:
                return right
        return split_at

    def to_srt(self, items: list[dict]) -> str:
        blocks = []
        for item in items:
            blocks.append(
                "\n".join(
                    [
                        str(item["index"]),
                        f"{self._format_time(item['start_seconds'])} --> {self._format_time(item['end_seconds'])}",
                        item["text"],
                    ]
                )
            )
        return "\n\n".join(blocks) + "\n"

    def _format_time(self, seconds: float) -> str:
        millis = int(round((seconds - int(seconds)) * 1000))
        total = int(seconds)
        hours = total // 3600
        minutes = (total % 3600) // 60
        secs = total % 60
        return f"{hours:02}:{minutes:02}:{secs:02},{millis:03}"
