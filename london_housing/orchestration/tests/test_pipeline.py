import csv
import json
import os
import sys
import time
from pathlib import Path

import duckdb
import pytest
from openpyxl import Workbook

from orchestration import pipeline, sources
from orchestration.definitions import defs
from warehouse import atomic_json, current_db_path, pin_snapshot, read_manifest


@pytest.fixture
def releases(tmp_path):
    pp = tmp_path / "pp.csv"
    with pp.open("w", newline="") as handle:
        writer = csv.writer(handle)
        for index in range(40):
            writer.writerow([str(index), 200000 + index, "2026-01-01" if index < 20 else "2026-02-01",
                             "E8 1AA", "T", "N", "F", "1", "", "Road", "", "LONDON", "HACKNEY", "GREATER LONDON", "A", "A"])
    hpi = tmp_path / "hpi.csv"
    with hpi.open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(pipeline.HPI_COLUMNS)
        writer.writerow(["2026-01-01", "Hackney", "E09000012"] + [100] * (len(pipeline.HPI_COLUMNS) - 3))
    rents = tmp_path / "rents.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Table 1"
    sheet.append(["Title"])
    sheet.append(["Notes"])
    sheet.append(["Another note"])
    sheet.append(pipeline.RENT_COLUMNS)
    sheet.append(["2026-01-01", "E09000012", "Hackney", "London"] + [1000] * 9)
    workbook.save(rents)
    return {name: {"local_path": str(path), "url": f"https://example.test/{name}", "sha256": pipeline.file_digest(path),
                   "s3_uri": f"s3://test/{name}", "last_modified": "Wed, 18 Feb 2026 12:00:00 GMT", "changed": True,
                   "mode": "full", "reconciled": True}
            for name, path in [("price_paid", pp), ("hpi", hpi), ("rents", rents)]}


def test_transaction_delta_updates_deletes_and_is_idempotent(releases):
    with duckdb.connect(":memory:") as con:
        pipeline.load_transactions(con, releases["price_paid"])
        path = Path(releases["price_paid"]["local_path"])
        rows = list(csv.reader(path.open()))
        rows[0][1], rows[0][-1] = "300000", "C"
        rows[1][-1] = "D"
        rows[2][0] = "new-id"
        with path.open("w", newline="") as handle:
            csv.writer(handle).writerows(rows[:3])
        delta = {**releases["price_paid"], "mode": "delta"}
        pipeline.load_transactions(con, delta)
        pipeline.load_transactions(con, delta)
        assert con.execute("SELECT price FROM raw_transactions WHERE transaction_id='0'").fetchone()[0] == 300000
        assert con.execute("SELECT count(*) FROM raw_transactions WHERE transaction_id='1'").fetchone()[0] == 0
        assert con.execute("SELECT count(*) FROM raw_transactions").fetchone()[0] == 40


def test_gap_detection():
    previous = {"reconciled": True, "last_modified": "Wed, 18 Feb 2026 12:00:00 GMT"}
    assert not pipeline.needs_reconciliation(previous, {"last_modified": "Wed, 18 Mar 2026 12:00:00 GMT"})
    assert pipeline.needs_reconciliation(previous, {"last_modified": "Mon, 18 May 2026 12:00:00 GMT"})
    assert pipeline.needs_reconciliation({}, previous)
    assert pipeline.needs_reconciliation(previous, {})


def test_killed_child_process_is_reported_as_a_failure():
    with pytest.raises(RuntimeError, match="memory"):
        pipeline.isolated(os._exit, 137)


def test_leftovers_from_a_killed_run_are_cleared_before_any_publication(tmp_path):
    work = tmp_path / "work" / "killed-run"
    (work / "candidate.duckdb.tmp").mkdir(parents=True)
    for name in ("price_paid_full.csv", "candidate.duckdb", "candidate.duckdb.tmp/spill.tmp", "dbt.log"):
        (work / name).write_text("x")
    pipeline.prune(tmp_path)
    assert [path.name for path in work.iterdir()] == ["dbt.log"]


def test_lock_prevents_overlapping_writers(tmp_path):
    with pipeline.warehouse_lock(tmp_path):
        with pytest.raises(RuntimeError, match="lock"):
            with pipeline.warehouse_lock(tmp_path):
                pass


def test_full_dagster_dbt_publish_noop_failure_and_rollback(tmp_path, releases, monkeypatch):
    root = tmp_path / "warehouse"
    monkeypatch.setenv("WAREHOUSE_DIR", str(root))
    monkeypatch.setenv("PATH", str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"])
    monkeypatch.setattr(sources, "discover_pp", lambda full=False: "https://example.test/pp")
    monkeypatch.setattr(sources, "discover_hpi", lambda: "https://example.test/hpi")
    monkeypatch.setattr(sources, "discover_rents", lambda: "https://example.test/rents")
    monkeypatch.setattr(sources, "archive_release", lambda name, release: release)

    def download(name, url, work, previous=None):
        source = "price_paid" if name in ("price_paid", "price_paid_full", "pp_confirmation") else name
        release = releases[source]
        return {**release, "changed": release["sha256"] != (previous or {}).get("sha256")}

    monkeypatch.setattr(sources, "download_release", download)
    job = defs.resolve_job_def("housing_refresh")
    first = job.execute_in_process()
    assert first.success
    original = read_manifest(root)
    assert pipeline.validate_snapshot(root / original["snapshot"])["fct_transactions"] == 40
    assert original["sources"]["price_paid"]["reconciled"]
    with duckdb.connect(str(root / original["snapshot"]), read_only=True) as con:
        assert con.execute("SELECT district, area_code, county FROM dim_district").fetchall() == [("HACKNEY", "E09000012", "GREATER LONDON")]
        assert con.execute("SELECT count(*) FROM dim_date").fetchone()[0] == 365
        assert con.execute("SELECT count(*) FROM fct_transactions JOIN dim_district USING (district) "
                           "JOIN dim_property USING (property_key)").fetchone()[0] == 40
    assert json.loads((root / "last_refresh.json").read_text())["status"] == "succeeded"

    # Identical releases do not rebuild or republish.
    real_dbt = pipeline.run_dbt
    def noop_only(candidate, work):
        assert candidate["unchanged"]
    monkeypatch.setattr(pipeline, "run_dbt", noop_only)
    assert job.execute_in_process().success
    assert read_manifest(root) == original

    # Failed transformations must leave the published manifest byte-for-byte unchanged.
    releases["rents"]["sha256"] = "a-new-release"
    def fail_dbt(candidate, work):
        raise RuntimeError("Simulated dbt failure")
    monkeypatch.setattr(pipeline, "run_dbt", fail_dbt)
    assert not job.execute_in_process(raise_on_error=False).success
    assert read_manifest(root) == original
    assert json.loads((root / "last_refresh.json").read_text())["status"] == "failed"
    assert not list((root / "work").rglob("candidate.duckdb"))

    # A successful later run publishes a new path. Existing page executions stay pinned.
    monkeypatch.setattr(pipeline, "run_dbt", real_dbt)
    with pin_snapshot("unused"):
        pinned = current_db_path("unused")
        assert job.execute_in_process().success
        assert current_db_path("unused") == pinned
    assert current_db_path("unused") != pinned
    restored = pipeline.rollback(root)
    assert restored["snapshot"] == original["snapshot"]


def test_publish_rejects_unvalidated_or_changed_candidate(tmp_path):
    work = tmp_path / "work" / "test-run"
    work.mkdir(parents=True)
    path = work / "candidate.duckdb"
    path.write_bytes(b"unvalidated")
    candidate = {"path": str(path), "unchanged": False}
    with pytest.raises(ValueError, match="validation"):
        pipeline.publish(tmp_path, candidate, "test-run")
    assert not (tmp_path / "current.json").exists()
    candidate["validated_sha256"] = pipeline.file_digest(path)
    path.write_bytes(b"changed after validation")
    with pytest.raises(ValueError, match="changed after validation"):
        pipeline.publish(tmp_path, candidate, "test-run")
    assert not (tmp_path / "current.json").exists()


def test_retention_protects_active_previous_and_recent_snapshots(tmp_path):
    snapshots = tmp_path / "snapshots"
    snapshots.mkdir()
    now = time.time()
    for index in range(6):
        path = snapshots / f"{index}.duckdb"
        path.write_bytes(b"fixture")
        stamp = now - (20 - index) * 86400
        os.utime(path, (stamp, stamp))
    atomic_json(tmp_path / "current.json", {"snapshot": "snapshots/0.duckdb", "previous": "snapshots/1.duckdb"})
    assert pipeline.prune(tmp_path) == 1
    assert {p.stem for p in snapshots.glob("*.duckdb")} == {"0", "1", "3", "4", "5"}


def test_rent_discovery_ignores_attribute_order():
    links = sources.Links('''<a aria-label="Download: 18 February 2026 in xlsx format" class="x" href="/new.xlsx">new</a>
                            <a href="/old.xlsx" aria-label="Download: 21 January 2026 in xlsx format">old</a>''').links
    assert sources.latest_rent_link(links) == "/new.xlsx"


def test_pp_discovery_follows_latest_monthly_page(monkeypatch):
    base = "https://www.gov.uk/government/statistical-data-sets/price-paid-data-"
    csv_url = "https://example.test/pp-monthly-update-new-version.csv"
    pages = {
        sources.PP_PAGE: [base + "december-2025", base + "october-2026", base + "single-file", base + "yearly-file", base + "release-2027"],
        base + "october-2026": [csv_url],
    }
    monkeypatch.delenv("PP_MONTHLY_URL", raising=False)
    monkeypatch.setattr(sources, "get_links", lambda url: [{"href": href} for href in pages[url]])
    assert sources.discover_pp() == csv_url
    pages[sources.PP_PAGE] = [base + "single-file"]
    with pytest.raises(ValueError, match="layout"):
        sources.discover_pp()


def test_identical_redownload_keeps_existing_archive_location(tmp_path, monkeypatch):
    class Response:
        status_code = 200
        headers = {}
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def raise_for_status(self): pass
        def iter_content(self, size): yield b"same bytes"
    monkeypatch.setenv("WAREHOUSE_MIN_FREE_BYTES", "0")
    monkeypatch.setattr(sources.requests, "get", lambda url, **kwargs: Response())
    first = {**sources.download_release("hpi", "https://example.test/old", tmp_path), "s3_uri": "s3://test/hpi"}
    again = sources.download_release("hpi", "https://example.test/new", tmp_path, first)
    assert again["changed"] is False
    assert again["s3_uri"] == "s3://test/hpi"


def test_conditional_download_does_not_rearchive(tmp_path, monkeypatch):
    class Response:
        status_code = 304
        def __enter__(self): return self
        def __exit__(self, *args): pass
    def get(url, **kwargs):
        assert kwargs["headers"]["If-None-Match"] == '"abc"'
        return Response()
    monkeypatch.setattr(sources.requests, "get", get)
    previous = {"url": "https://example.test/file", "sha256": "abc", "etag": '"abc"', "s3_uri": "s3://test/file"}
    result = sources.download_release("rents", previous["url"], tmp_path, previous)
    assert result["changed"] is False
    assert sources.archive_release("rents", result) == result
