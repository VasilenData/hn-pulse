# HN Pulse

[![pipeline](https://github.com/VasilenData/hn-pulse/actions/workflows/pipeline.yml/badge.svg)](https://github.com/VasilenData/hn-pulse/actions/workflows/pipeline.yml) [![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE) ![Python 3.11](https://img.shields.io/badge/python-3.11-3670A0.svg)

**HN Pulse turns Hacker News front-page snapshots into tested data and a live dashboard, making freshness and last-run quality easy to check.**

[Live dashboard](https://vasilendata.github.io/hn-pulse/) · [Workflow runs](https://github.com/VasilenData/hn-pulse/actions/workflows/pipeline.yml) · [Full evidence](docs/DETAILS.md)

## Result

- **27 dbt data tests gate publication.** An intentionally incomplete snapshot with a negative score failed checks and stopped publication; dbt skipped the remaining 21 steps ([tests](models/schema.yml)).
- **50 of 52 completed pipeline runs succeeded** ([review](docs/operations-review-2026-11-08.md)).
- **A 6.38-hour stale export was independently detected and publication restored.** A later invocation reopened persistent state and delivered the queued alert before recovery ([review](docs/operations-review-2026-11-12.md)).
- **A controlled email drill verified one alert and one recovery** in the owner-controlled inbox ([drill](docs/email-drill-2026-11-12.json)).
- **GitHub's scheduler created 82 of 288 three-hourly runs (28%) from 9 Nov to 14 Dec.** Median gap between runs: 9.2 h. All 34 red monitor runs in that window were stale-export alerts; 81 of the 82 runs that started succeeded. The monitor now dispatches a catch-up run when the export is over 6 h old and fails only on a pipeline failure or data over 24 h old ([coverage](docs/operations/scheduler-coverage-2026-12-15.json), [monitor](monitor.py)).
- **First live recovery, 15 Dec 2026: a 16.8-hour-old export was republished 47 seconds after the monitor caught it.** The monitor dispatched the pipeline, which passed 114 tests and 33 dbt checks; the next monitor run reported fresh ([evidence](docs/operations/self-healing-first-recovery-2026-12-15.json)).

```mermaid
flowchart LR
    A[Hacker News API] --> B[Python extraction]
    C[GitHub Actions schedule] --> B
    B --> D[Append-only CSV snapshots]
    D --> E[Freshness gate and dbt in DuckDB]
    E --> F{30 dbt tests pass?}
    F -->|Yes| G[JSON export]
    G --> H[GitHub Pages dashboard]
    I["Railway cron (stopped 12 Dec 2026)"] --> J[SQLite incidents and outbox]
    J --> K[Resend alerts]
```

## Run it

```bash
git clone https://github.com/VasilenData/hn-pulse.git
cd hn-pulse
pip install -r requirements.txt
pytest -q
python run_pipeline.py
```

## Decisions

1. **Keep raw snapshots append-only.** Every run adds history that can rebuild the models; the dataset grows with successful runs.
2. **Recover a missed run instead of paging for it.** The dashboard still flags data after 6 hours. Because GitHub drops most scheduled slots, an overdue export makes the monitor dispatch one catch-up pipeline run (never two at once) and pass with a warning; only a failed pipeline run or data over 24 hours old fails the job. The rejected option, loosening the 6-hour target, would hide the finding.
3. **Persist monitor incidents in SQLite.** The outbox keeps failed delivery pending and supports recovery after restarts. Generic SMTP is at-least-once; Resend's deduplication window is 24 hours, so delivery is not claimed to be exactly once.

## Limits

- Small public-data product, not a large-scale throughput benchmark or employer production system.
- GitHub Actions can start late and has no project-specific uptime guarantee. A passing build does not guarantee the next run; dated reviews are observations, not uptime or detection-time guarantees.
- Dashboard freshness uses the reader's device clock, not external alerting. The GitHub monitor shares its scheduler: it can trigger a catch-up only when GitHub runs the monitor itself (96 of 864 hourly slots in the measured window). Network failures are `unavailable`, not proof of stale data; results are not an SLA claim.
- Pull-request checks use committed snapshots with read-only permissions; they do not call the live API or publish. Airflow is local, not the live scheduler. A cloud-warehouse port needs validation of types, models, permissions, and costs.
- The email drill and offline outbox reproduction are controlled exercises, not live incidents; neither changed the live export.

More: [dated monitor limits](docs/INDEPENDENT_MONITOR.md) · [generated lineage](LINEAGE.md) · [current JSON export](docs/data.json)

**Stack:** Python · DuckDB · dbt · GitHub Actions · GitHub Pages · Railway (until 12 Dec 2026) · SQLite · Resend. Apache Airflow is an optional local orchestration example.

[Vasilen Kanchev](https://vasilendata.github.io) · [LinkedIn](https://www.linkedin.com/in/vasilenkanchev/) · Code: [MIT](LICENSE).
