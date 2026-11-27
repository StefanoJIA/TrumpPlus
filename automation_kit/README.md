# TrumpPlus Ubuntu Automation Kit

This kit is the server-side wrapper for the existing TrumpPlus project. It is designed for an Ubuntu host that can stay powered on for the next few weeks.

## What It Does

- Runs one daily workflow at 19:00 America/New_York by default.
- Uses the existing project pipeline: collect sources, auto-review, generate video, build the standard publish package.
- Validates that the output folder contains only the upload-ready files in `publish_package/`.
- Keeps audit files in `supporting_files/`.
- Optionally opens the Bilibili upload page with a persistent logged-in browser profile and fills upload fields.
- Does not auto-submit unless both an environment flag and CLI flag are enabled.

## Target Output

```text
exports/published/YYYY-MM-DD/
  README.md
  publish_package/
    final_video.mp4
    cover.png
    cover_home_4x3.png
    bilibili_upload_info.txt
  supporting_files/
    script.txt
    sources.json
    render_report.json
    qa_report.json
    ...
```

## Ubuntu Setup

From the full TrumpPlus repository on the Ubuntu host:

```bash
cp automation_kit/config/trumpplus.server.env.example .env
nano .env
bash automation_kit/scripts/install_ubuntu_deps.sh
bash automation_kit/scripts/server_daily_run.sh
sudo bash automation_kit/scripts/install_systemd_timer.sh
```

Check timer:

```bash
systemctl list-timers | grep trumpplus
journalctl -u trumpplus-daily.service -f
```

## Bilibili Login

First install Playwright browser support:

```bash
source .venv/bin/activate
python -m pip install playwright
python -m playwright install chromium
```

Then open the persistent upload browser and log in manually:

```bash
python automation_kit/scripts/bilibili_browser_upload.py --login
```

After login is saved, the daily script can prepare the upload page when enabled:

```bash
TRUMPPLUS_BILIBILI_BROWSER_UPLOAD_ENABLED=true \
python automation_kit/scripts/bilibili_browser_upload.py --package exports/published/YYYY-MM-DD
```

Actual clicking of the submit button is gated by both:

```bash
TRUMPPLUS_BILIBILI_AUTO_SUBMIT=true
python automation_kit/scripts/bilibili_browser_upload.py --package exports/published/YYYY-MM-DD --submit
```

Keep this disabled until the browser flow has been tested several times on the Ubuntu host.

## Low Token Operating Mode

The daily server job should run without a Codex conversation. Codex/ChatGPT should only be used for weekly review, prompt/style improvements, or when QA fails.
