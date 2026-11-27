from typing import Any

from app.services.trump_plus_style import TrumpPlusStyleGuide


class ScriptWriter:
    def write(self, ranked_posts: list[dict[str, Any]], fact_checks: list[dict[str, Any]]) -> dict[str, Any]:
        verdicts = sorted({item["verdict"] for item in fact_checks}) or ["unclear"]
        return TrumpPlusStyleGuide().build_script(ranked_posts, fact_checks, self._verdict_phrase(verdicts))

    def _verdict_phrase(self, verdicts: list[str]) -> str:
        verdict_set = set(verdicts)
        if "unsupported" in verdict_set or "unclear" in verdict_set:
            return "目前缺乏足够公开证据，不能写作已经证实的事实"
        if "disputed" in verdict_set:
            return "相关说法存在争议，需要并列呈现不同来源"
        if verdict_set == {"opinion"} or "opinion" in verdict_set:
            return "这属于政治表态或观点，不作为事实结论呈现"
        if "confirmed" in verdict_set:
            return "公开资料显示，该说法有来源支持"
        return "仍需结合来源和证据谨慎理解"
