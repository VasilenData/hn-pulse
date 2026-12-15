"""Observe the published Pages export independently of extraction and dbt.

Severity ladder. From 9 November to 14 December 2026 GitHub created 82 of 288
scheduled pipeline runs (docs/operations/scheduler-coverage-2026-12-15.json), so a
missed slot is routine, not an incident:

- fresh: source and export are newer than 6 hours.
- overdue: older than 6 hours. With --recover, the monitor dispatches one catch-up
  pipeline run (or finds one already queued or running) and the job passes with a
  warning, unless the last completed pipeline run failed.
- breach: older than 24 hours. A catch-up is still requested, but the job fails.
- unavailable: the export could not be read or its timestamps are invalid.

A failed observation is unavailable, not proof that publication stopped. The
monitor never extracts data, runs dbt or writes files; its only write is a
workflow_dispatch request for the existing pipeline.
"""
import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import requests

DEFAULT_URL = "https://vasilendata.github.io/hn-pulse/data.json"
API = "https://api.github.com"
PIPELINE_WORKFLOW = "pipeline.yml"
ACTIVE_STATES = {"queued", "in_progress", "waiting", "requested", "pending"}


def timestamp(value):
    if not isinstance(value, str):
        raise ValueError("missing timestamp")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamp must include a timezone")
    return parsed


def assess(payload, now=None, max_age_hours=6, breach_hours=24):
    now = now or datetime.now(timezone.utc)
    report = {"checked_at": now.isoformat(), "max_age_hours": max_age_hours, "breach_hours": breach_hours}
    try:
        generated = timestamp(payload["generated_at"])
        newest = timestamp(payload["quality"]["newest_snapshot_at"])
        ages = {"publication_age_hours": (now - generated).total_seconds() / 3600,
                "source_age_hours": (now - newest).total_seconds() / 3600}
        if min(ages.values()) < -5 / 60:
            raise ValueError("timestamp is more than five minutes in the future")
        report.update(ages)
        report.update(generated_at=generated.isoformat(), newest_snapshot_at=newest.isoformat())
        oldest = max(ages.values())
        if oldest > breach_hours:
            report["status"] = "breach"
        elif oldest > max_age_hours:
            report["status"] = "overdue"
        else:
            report["status"] = "fresh"
    except (ValueError, TypeError, KeyError, OverflowError) as error:
        report.update(status="unavailable", reason=f"Invalid publication timestamps: {error}")
    return report


def observe(url=DEFAULT_URL, now=None):
    try:
        with requests.get(url, timeout=(5, 15), headers={"Cache-Control": "no-cache"}) as response:
            response.raise_for_status()
            report = assess(response.json(), now=now)
    except (requests.RequestException, ValueError) as error:
        report = {"checked_at": (now or datetime.now(timezone.utc)).isoformat(),
                  "status": "unavailable", "reason": f"Could not observe published export: {type(error).__name__}"}
    report["url"] = url
    return report


def recover(report, repo, token, http=requests, ref="main"):
    """Request one catch-up pipeline run for an overdue or breached export."""
    if report["status"] not in {"overdue", "breach"}:
        return report
    if not (repo and token):
        report["recovery"] = {"action": "skipped", "reason": "no repository token"}
        return report
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    base = f"{API}/repos/{repo}/actions/workflows/{PIPELINE_WORKFLOW}"
    try:
        listed = http.get(f"{base}/runs", params={"per_page": 10}, headers=headers, timeout=(5, 15))
        listed.raise_for_status()
        runs = listed.json().get("workflow_runs", [])
        completed = [run for run in runs if run.get("status") == "completed"]
        if completed:
            report["last_pipeline_run"] = {"id": completed[0].get("id"),
                                           "conclusion": completed[0].get("conclusion"),
                                           "created_at": completed[0].get("created_at")}
        active = [run for run in runs if run.get("status") in ACTIVE_STATES]
        if active:
            report["recovery"] = {"action": "already_running", "run_id": active[0].get("id")}
            return report
        sent = http.post(f"{base}/dispatches", json={"ref": ref}, headers=headers, timeout=(5, 15))
        if sent.status_code != 204:
            raise requests.HTTPError(f"dispatch returned HTTP {sent.status_code}")
        report["recovery"] = {"action": "dispatched", "workflow": PIPELINE_WORKFLOW, "ref": ref}
    except (requests.RequestException, ValueError) as error:
        report["recovery"] = {"action": "dispatch_failed", "reason": f"{type(error).__name__}: {error}"[:200]}
    return report


def exit_code(report):
    """0 when fresh, or overdue with a catch-up in flight and no failed pipeline run."""
    status = report["status"]
    if status == "fresh":
        return 0
    if status != "overdue":
        return 1
    recovering = report.get("recovery", {}).get("action") in {"dispatched", "already_running"}
    pipeline_failed = report.get("last_pipeline_run", {}).get("conclusion") == "failure"
    return 0 if recovering and not pipeline_failed else 1


def annotation(report):
    age = max(report.get("publication_age_hours", 0), report.get("source_age_hours", 0))
    action = report.get("recovery", {}).get("action", "none")
    if report["status"] == "fresh":
        return None
    if exit_code(report) == 0:
        return f"::warning title=Missed schedule recovered::Export is {age:.1f} h old; catch-up run {action}."
    return f"::error title=Publication {report['status']}::Export age {age:.1f} h; recovery {action}."


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=DEFAULT_URL)
    parser.add_argument("--output", type=Path, default=Path("monitor-status.json"))
    parser.add_argument("--recover", action="store_true",
                        help="dispatch one catch-up pipeline run when the export is overdue")
    args = parser.parse_args()
    report = observe(args.url)
    if args.recover:
        report = recover(report, os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_TOKEN"))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report))
    note = annotation(report)
    if note:
        print(note)
    return exit_code(report)


if __name__ == "__main__":
    raise SystemExit(main())
