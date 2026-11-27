from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from app.services.compliance_copy_checker import ComplianceCopyChecker
from app.services.script_readability_qa import ScriptReadabilityQA


class BilibiliPublishError(RuntimeError):
    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.details = details or {}


class BilibiliPublisher:
    """QA-gated adapter around the biliup CLI.

    The adapter is deliberately not called by the daily automation. A human admin
    must invoke the publish endpoint with the exact confirmation phrase.
    """

    CONFIRMATION_PHRASE = "PUBLISH_TO_BILIBILI"
    RESULT_FILENAME = "bilibili_publish_result.json"

    def __init__(
        self,
        *,
        env: Mapping[str, str] | None = None,
        runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
        which: Callable[[str], str | None] | None = None,
    ) -> None:
        self.env = env if env is not None else os.environ
        self.runner = runner or subprocess.run
        self.which = which or shutil.which

    def capability(self) -> dict[str, Any]:
        binary = self._configured_binary()
        cookie_file = self._cookie_file()
        enabled = self._env_bool("TRUMPPLUS_BILIBILI_UPLOAD_ENABLED", False)
        return {
            "provider": "biliup_cli",
            "available": True,
            "enabled": enabled,
            "binary_available": bool(self._resolve_binary(binary)),
            "credentials_configured": cookie_file is not None,
            "credentials_file_exists": bool(cookie_file and cookie_file.is_file()),
            "automatic_publishing": False,
            "explicit_confirmation_required": True,
            "confirmation_phrase": self.CONFIRMATION_PHRASE,
        }

    def resolve_package_dir(self, brief_id: int, fallback: str | Path | None = None) -> Path:
        published_root = Path(self.env.get("TRUMPPLUS_PUBLISHED_DIR", "exports/published"))
        if published_root.exists():
            matches: list[Path] = []
            for metadata_path in list(published_root.glob("*/supporting_files/metadata.json")) + list(published_root.glob("*/metadata.json")):
                metadata = self._load_json(metadata_path)
                if int(metadata.get("brief_id") or 0) == brief_id:
                    matches.append(metadata_path.parents[1] if metadata_path.parent.name == "supporting_files" else metadata_path.parent)
            if matches:
                return max(matches, key=lambda item: item.stat().st_mtime)
        if fallback:
            return Path(fallback)
        raise BilibiliPublishError("package_not_found", f"No publish package was found for brief {brief_id}.")

    def preview(self, package_dir: str | Path, *, tid: int | None = None, title_index: int = 0) -> dict[str, Any]:
        package_path = Path(package_dir)
        metadata, copy = self._load_bundle(package_path)
        content_blockers = self._content_gate(package_path, metadata, copy, title_index=title_index)
        previous_result_path = self._supporting_dir(package_path) / self.RESULT_FILENAME
        if previous_result_path.is_file():
            previous_result = self._load_json(previous_result_path)
            if previous_result.get("status") in {"submitted", "published"}:
                content_blockers.append("duplicate_submission_blocked")
        configuration_blockers = self._configuration_blockers(tid)
        resolved_tid = tid or self._env_int("TRUMPPLUS_BILIBILI_TID")
        title_options = copy.get("title_options") or []
        selected_title = str(title_options[title_index]) if 0 <= title_index < len(title_options) else ""
        return {
            "provider": "biliup_cli",
            "package_dir": str(package_path.resolve()),
            "brief_id": metadata.get("brief_id"),
            "title": selected_title,
            "title_index": title_index,
            "tid": resolved_tid,
            "video_path": str((self._publish_dir(package_path) / str(copy.get("video_path") or "final_video.mp4")).resolve()),
            "cover_path": str((self._publish_dir(package_path) / str(copy.get("cover_path") or "cover.png")).resolve()),
            "content_gate": "passed" if not content_blockers else "blocked",
            "content_blockers": content_blockers,
            "configuration_blockers": configuration_blockers,
            "ready_to_publish": not content_blockers and not configuration_blockers,
            "capability": self.capability(),
            "automatic_publishing": False,
        }

    def publish(
        self,
        package_dir: str | Path,
        *,
        confirmation: str,
        tid: int | None = None,
        title_index: int = 0,
        copyright: int = 1,
        source: str | None = None,
    ) -> dict[str, Any]:
        if confirmation != self.CONFIRMATION_PHRASE:
            raise BilibiliPublishError(
                "confirmation_required",
                f"Set confirmation to {self.CONFIRMATION_PHRASE} after completing human review.",
            )
        if copyright not in {1, 2}:
            raise BilibiliPublishError("invalid_copyright", "copyright must be 1 (original) or 2 (repost).")
        if copyright == 2 and not (source or "").strip():
            raise BilibiliPublishError("source_required", "A source is required when copyright=2.")

        package_path = Path(package_dir)
        preview = self.preview(package_path, tid=tid, title_index=title_index)
        if not preview["ready_to_publish"]:
            raise BilibiliPublishError(
                "publish_gate_blocked",
                "Bilibili upload is blocked by configuration or QA.",
                details={
                    "content_blockers": preview["content_blockers"],
                    "configuration_blockers": preview["configuration_blockers"],
                },
            )

        result_path = self._supporting_dir(package_path) / self.RESULT_FILENAME
        if result_path.exists():
            previous = self._load_json(result_path)
            if previous.get("status") in {"submitted", "published"}:
                raise BilibiliPublishError(
                    "duplicate_submission_blocked",
                    "This package already has a successful Bilibili submission record.",
                    details={"previous_result": previous},
                )

        _, copy = self._load_bundle(package_path)
        command = self._build_command(
            package_path,
            copy,
            tid=int(preview["tid"]),
            title_index=title_index,
            copyright=copyright,
            source=source,
        )
        timeout = self._env_int("TRUMPPLUS_BILIBILI_UPLOAD_TIMEOUT_SECONDS") or 7200
        started_at = self._now()
        try:
            completed = self.runner(
                command,
                text=True,
                capture_output=True,
                timeout=timeout,
                check=False,
                cwd=str(package_path.resolve()),
            )
        except subprocess.TimeoutExpired as exc:
            result = self._result_payload(
                status="failed",
                preview=preview,
                started_at=started_at,
                error_code="upload_timeout",
                error_message=f"biliup did not finish within {timeout} seconds.",
            )
            self._write_result(result_path, result)
            raise BilibiliPublishError("upload_timeout", result["error_message"]) from exc
        except OSError as exc:
            result = self._result_payload(
                status="failed",
                preview=preview,
                started_at=started_at,
                error_code="uploader_start_failed",
                error_message=str(exc),
            )
            self._write_result(result_path, result)
            raise BilibiliPublishError("uploader_start_failed", str(exc)) from exc

        output = self._sanitized_output("\n".join([completed.stdout or "", completed.stderr or ""]))
        external_id = self._external_id(output)
        if completed.returncode != 0:
            result = self._result_payload(
                status="failed",
                preview=preview,
                started_at=started_at,
                error_code="biliup_failed",
                error_message=f"biliup exited with code {completed.returncode}.",
                uploader_output=output,
            )
            self._write_result(result_path, result)
            raise BilibiliPublishError("biliup_failed", result["error_message"], details={"result": result})

        result = self._result_payload(
            status="submitted",
            preview=preview,
            started_at=started_at,
            external_id=external_id,
            uploader_output=output,
        )
        if external_id and external_id.startswith("BV"):
            result["external_url"] = f"https://www.bilibili.com/video/{external_id}"
        self._write_result(result_path, result)
        return result

    def _load_bundle(self, package_dir: Path) -> tuple[dict[str, Any], dict[str, Any]]:
        root = self._bundle_root(package_dir)
        if not root.is_dir():
            raise BilibiliPublishError("package_not_found", f"Publish package directory is missing: {package_dir}")
        supporting_dir = self._supporting_dir(root)
        metadata_path = supporting_dir / "metadata.json"
        copy_path = supporting_dir / "bilibili.json"
        if not metadata_path.is_file() or not copy_path.is_file():
            raise BilibiliPublishError("package_incomplete", "metadata.json and bilibili.json are required.")
        return self._load_json(metadata_path), self._load_json(copy_path)

    def _bundle_root(self, package_dir: Path) -> Path:
        if package_dir.name in {"publish_package", "supporting_files"}:
            return package_dir.parent
        return package_dir

    def _publish_dir(self, package_dir: Path) -> Path:
        root = self._bundle_root(package_dir)
        nested = root / "publish_package"
        return nested if nested.is_dir() else root

    def _supporting_dir(self, package_dir: Path) -> Path:
        root = self._bundle_root(package_dir)
        nested = root / "supporting_files"
        return nested if nested.is_dir() else root

    def _content_gate(
        self,
        package_dir: Path,
        metadata: dict[str, Any],
        copy: dict[str, Any],
        *,
        title_index: int,
    ) -> list[str]:
        blockers: list[str] = []
        publish_dir = self._publish_dir(package_dir)
        supporting_dir = self._supporting_dir(package_dir)
        publish_required_files = [
            "final_video.mp4",
            "cover.png",
        ]
        supporting_required_files = [
            "cover_manifest.json",
            "script.txt",
            "qa_report.json",
            "subtitle_audio_sync_report.json",
            "render_report.json",
            "sources.json",
            "copy_compliance_report.json",
            "fact_check_quality_gate.json",
            "safety_review.json",
        ]
        for filename in publish_required_files:
            if not (publish_dir / filename).is_file():
                blockers.append(f"missing_required_file:{filename}")
        for filename in supporting_required_files:
            if not (supporting_dir / filename).is_file():
                blockers.append(f"missing_required_file:{filename}")

        title_options = copy.get("title_options") or []
        if not (0 <= title_index < len(title_options)):
            blockers.append("invalid_title_index")
        else:
            title = str(title_options[title_index]).strip()
            if not title:
                blockers.append("empty_bilibili_title")
            publish_date = str(metadata.get("publish_date") or "")[:10]
            if publish_date:
                parts = publish_date.split("-")
                chinese_date = f"{int(parts[0])}年{int(parts[1])}月{int(parts[2])}日" if len(parts) == 3 else ""
                if publish_date not in title and chinese_date not in title:
                    blockers.append("bilibili_title_missing_publish_date")

        live_copy_report = ComplianceCopyChecker().check("bilibili", copy)
        blockers.extend(f"live_copy_compliance:{item}" for item in live_copy_report.get("blocking_errors") or [])

        if (supporting_dir / "qa_report.json").is_file():
            qa = self._load_json(supporting_dir / "qa_report.json")
            blockers.extend(f"video_qa:{item}" for item in (qa.get("blocking_errors") or []))
            bili_fit = (qa.get("platform_fit") or {}).get("bilibili") or {}
            blockers.extend(f"bilibili_fit:{item}" for item in (bili_fit.get("blocking_errors") or []))

        if (supporting_dir / "copy_compliance_report.json").is_file():
            copy_report = self._load_json(supporting_dir / "copy_compliance_report.json")
            if copy_report.get("overall_status") != "passed":
                blockers.append("copy_compliance_not_passed")
            blockers.extend(f"copy_compliance:{item}" for item in (copy_report.get("blocking_errors") or []))

        if (supporting_dir / "fact_check_quality_gate.json").is_file():
            gate = self._load_json(supporting_dir / "fact_check_quality_gate.json")
            if gate.get("status") != "passed":
                blockers.append("fact_check_quality_gate_not_passed")

        if (supporting_dir / "safety_review.json").is_file():
            safety = self._load_json(supporting_dir / "safety_review.json")
            if safety.get("overall_status") == "blocked" or safety.get("status") == "blocked":
                blockers.append("safety_review_blocked")

        if (supporting_dir / "sources.json").is_file():
            sources_payload = self._load_json_value(supporting_dir / "sources.json")
            sources = sources_payload.get("sources") if isinstance(sources_payload, dict) else sources_payload
            if not isinstance(sources, list) or not sources:
                blockers.append("source_disclosure_empty")

        if (supporting_dir / "subtitle_audio_sync_report.json").is_file():
            sync = self._load_json(supporting_dir / "subtitle_audio_sync_report.json")
            if sync.get("status") != "passed":
                blockers.append("subtitle_audio_sync_not_passed")
            if sync.get("precise_word_alignment") is not True:
                blockers.append("subtitle_precise_word_alignment_missing")
            blockers.extend(f"subtitle_sync:{item}" for item in (sync.get("blocking_errors") or []))

        if (supporting_dir / "render_report.json").is_file():
            render = self._load_json(supporting_dir / "render_report.json")
            if render.get("subtitles_burned") is not True:
                blockers.append("subtitles_not_burned")
            if render.get("automatic_publishing") is not False:
                blockers.append("render_report_automatic_publishing_must_be_false")

        if (supporting_dir / "cover_manifest.json").is_file():
            cover_manifest = self._load_json(supporting_dir / "cover_manifest.json")
            headline = "".join(str(item) for item in (cover_manifest.get("headline_lines") or []))
            chinese_count = len(re.findall(r"[\u4e00-\u9fff]", headline))
            ascii_count = len(re.findall(r"[A-Za-z]", headline))
            if not headline or (ascii_count >= 3 and ascii_count > chinese_count):
                blockers.append("cover_headline_not_natural_chinese")
            if cover_manifest.get("bottom_fine_print") is not False:
                blockers.append("cover_bottom_fine_print_must_be_hidden")
            publish_date = str(metadata.get("publish_date") or "")[:10]
            if publish_date and str(cover_manifest.get("publish_date") or "")[:10] != publish_date:
                blockers.append("cover_publish_date_mismatch")

        if (supporting_dir / "script.txt").is_file():
            script = (supporting_dir / "script.txt").read_text(encoding="utf-8")
            readability = ScriptReadabilityQA().review(script, target_min=0, target_max=180)
            blockers.extend(f"script_readability:{item}" for item in readability.get("blocking_errors") or [])
        return list(dict.fromkeys(blockers))

    def _configuration_blockers(self, tid: int | None) -> list[str]:
        blockers: list[str] = []
        if not self._env_bool("TRUMPPLUS_BILIBILI_UPLOAD_ENABLED", False):
            blockers.append("bilibili_upload_not_enabled")
        binary = self._configured_binary()
        if not self._resolve_binary(binary):
            blockers.append("biliup_binary_not_found")
        cookie_file = self._cookie_file()
        if cookie_file is None:
            blockers.append("bilibili_cookie_file_not_configured")
        elif not cookie_file.is_file():
            blockers.append("bilibili_cookie_file_missing")
        if not (tid or self._env_int("TRUMPPLUS_BILIBILI_TID")):
            blockers.append("bilibili_tid_required")
        return blockers

    def _build_command(
        self,
        package_dir: Path,
        copy: dict[str, Any],
        *,
        tid: int,
        title_index: int,
        copyright: int,
        source: str | None,
    ) -> list[str]:
        binary = self._resolve_binary(self._configured_binary())
        cookie_file = self._cookie_file()
        if not binary or cookie_file is None:
            raise BilibiliPublishError("uploader_not_configured", "biliup and its cookie file must be configured.")
        publish_dir = self._publish_dir(package_dir)
        video_path = (publish_dir / str(copy.get("video_path") or "final_video.mp4")).resolve()
        cover_path = (publish_dir / str(copy.get("cover_path") or "cover.png")).resolve()
        titles = copy.get("title_options") or []
        tags = [str(item).strip() for item in (copy.get("tags") or []) if str(item).strip()]
        command = [
            binary,
            "--user-cookie",
            str(cookie_file.resolve()),
            "upload",
            str(video_path),
            "--title",
            str(titles[title_index]),
            "--desc",
            str(copy.get("description") or ""),
            "--tag",
            ",".join(tags[:10]),
            "--tid",
            str(tid),
            "--cover",
            str(cover_path),
            "--copyright",
            str(copyright),
        ]
        if copyright == 2 and source:
            command.extend(["--source", source])
        submit_api = str(self.env.get("TRUMPPLUS_BILIBILI_SUBMIT_API", "")).strip()
        if submit_api:
            command.extend(["--submit", submit_api])
        return command

    def _configured_binary(self) -> str:
        return str(self.env.get("TRUMPPLUS_BILIBILI_UPLOADER_BIN", "biliup")).strip() or "biliup"

    def _resolve_binary(self, binary: str) -> str | None:
        if "/" in binary:
            path = Path(binary).expanduser()
            return str(path.resolve()) if path.is_file() and os.access(path, os.X_OK) else None
        return self.which(binary)

    def _cookie_file(self) -> Path | None:
        raw = str(self.env.get("TRUMPPLUS_BILIBILI_COOKIE_FILE", "")).strip()
        return Path(raw).expanduser() if raw else None

    def _env_bool(self, key: str, default: bool) -> bool:
        raw = self.env.get(key)
        if raw is None:
            return default
        return str(raw).strip().lower() in {"1", "true", "yes", "on"}

    def _env_int(self, key: str) -> int | None:
        raw = str(self.env.get(key, "")).strip()
        if not raw:
            return None
        try:
            value = int(raw)
        except ValueError:
            return None
        return value if value > 0 else None

    def _sanitized_output(self, output: str) -> str:
        cookie_file = self._cookie_file()
        sanitized = output
        if cookie_file:
            for value in {str(cookie_file), str(cookie_file.expanduser()), str(cookie_file.expanduser().resolve())}:
                sanitized = sanitized.replace(value, "[credential-file]")
        sanitized = re.sub(r"(?im)^(cookie|set-cookie)\s*:\s*.*$", r"\1: [redacted]", sanitized)
        for key in ["SESSDATA", "bili_jct", "DedeUserID", "DedeUserID__ckMd5", "access_token", "refresh_token"]:
            sanitized = re.sub(
                rf"(?i)({re.escape(key)}\s*[=:]\s*)[^\s,;\"'}}]+",
                r"\1[redacted]",
                sanitized,
            )
        return sanitized[-8000:]

    def _external_id(self, output: str) -> str | None:
        match = re.search(r"\b(BV[0-9A-Za-z]{10})\b", output)
        if match:
            return match.group(1)
        match = re.search(r"\b(av\d+)\b", output, flags=re.IGNORECASE)
        return match.group(1) if match else None

    def _result_payload(
        self,
        *,
        status: str,
        preview: dict[str, Any],
        started_at: str,
        external_id: str | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        uploader_output: str = "",
    ) -> dict[str, Any]:
        return {
            "status": status,
            "provider": "biliup_cli",
            "brief_id": preview.get("brief_id"),
            "title": preview.get("title"),
            "tid": preview.get("tid"),
            "external_id": external_id,
            "external_url": None,
            "started_at": started_at,
            "finished_at": self._now(),
            "automatic_publishing": False,
            "explicit_confirmation_received": True,
            "error_code": error_code,
            "error_message": error_message,
            "uploader_output": uploader_output,
        }

    def _write_result(self, path: Path, result: dict[str, Any]) -> None:
        path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    def _load_json(self, path: Path) -> dict[str, Any]:
        payload = self._load_json_value(path)
        if not isinstance(payload, dict):
            raise BilibiliPublishError("invalid_package_json", f"{path.name} must contain a JSON object.")
        return payload

    def _load_json_value(self, path: Path) -> Any:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise BilibiliPublishError("invalid_package_json", f"Cannot read valid JSON from {path.name}.") from exc
        return payload

    def _now(self) -> str:
        return datetime.now(timezone.utc).isoformat()
