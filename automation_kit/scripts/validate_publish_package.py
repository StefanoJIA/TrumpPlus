#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path


REQUIRED_PUBLISH_FILES = {
    "final_video.mp4",
    "cover.png",
    "cover_home_4x3.png",
    "bilibili_upload_info.txt",
}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("package_root")
    parser.add_argument("--min-duration", type=float, default=90.0)
    parser.add_argument("--max-duration", type=float, default=180.0)
    args = parser.parse_args()

    root = Path(args.package_root)
    publish = root / "publish_package"
    support = root / "supporting_files"
    errors: list[str] = []

    if not publish.is_dir():
        errors.append("publish_package_missing")
    else:
        found = {p.name for p in publish.iterdir() if p.is_file()}
        missing = REQUIRED_PUBLISH_FILES - found
        extra = found - REQUIRED_PUBLISH_FILES
        if missing:
            errors.append("missing_publish_files:" + ",".join(sorted(missing)))
        if extra:
            errors.append("extra_publish_files:" + ",".join(sorted(extra)))

    if not support.is_dir():
        errors.append("supporting_files_missing")
    else:
        for name in ["script.txt", "sources.json", "render_report.json", "qa_report.json"]:
            if not (support / name).is_file():
                errors.append(f"supporting_file_missing:{name}")

    video = publish / "final_video.mp4"
    duration = _duration(video) if video.is_file() else 0.0
    if video.is_file() and not (args.min_duration <= duration <= args.max_duration):
        errors.append(f"duration_out_of_range:{duration:.3f}")

    qa_path = support / "qa_report.json"
    if qa_path.is_file():
        try:
            qa = json.loads(qa_path.read_text(encoding="utf-8"))
            if qa.get("passed") is False:
                errors.append("qa_report_failed")
        except json.JSONDecodeError:
            errors.append("qa_report_invalid_json")

    result = {
        "package_root": str(root.resolve()),
        "publish_package": str(publish.resolve()),
        "duration_seconds": round(duration, 3),
        "passed": not errors,
        "errors": errors,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if errors:
        raise SystemExit(1)


def _duration(path: Path) -> float:
    try:
        output = subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)],
            text=True,
        )
        return float(output.strip())
    except Exception:
        return 0.0


if __name__ == "__main__":
    main()
