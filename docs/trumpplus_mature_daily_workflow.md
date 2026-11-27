# Trump Plus Mature Daily Workflow

This document describes the target production workflow for the daily Trump Plus program.

The current system already supports automated collection, source review, video generation, platform package output, and reminder notifications. The next mature stage adds a publish-adapter layer for platforms that provide safe, authorized upload paths.

## Goals

- Produce one date-based daily episode folder for every run.
- Collect fresh source material before the China morning publishing window.
- Generate all publish assets: script, cover, final video, subtitles, source files, QA reports, and platform copy.
- Keep clear compliance records without making the main video look like a watermarked draft.
- Support future migration from a local Mac to an Ubuntu server.
- Keep upload adapters isolated so Bilibili, YouTube, and future platforms can be enabled or disabled independently.

## Non-Negotiable Boundaries

- No automatic political persuasion or voting guidance.
- No Trump voice clone, public-figure voice impersonation, lip-sync, or fake screenshots.
- No direct Truth Social scraper bypassing login walls, anti-bot controls, CAPTCHA, or terms of service.
- No unauthorized news photos.
- Publishing must use authorized platform capability only.
- If an upload adapter is disabled or credentials are missing, the system still produces a manual package and sends a reminder.

## Daily Schedule

Recommended timezone: `Asia/Shanghai`.

| Stage | Suggested time | Purpose |
| --- | ---: | --- |
| Collect | 07:00 | Pull allowlisted feeds and media into the local review queue once before production. |
| Cutoff | 07:01 | Send the cutoff notice after the single daily collection pass. |
| Auto review | 07:05 | Approve real, non-empty, non-mock source items and reject unsafe or duplicate entries. |
| Video build | 07:30 | Select topics, write script, build visuals, render MP4, package platform assets. |
| QA notice | 07:45 | Notify the editor with video path, cover path, package path, and blockers. |
| Optional publish | after QA | Upload only through enabled, authorized platform adapters. |

Current local command:

```bash
TRUMPPLUS_AUTOMATION_TIMEZONE=Asia/Shanghai \
TRUMPPLUS_SOURCE_TIMEZONE=America/New_York \
TRUMPPLUS_EPISODES_PER_DAY=1 \
./scripts/trumpplus_daily_once.sh
```

Long-running scheduler:

```bash
python -m app.jobs.trumpplus_automation
```

Print resolved schedule:

```bash
python -m app.jobs.trumpplus_automation --print-schedule
```

## Pipeline

### 1. Source Collection

Entry point:

```text
app.jobs.trumpplus_automation.collect_once
app.jobs.truth_monitor_job.run_truth_monitor_job
```

Responsibilities:

- Read allowlisted feed/archive sources.
- Store raw public post references and excerpts.
- Download original media only when available through allowed source paths.
- Write source rows into review queues.
- Avoid mock rows in production selection.

Outputs:

```text
data/media/YYYY-MM-DD/
source_review_items
truth_posts
logs/trumpplus_automation.log
```

### 2. Source Review

Entry point:

```text
app.services.truth_review_automation.run_truth_source_auto_review
```

Rules:

- Approve `truth_fetcher` items only when they contain real text and valid source URLs.
- Reject or skip `mock-*` rows.
- Reject empty text, unsafe content, and duplicate low-value items.
- Preserve source IDs for traceability.

Outputs:

```text
exports/automation/YYYY-MM-DD/auto_review_report.json
```

### 3. Topic Selection And Script

Entry points:

```text
app.jobs.daily_run_orchestrator.run_daily
app.services.trump_plus_style.TrumpPlusStyleGuide
```

Style rules:

- Host angle: `阿普` as the narrator nickname.
- Start with the actual Trump post content and related events.
- Explain what the post said, what happened around it, and why Chinese viewers can understand the weight.
- Avoid asking domestic viewers to track inaccessible foreign documents as the main takeaway.
- Avoid vague speculation and fake certainty.
- Use fact boundaries: `特朗普发帖称`, `原帖声称`, `目前不能直接确认`.
- Keep pronunciation fix: `日更` should be read as `日 geng`.

Outputs:

```text
exports/render_packages/brief_{id}/script.txt
exports/render_packages/brief_{id}/subtitles.srt
exports/render_packages/brief_{id}/subtitles.json
```

### 4. Visual Asset Selection

Entry points:

```text
app.renderers.ffmpeg_renderer.FFMpegRenderer
app.services.social_media_asset_catalog.SocialMediaAssetCatalog
data/generated_visuals/
```

Rules:

- Every main news item needs at least one relevant visual.
- Prefer real source media when safely available.
- When source media is unavailable, use generated editorial visuals clearly treated as illustrative assets.
- Do not use fake social screenshots.
- Do not repeat the same middle-section image throughout the video.
- Keep the TP+ corner logo, but remove constant compliance/source labels from main scenes.
- Put sources and compliance on the ending card and in platform package files.

Episode-specific generated visuals belong in `data/generated_visuals/` and must not be committed. Stable branding and generic cover assets remain under `app/assets/`.

### 5. Video Render

Entry point:

```text
app.renderers.ffmpeg_renderer.FFMpegRenderer
```

Rules:

- Render horizontal 16:9 MP4.
- Use neutral Chinese narrator voice.
- Burn readable Chinese subtitles from `subtitles.srt`.
- Align subtitles using measured TTS segment timing and word boundaries where available.
- Keep subtitles above platform UI-safe lower area.
- Record render status and subtitle burn verification.

Outputs:

```text
exports/final_videos/brief_{id}/final_video.mp4
exports/final_videos/brief_{id}/render_report.json
exports/final_videos/brief_{id}/subtitle_audio_sync_report.json
```

Required QA fields:

```json
{
  "subtitles_burned": true,
  "subtitle_audio_sync_status": "passed",
  "automatic_publishing": false
}
```

### 6. Cover And Date Archive

Entry point:

```text
app.services.published_output_organizer.PublishedOutputOrganizer
```

Date folder:

```text
exports/published/YYYY-MM-DD/
  README.md
  publish_package/
    final_video.mp4
    cover.png
    cover_home_4x3.png
    bilibili_upload_info.txt
  supporting_files/
    bilibili.json
    cover_original.png
    cover_manifest.json
    script.txt
    sources.json
    subtitles.srt
    subtitles.json
    narration_segments.json
    scene_timeline.json
    render_report.json
    qa_report.json
    safety_review.json
    copy_compliance_report.json
    metadata.json
```

Only `publish_package/` is needed for manual upload. `supporting_files/` is for audit, traceability, debugging, and later re-rendering.

Cover rules:

- Large Bilibili-style headline.
- Date included in title and cover.
- `publish_package/cover.png` is the normal 16:9 cover; `publish_package/cover_home_4x3.png` is the Bilibili homepage recommendation cover.
- No bottom tiny compliance text on the cover.
- Subtitle can be large because mobile grid thumbnails are small.
- Cover style should match the Bilibili title topic.

### 7. Platform Package

Entry point:

```text
app.services.platform_package_builder.PlatformPackageBuilder
```

Platform package includes:

- Bilibili title, description, tags, pinned comment, and a single human upload info TXT.
- YouTube title, description, tags, visibility draft.
- Source list and compliance notes.
- QA reports and manual checklist.

This stage produces platform-ready files but does not publish by default.

## Publish Adapter Design

Add a new isolated layer:

```text
app/publishers/
  base.py
  youtube.py
  bilibili.py
  dry_run.py
app/jobs/platform_publish_job.py
```

Recommended interface:

```python
class Publisher:
    platform: str

    def validate_credentials(self) -> dict: ...
    def upload(self, package_dir: Path, *, dry_run: bool = True) -> dict: ...
```

Common upload inputs:

```text
final_video.mp4
cover.png
{platform}.json
sources.json
copy_compliance_report.json
qa_report.json
```

Common safeguards:

- Refuse upload when `manual_publish_only=true` unless `TRUMPPLUS_AUTO_UPLOAD_ENABLED=true`.
- Refuse upload when QA has blocking errors.
- Refuse upload when source or AI/manual-review disclosure is missing.
- Refuse upload when title or description contains blocked wording.
- Log every attempt to `exports/published/YYYY-MM-DD/upload_report.json`.

## YouTube Upload

YouTube should use the official YouTube Data API upload flow.

The adapter should call `videos.insert` with `part=snippet,status` and include:

- `snippet.title`
- `snippet.description`
- `snippet.tags`
- `snippet.categoryId`
- `status.privacyStatus`, default `private` or `unlisted`

Required environment variables:

```env
YOUTUBE_UPLOAD_ENABLED=false
YOUTUBE_CLIENT_SECRETS=/opt/TrumpPlus/secrets/youtube_client_secret.json
YOUTUBE_TOKEN_FILE=/opt/TrumpPlus/secrets/youtube_token.json
YOUTUBE_DEFAULT_PRIVACY=private
```

Production recommendation:

- Upload as `private` first.
- Send Telegram notification with the YouTube Studio URL.
- Human editor reviews title, cover, subtitles, and source disclosure.
- Editor manually switches to public, or a later explicit approval step does that.

Official reference:

- https://developers.google.com/youtube/v3/docs/videos/insert

## Bilibili Upload

TrumpPlus now provides a disabled-by-default `biliup` CLI adapter. It keeps the upload implementation outside the daily scheduler, applies the project QA gates first, requires an admin and the exact confirmation phrase, records every attempt, and prevents an already-submitted package from being sent twice. `biliup` is a third-party project rather than an official Bilibili SDK, so account owners must confirm that its use is acceptable for their account and current platform terms.

Recommended phases:

1. `preview`: inspect content QA, subtitle synchronization, rendered-video flags, credentials, uploader availability, title, cover, and partition id.
2. `confirmed_upload`: an admin submits the package with `confirmation=PUBLISH_TO_BILIBILI`.
3. `audit`: save the sanitized uploader result beside the package and in `platform_publish_attempts`.

Required environment variables:

```env
TRUMPPLUS_BILIBILI_UPLOAD_ENABLED=false
TRUMPPLUS_BILIBILI_UPLOADER_BIN=biliup
TRUMPPLUS_BILIBILI_COOKIE_FILE=/opt/TrumpPlus/secrets/bilibili-cookies.json
TRUMPPLUS_BILIBILI_TID=
TRUMPPLUS_BILIBILI_UPLOAD_TIMEOUT_SECONDS=7200
```

Production caution:

- Do not use CAPTCHA bypass, anti-bot bypass, or fragile DOM click automation.
- Keep the credential file outside the repository and never include it in packages, logs, or API responses.
- Keep `TRUMPPLUS_BILIBILI_UPLOAD_ENABLED=false` until the account owner has completed login and a private test submission.
- Bilibili稿件提交 can still enter platform review before public visibility.
- If browser automation is ever used for an editor-assisted fallback, keep it supervised and fail closed.

Adapter reference:

- https://github.com/biliup/biliup
- https://biliup.github.io/biliup-rs/Guide.html

## Notifications

Current Telegram notification should include:

```text
date
brief_id
video path
cover path
platform package path
QA status
subtitle sync status
upload status per platform
```

Future upload notification:

```text
YouTube: uploaded private / failed / skipped
Bilibili: dry_run package ready / manual_assist ready / uploaded / failed
```

## Ubuntu Server Migration

Recommended server layout:

```text
/opt/TrumpPlus
/opt/TrumpPlus/.venv
/opt/TrumpPlus/.env
/opt/TrumpPlus/secrets/
/opt/TrumpPlus/exports/
/opt/TrumpPlus/logs/
```

Bootstrap:

```bash
sudo apt-get update
sudo apt-get install -y python3.11 python3.11-venv ffmpeg redis-server git
git clone https://github.com/StefanoJIA/TrumpPlus.git /opt/TrumpPlus
cd /opt/TrumpPlus
python3.11 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
```

Systemd:

```bash
sudo cp deploy/trumpplus-automation.service /etc/systemd/system/trumpplus-automation.service
sudo systemctl daemon-reload
sudo systemctl enable trumpplus-automation
sudo systemctl start trumpplus-automation
sudo systemctl status trumpplus-automation
```

macOS LaunchAgent for local daily runs:

```bash
mkdir -p ~/Library/LaunchAgents
cp deploy/com.trumpplus.daily.plist ~/Library/LaunchAgents/com.trumpplus.daily.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.trumpplus.daily.plist
launchctl enable gui/$(id -u)/com.trumpplus.daily
```

The included local LaunchAgent runs once per day at 19:00 macOS local time, which matches 07:00 Asia/Shanghai during U.S. daylight saving time. On Ubuntu, prefer the systemd deployment above and keep `TRUMPPLUS_AUTOMATION_TIMEZONE=Asia/Shanghai`.

Logs:

```bash
journalctl -u trumpplus-automation -f
tail -f logs/trumpplus_automation.log
tail -f logs/trumpplus_launchd.out.log
```

## Environment Checklist

```env
TRUMPPLUS_AUTOMATION_ENABLED=true
TRUMPPLUS_AUTOMATION_TIMEZONE=Asia/Shanghai
TRUMPPLUS_SOURCE_TIMEZONE=America/New_York
TRUMPPLUS_COLLECT_HOUR=7
TRUMPPLUS_COLLECT_MINUTE=0
TRUMPPLUS_CUTOFF_HOUR=7
TRUMPPLUS_CUTOFF_MINUTE=1
TRUMPPLUS_AUTO_REVIEW_HOUR=7
TRUMPPLUS_AUTO_REVIEW_MINUTE=5
TRUMPPLUS_VIDEO_HOUR=7
TRUMPPLUS_VIDEO_MINUTE=30
TRUMPPLUS_REVIEW_HOUR=7
TRUMPPLUS_REVIEW_MINUTE=45
TRUMPPLUS_EPISODES_PER_DAY=1
TRUMPPLUS_TTS_PROVIDER=edge_tts
TRUMPPLUS_TTS_VOICE=neutral_zh_male
TRUMPPLUS_AUTO_UPLOAD_ENABLED=false
YOUTUBE_UPLOAD_ENABLED=false
BILIBILI_UPLOAD_ENABLED=false
```

## Operational Runbook

Daily smoke test:

```bash
python -m app.jobs.trumpplus_automation --run-once daily
```

Check latest package:

```bash
find exports/published -maxdepth 3 -type f | sort
```

Check QA:

```bash
jq '{duration_seconds, subtitles_burned, subtitle_audio_sync_status, scene_count, unique_visual_count}' \
  exports/published/$(date +%F)/supporting_files/render_report.json
```

Clear all runtime news, downloaded media, generated packages, and logs:

```bash
bash scripts/reset_runtime_data.sh
```

Use `bash scripts/reset_runtime_data.sh --with-volumes` only when the Docker database and Redis volumes should also be reset.

## Next Implementation Steps

1. Add `app/publishers/base.py` and `app/publishers/dry_run.py`.
2. Add `app/publishers/youtube.py` using OAuth credentials and default private upload.
3. Add `app/jobs/platform_publish_job.py` gated by `TRUMPPLUS_AUTO_UPLOAD_ENABLED`.
4. Extend Telegram notifications with upload adapter results.
5. Add tests for upload gating, QA blocking, and dry-run package integrity.
6. Keep Bilibili disabled until an authorized upload path is confirmed.
