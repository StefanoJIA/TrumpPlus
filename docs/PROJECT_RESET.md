# TrumpPlus Reset Baseline

Reset date: 2026-11-26

This repository keeps the reusable product and production workflow. It does not keep collected news, downloaded post media, generated episode visuals, databases, logs, rendered videos, or upload packages.

## Preserved In Git

- Application, database migrations, API, renderer, scheduler, and tests.
- Source and compliance policies.
- Stable TP+ branding and generic cover portraits under `app/assets/`.
- Date-folder packaging, subtitle/audio synchronization, and QA logic.
- macOS launchd and Ubuntu systemd deployment files.
- `automation_kit/` for unattended server runs and gated Bilibili browser preparation.
- `.codex/skills/trumpplus-daily/` for the project-specific operating workflow.
- Small synthetic fixtures required by tests.

## Runtime Data Excluded From Git

```text
data/media/
data/generated_visuals/
data/*.db
data/*.sqlite3
exports/
logs/
.browser/
```

Clear them with:

```bash
bash scripts/reset_runtime_data.sh
```

To also remove PostgreSQL and Redis Docker volumes:

```bash
bash scripts/reset_runtime_data.sh --with-volumes
```

## Known Issues And Next Work

1. `TrumpPlusStyleGuide` still contains legacy date/topic-specific writing branches from earlier episodes. Replace them with a data-driven Chinese explainer before treating the writing layer as fully generic.
2. Bilibili browser upload is UI automation and can break when the creator page changes. It is prepare-only by default and requires a manual login profile.
3. YouTube upload is not implemented. Keep generated YouTube metadata as a package artifact until an OAuth uploader and private/draft safety gate are tested.
4. Edge TTS and fresh-source collection depend on external network availability. A failed fresh collection must block production rather than reuse an old episode.
5. Docker was not running during the 2026-11-26 reset, so any existing Docker volumes on this Mac were not removed. Run the volume reset command after Docker starts if those records must also be erased.

## Repository Rule

Before committing, run `git status --ignored --short` and confirm that no `.env`, cookie file, browser profile, database, downloaded media, rendered video, or publish package is staged.
