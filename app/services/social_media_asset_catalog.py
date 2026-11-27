from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from PIL import Image


SUPPORTED_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
SUPPORTED_VIDEO_SUFFIXES = {".mp4", ".mov", ".m4v", ".webm"}


class SocialMediaAssetCatalog:
    """Resolve verified, locally downloaded originals for a Truth Social post."""

    def __init__(
        self,
        cache_path: Path | None = None,
        media_root: Path | None = None,
    ) -> None:
        self.cache_path = cache_path or Path("data/truth_posts.sqlite3")
        self.media_root = media_root or Path("data/media")

    def assets_for_source(self, source_url: str, *, limit: int = 4) -> list[dict[str, Any]]:
        status_id = self.status_id(source_url)
        if not status_id:
            return []
        cache_row = self._cache_row(status_id)
        original_urls = self._json_list((cache_row or {}).get("media_urls"))
        local_paths = self._json_list((cache_row or {}).get("local_media"))
        archive_url = str((cache_row or {}).get("archive_url") or "")

        candidates: list[tuple[Path, str | None]] = []
        for index, raw_path in enumerate(local_paths):
            path = Path(str(raw_path))
            original_url = str(original_urls[index]) if index < len(original_urls) else None
            candidates.append((path, original_url))
        known_paths = {str(path) for path, _url in candidates}
        for path in sorted((self.media_root).glob(f"**/{status_id}/*")):
            if path.is_file() and str(path) not in known_paths:
                candidates.append((path, None))

        assets: list[dict[str, Any]] = []
        seen_hashes: set[str] = set()
        for path, original_url in candidates:
            validation = self._validate(path)
            if not validation.get("valid"):
                continue
            checksum = self._checksum(path)
            if checksum in seen_hashes:
                continue
            seen_hashes.add(checksum)
            assets.append(
                {
                    "asset_id": f"{status_id}-{len(assets) + 1}",
                    "status_id": status_id,
                    "truth_social_url": source_url,
                    "archive_url": archive_url or None,
                    "original_media_url": original_url,
                    "local_path": str(path.resolve()),
                    "media_type": validation["media_type"],
                    "width": validation.get("width"),
                    "height": validation.get("height"),
                    "checksum_sha256": checksum,
                    "origin": "truth_social_original",
                    "selection_status": "selected",
                }
            )
            if len(assets) >= limit:
                break
        return assets

    def coverage_for_sources(
        self,
        source_urls: list[str],
        *,
        minimum: int = 3,
        maximum: int = 4,
    ) -> dict[str, Any]:
        rows = []
        for source_url in source_urls:
            assets = self.assets_for_source(source_url, limit=maximum)
            rows.append(
                {
                    "source_url": source_url,
                    "asset_count": len(assets),
                    "assets": assets,
                    "passed": minimum <= len(assets) <= maximum,
                }
            )
        return {
            "minimum_assets_per_source": minimum,
            "maximum_assets_per_source": maximum,
            "sources": rows,
            "passed": bool(rows) and all(row["passed"] for row in rows),
        }

    @staticmethod
    def status_id(source_url: str) -> str | None:
        matches = re.findall(r"(?:posts|statuses)/(\d+)", source_url or "")
        if matches:
            return matches[-1]
        match = re.search(r"/(\d{12,})(?:[/?#]|$)", source_url or "")
        return match.group(1) if match else None

    def _cache_row(self, status_id: str) -> dict[str, Any] | None:
        if not self.cache_path.exists():
            return None
        connection = sqlite3.connect(self.cache_path)
        connection.row_factory = sqlite3.Row
        try:
            row = connection.execute(
                "SELECT id, url, media_urls, local_media, archive_url FROM truth_posts WHERE id = ?",
                (status_id,),
            ).fetchone()
            return dict(row) if row else None
        except sqlite3.Error:
            return None
        finally:
            connection.close()

    @staticmethod
    def _json_list(value: Any) -> list[Any]:
        if isinstance(value, list):
            return value
        try:
            parsed = json.loads(str(value or "[]"))
        except json.JSONDecodeError:
            return []
        return parsed if isinstance(parsed, list) else []

    @staticmethod
    def _validate(path: Path) -> dict[str, Any]:
        if not path.exists() or not path.is_file() or path.stat().st_size < 8_000:
            return {"valid": False}
        suffix = path.suffix.lower()
        if suffix in SUPPORTED_IMAGE_SUFFIXES:
            try:
                with Image.open(path) as image:
                    image.verify()
                with Image.open(path) as image:
                    width, height = image.size
                return {
                    "valid": min(width, height) >= 480,
                    "media_type": "image",
                    "width": width,
                    "height": height,
                }
            except (OSError, ValueError):
                return {"valid": False}
        if suffix in SUPPORTED_VIDEO_SUFFIXES:
            # Download completion and a meaningful file size are checked here;
            # ffmpeg performs the definitive decode check during rendering.
            return {"valid": path.stat().st_size >= 50_000, "media_type": "video"}
        return {"valid": False}

    @staticmethod
    def _checksum(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
