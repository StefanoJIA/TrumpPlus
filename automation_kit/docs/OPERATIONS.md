# TrumpPlus Server Operations

## Daily Run

The normal daily run is:

```bash
bash automation_kit/scripts/server_daily_run.sh
```

It sets the target source date to the current date in `America/New_York`, runs the full existing project workflow, finds the date package, validates it, and optionally prepares the Bilibili upload page.

## Bilibili Upload Policy

Phase 1:

- Produce the standard package.
- Open the Bilibili upload page with a saved browser session.
- Fill title, description, tags, video file, and optionally cover when selectors are configured.
- Human reviews and clicks submit.

Phase 2:

- After several successful dry runs, set `TRUMPPLUS_BILIBILI_AUTO_SUBMIT=true`.
- Run with `--submit` or enable it in a separate uploader service.

Do not store Bilibili username/password in `.env`. Use the persistent browser profile under `.browser/bilibili`.

## Failure Handling

If daily run fails:

```bash
journalctl -u trumpplus-daily.service -n 200 --no-pager
tail -200 logs/trumpplus_daily_$(TZ=America/New_York date +%F).log
```

If upload preparation fails, the package still remains under:

```text
exports/published/YYYY-MM-DD/publish_package/
```

## GitHub Flow

The repository should contain code, config templates, scripts, and docs only. It should not contain generated videos, media cache, `.env`, browser profiles, or login cookies.
