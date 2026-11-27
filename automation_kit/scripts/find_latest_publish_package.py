#!/usr/bin/env python3
from __future__ import annotations

import argparse
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", help="YYYY-MM-DD date folder to prefer")
    parser.add_argument("--root", default="exports/published")
    args = parser.parse_args()

    root = Path(args.root)
    if args.date:
        candidate = root / args.date
        if _is_package(candidate):
            print(candidate)
            return
    packages = [p for p in root.glob("*") if _is_package(p)]
    if not packages:
        raise SystemExit(f"No publish package found under {root}")
    print(max(packages, key=lambda p: p.stat().st_mtime))


def _is_package(path: Path) -> bool:
    publish = path / "publish_package"
    return (
        publish.is_dir()
        and (publish / "final_video.mp4").is_file()
        and (publish / "cover.png").is_file()
        and (publish / "cover_home_4x3.png").is_file()
        and (publish / "bilibili_upload_info.txt").is_file()
    )


if __name__ == "__main__":
    main()
