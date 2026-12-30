from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest
import requests

import monitor

NOW = datetime(2026, 11, 8, 12, tzinfo=timezone.utc)


def payload(generated="2026-11-08T11:00:00+00:00", newest="2026-11-08T10:00:00+00:00"):
    return {"generated_at": generated, "quality": {"newest_snapshot_at": newest}}


def test_fresh_and_boundary_publications():
    assert monitor.assess(payload(), now=NOW)["status"] == "fresh"
    assert monitor.assess(payload(newest="2026-11-08T06:00:00Z"), now=NOW)["status"] == "fresh"


@pytest.mark.parametrize("field", ["generated", "newest"])
def test_old_source_or_old_publication_is_overdue(field):
    report = monitor.assess(payload(**{field: "2026-11-08T05:59:59Z"}), now=NOW)
    assert report["status"] == "overdue"


@pytest.mark.parametrize("value", [None, {}, [], {"quality": None}, payload(newest="invalid"),
                                 payload(newest="2026-11-08T11:00:00"),
                                 payload(newest="2026-11-08T12:06:00Z")])
def test_bad_or_future_timestamps_are_unavailable(value):
    assert monitor.assess(value, now=NOW)["status"] == "unavailable"


def test_network_failure_is_unavailable_not_overdue(monkeypatch):
    monkeypatch.setattr(monitor.requests, "get", Mock(side_effect=requests.Timeout()))
    report = monitor.observe(now=NOW)
    assert report["status"] == "unavailable"
    assert report["checked_at"] == NOW.isoformat()


@pytest.mark.parametrize("offset", [-12, -5, 0, 5.5, 14])
def test_equivalent_timezone_representations_do_not_change_status_or_age(offset):
    instant = NOW - timedelta(hours=2)
    equivalent = instant.astimezone(timezone(timedelta(hours=offset))).isoformat()
    report = monitor.assess(payload(equivalent, equivalent), now=NOW)
    assert report["status"] == "fresh"
    assert report["source_age_hours"] == 2
    assert report["publication_age_hours"] == 2


def test_fixed_export_ages_monotonically_into_overdue():
    observations = [monitor.assess(payload(), now=NOW + timedelta(hours=i)) for i in range(12)]
    assert [r["source_age_hours"] for r in observations] == sorted(r["source_age_hours"] for r in observations)
    statuses = [r["status"] for r in observations]
    first_overdue = statuses.index("overdue")
    assert set(statuses[first_overdue:]) == {"overdue"}


class FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


class FakeGitHub:
    def __init__(self, runs=(), dispatch_status=204, list_status=200):
        self.runs = list(runs)
        self.dispatch_status = dispatch_status
        self.list_status = list_status
        self.calls = []
        self.dispatched = []

    def get(self, url, **kwargs):
        assert url.endswith("/actions/workflows/pipeline.yml/runs")
        self.calls.append("get")
        return FakeResponse(self.list_status, {"workflow_runs": self.runs})

    def post(self, url, json=None, **kwargs):
        assert url.endswith("/actions/workflows/pipeline.yml/dispatches")
        self.calls.append("post")
        self.dispatched.append(json)
        return FakeResponse(self.dispatch_status)


@pytest.mark.parametrize(
    ("data", "expected_status", "expected_calls"),
    [
        pytest.param(
            payload("2026-11-08T10:00:00Z", "2026-11-08T10:00:00Z"),
            "fresh",
            [],
            id="fresh-inside-window",
        ),
        pytest.param(
            payload("2026-11-08T06:00:00Z", "2026-11-08T06:00:00Z"),
            "fresh",
            [],
            id="exactly-at-six-hour-threshold",
        ),
        pytest.param(
            payload("2026-11-08T05:59:59Z", "2026-11-08T05:59:59Z"),
            "overdue",
            ["get", "post"],
            id="one-second-past-threshold",
        ),
        pytest.param(
            {"generated_at": "2026-11-08T11:00:00Z", "quality": {}},
            "unavailable",
            [],
            id="missing-source-timestamp",
        ),
        pytest.param(
            payload("2026-11-08T11:00:00Z", "not-a-timestamp"),
            "unavailable",
            [],
            id="unparseable-source-timestamp",
        ),
    ],
)
def test_catch_up_decision_uses_fixed_time_and_only_recovers_overdue(data, expected_status, expected_calls):
    report = monitor.assess(data, now=NOW)
    github = FakeGitHub()

    report = monitor.recover(report, "owner/hn-pulse", "token", http=github)

    assert report["status"] == expected_status
    assert github.calls == expected_calls
    assert len(github.dispatched) == (1 if expected_status == "overdue" else 0)


def overdue_report(hours=8):
    return monitor.assess(payload(generated=(NOW - timedelta(hours=hours)).isoformat(),
                                  newest=(NOW - timedelta(hours=hours)).isoformat()), now=NOW)


def run(status="completed", conclusion="success", run_id=1):
    return {"id": run_id, "status": status, "conclusion": conclusion, "created_at": "2026-11-08T03:17:00Z"}


def test_export_older_than_a_day_is_a_breach():
    assert overdue_report(hours=25)["status"] == "breach"
    assert overdue_report(hours=23)["status"] == "overdue"


def test_overdue_export_dispatches_one_catch_up_run_and_passes():
    github = FakeGitHub(runs=[run()])
    report = monitor.recover(overdue_report(), "owner/hn-pulse", "token", http=github)
    assert github.dispatched == [{"ref": "main"}]
    assert report["recovery"]["action"] == "dispatched"
    assert monitor.exit_code(report) == 0
    assert monitor.annotation(report).startswith("::warning")


def test_run_already_in_flight_is_not_dispatched_twice():
    github = FakeGitHub(runs=[run(status="in_progress", conclusion=None, run_id=7), run(run_id=6)])
    report = monitor.recover(overdue_report(), "owner/hn-pulse", "token", http=github)
    assert github.dispatched == []
    assert report["recovery"] == {"action": "already_running", "run_id": 7}
    assert monitor.exit_code(report) == 0


def test_failed_last_pipeline_run_is_a_pipeline_fault_not_a_late_start():
    github = FakeGitHub(runs=[run(conclusion="failure")])
    report = monitor.recover(overdue_report(), "owner/hn-pulse", "token", http=github)
    assert report["recovery"]["action"] == "dispatched"
    assert monitor.exit_code(report) == 1


@pytest.mark.parametrize("github", [FakeGitHub(runs=[run()], dispatch_status=403),
                                    FakeGitHub(list_status=500)])
def test_dispatch_or_listing_failure_fails_the_job(github):
    report = monitor.recover(overdue_report(), "owner/hn-pulse", "token", http=github)
    assert report["recovery"]["action"] == "dispatch_failed"
    assert monitor.exit_code(report) == 1


def test_breach_still_requests_a_catch_up_but_fails():
    github = FakeGitHub(runs=[run()])
    report = monitor.recover(overdue_report(hours=30), "owner/hn-pulse", "token", http=github)
    assert github.dispatched == [{"ref": "main"}]
    assert monitor.exit_code(report) == 1
    assert monitor.annotation(report).startswith("::error")


def test_fresh_export_makes_no_api_calls():
    github = FakeGitHub(runs=[run()])
    report = monitor.recover(monitor.assess(payload(), now=NOW), "owner/hn-pulse", "token", http=github)
    assert "recovery" not in report and github.dispatched == []
    assert monitor.exit_code(report) == 0 and monitor.annotation(report) is None


def test_without_a_token_overdue_still_fails():
    report = monitor.recover(overdue_report(), "owner/hn-pulse", None, http=FakeGitHub())
    assert report["recovery"]["action"] == "skipped"
    assert monitor.exit_code(report) == 1


def test_unavailable_export_is_never_recovered_or_passed():
    report = monitor.recover({"status": "unavailable", "checked_at": NOW.isoformat()},
                             "owner/hn-pulse", "token", http=FakeGitHub())
    assert "recovery" not in report
    assert monitor.exit_code(report) == 1
