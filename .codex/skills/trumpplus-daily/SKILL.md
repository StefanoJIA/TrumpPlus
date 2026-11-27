---
name: trumpplus-daily
description: Operate, reset, diagnose, or extend the TrumpPlus daily Chinese political-news video workflow and its Bilibili/YouTube-ready publish packages.
---

# TrumpPlus Daily

Work from the repository root. Read `docs/trumpplus_mature_daily_workflow.md` before changing collection, rendering, scheduling, or publishing behavior. Read `docs/PROJECT_RESET.md` when restoring a clean checkout or deciding whether an artifact belongs in Git.

## Invariants

- Use only permitted feeds, public archives, or manually supplied sources. Do not add a direct Truth Social scraper or bypass access controls.
- Keep source IDs and compliance details in trace files and the ending card, not as recurring corner labels.
- Every selected story needs relevant source media or a newly created editorial visual. Never reuse stale episode-specific visuals from Git.
- Narration must explain what Trump posted and the related confirmed event. Avoid filler, inaccessible homework for viewers, and unsupported inference.
- Use a neutral Chinese voice. Do not clone or imitate Trump or another public figure.
- Produce one date folder whose `publish_package/` contains only the final video, two covers, and one Bilibili upload-info TXT. Keep audit files under `supporting_files/`.
- Do not publish unless the user explicitly authorizes the platform action and the corresponding safety gate is enabled.

## Daily Run

1. Verify `.env`, database/Redis availability, allowed source configuration, and network access.
2. Run `python -m app.jobs.trumpplus_automation --run-once daily` or `automation_kit/scripts/server_daily_run.sh` on Ubuntu.
3. Validate the resulting folder with `automation_kit/scripts/validate_publish_package.py`.
4. Inspect the render report, subtitle/audio sync report, source coverage, covers, and sampled early/middle/late frames before any upload.
5. Report the exact package path and any blockers. Do not silently fall back to mock or old content.

## Reset

Run `bash scripts/reset_runtime_data.sh` to remove news databases, downloaded media, generated visuals, exports, and logs while preserving code and test fixtures. Add `--with-volumes` only when Docker state should also be destroyed.

## Deployment

Use `automation_kit/README.md` for Ubuntu setup and the 19:00 America/New_York systemd timer. Browser upload remains prepare-only by default; auto-submit requires the separate environment and CLI gates documented there.
