from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml


DEFAULT_VIDEO_TEMPLATE_CONFIG: dict[str, Any] = {
    "aspect_ratio": "16:9",
    "resolution": {"width": 1920, "height": 1080},
    "subtitle_max_chars": 18,
    "timing_mode": "speech_boundary_locked",
    "tts_rate": "+8%",
    "subtitle_audio_sync_tolerance_seconds": 0.2,
    "require_word_boundaries_for_edge_tts": True,
    "show_ai_label": True,
    "show_manual_review_label": True,
    "show_source_numbers": True,
    "show_corner_compliance_label": False,
    "show_corner_source_label": False,
    "show_corner_brand_logo": False,
    "corner_brand_logo_path": "",
    "corner_brand_logo_position": "top_left",
    "corner_brand_logo_width": 210,
    "corner_brand_logo_margin_x": 46,
    "corner_brand_logo_margin_y": 34,
    "show_source_on_final_card": True,
    "show_compliance_on_final_card": True,
}


def load_video_template_config(path: str | Path = "app/config/video_template.yaml") -> dict[str, Any]:
    config_path = Path(path)
    if not config_path.exists():
        return dict(DEFAULT_VIDEO_TEMPLATE_CONFIG)
    loaded = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    config = dict(DEFAULT_VIDEO_TEMPLATE_CONFIG)
    config.update(loaded)
    if "resolution" in loaded:
        resolution = dict(DEFAULT_VIDEO_TEMPLATE_CONFIG["resolution"])
        resolution.update(loaded.get("resolution") or {})
        config["resolution"] = resolution
    return config
