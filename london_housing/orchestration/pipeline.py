"""Refresh operations; only candidate files are writable until publication."""

import csv
import fcntl
import hashlib
import multiprocessing
import os
import shutil
import subprocess
import time
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from contextlib import contextmanager
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

import duckdb
from openpyxl import load_workbook

from warehouse import atomic_json, manifest_path, read_manifest


PROJECT = Path(__file__).resolve().parents[1]
PP_COLUMNS = {
    "transaction_id": "VARCHAR", "price": "BIGINT", "date_of_transfer": "TIMESTAMP",
    **{name: "VARCHAR" for name in ("postcode", "property_type", "old_new", "duration", "paon", "saon",
                                  "street", "locality", "town_city", "district", "county", "ppd_category_type", "record_status")},
}
RENT_COLUMNS = ["Time period", "Area code", "Area name", "Region or country name", "Rental price",
                "Rental price one bed", "Rental price two bed", "Rental price three bed", "Rental price four or more bed",
                "Rental price detached", "Rental price semidetached", "Rental price terraced", "Rental price flat maisonette"]
HPI_COLUMNS = ["Date", "RegionName", "AreaCode", "AveragePrice", "Index", "IndexSA", "1m%Change", "12m%Change",
               "SalesVolume", "DetachedPrice", "SemiDetachedPrice", "TerracedPrice", "FlatPrice", "FTBPrice", "FOOPrice",
               "CashPrice", "MortgagePrice", "NewPrice", "OldPrice"]
REQUIRED_COLUMNS = {
    "fct_transactions": ["transaction_id", "price", "date_of_transfer", "district", "county", "postcode", "property_type", "ppd_category_type", "record_status"],
    "fct_price_index": ["transfer_month", "district", "county", "avg_price", "median_price", "transaction_count", "mom_change_pct"],
    "fct_rents": ["time_period", "district", "region_name", "rental_price", "rental_price_one_bed", "rental_price_two_bed", "rental_price_three_bed", "rental_price_four_or_more_bed"],
    "dim_location": ["district"],
}


def connect(path: Path, read_only: bool = False):
    """Bound memory on the shared server; larger operations spill to disk."""
    return duckdb.connect(str(path), read_only=read_only, config={
        "memory_limit": os.getenv("DUCKDB_MEMORY_LIMIT", "1000MB"), "threads": 2, "preserve_insertion_order": False})


@contextmanager
def warehouse_lock(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    with (root / "refresh.lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("Another refresh or rollback holds the warehouse lock") from exc
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def isolated(function, *args):
    """Run memory-heavy work in a child process.

    If the system kills it for using too much memory, the run survives to record the failure
    and clean up, instead of staying "started" with nothing behind it.
    """
    with ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn")) as pool:
        try:
            return pool.submit(function, *args).result()
        except BrokenProcessPool as exc:
            raise RuntimeError(f"{function.__name__} was killed, most likely for running out of memory; "
                               "see DUCKDB_MEMORY_LIMIT in OPERATIONS.md") from exc


def clear_work(work: Path):
    """Keep dbt diagnostic logs, but not large downloads, candidate databases or DuckDB spill files."""
    for path in work.iterdir():
        if path.is_file() and path.name != "dbt.log":
            path.unlink(missing_ok=True)
        elif path.name == "candidate.duckdb.tmp" and path.is_dir():
            shutil.rmtree(path)


def code_version() -> str:
    digest = hashlib.sha256()
    files = [PROJECT / "dbt_project.yml", PROJECT / "warehouse.py", PROJECT / "app/queries.py", PROJECT / "app/area_queries.py"]
    files += list((PROJECT / "models").rglob("*.sql")) + list((PROJECT / "models").rglob("*.yml"))
    files += list((PROJECT / "models").rglob("*.yaml")) + list((PROJECT / "orchestration").glob("*.py"))
    for path in sorted(files):
        digest.update(str(path.relative_to(PROJECT)).encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def prune(root: Path, retention_days: int = 7) -> int:
    """Called under the writer lock; preserve current, previous and the newest three snapshots."""
    cutoff = time.time() - retention_days * 86400
    # Holding the lock means no refresh is running, so files left here belong to one that was killed.
    for work in (root / "work").glob("*"):
        if work.is_dir() and not work.is_symlink():
            if work.stat().st_mtime < cutoff:
                shutil.rmtree(work)
            else:
                clear_work(work)
    manifest = read_manifest(root)
    if not manifest:
        return 0
    snapshots = sorted((root / "snapshots").glob("*.duckdb"), key=lambda p: p.stat().st_mtime, reverse=True)
    protected = {manifest.get("snapshot"), manifest.get("previous")}
    protected.update(str(path.relative_to(root)) for path in snapshots[:3])
    removed = 0
    for path in snapshots:
        if str(path.relative_to(root)) not in protected and path.stat().st_mtime < cutoff:
            path.unlink()
            path.with_suffix(".json").unlink(missing_ok=True)
            removed += 1
    return removed


def needs_reconciliation(previous: dict, current: dict) -> bool:
    """Unknown baseline, missing HTTP dates or skipped publication months require a full snapshot."""
    if not previous.get("reconciled"):
        return True
    try:
        before = parsedate_to_datetime(previous["last_modified"])
        after = parsedate_to_datetime(current["last_modified"])
    except (KeyError, TypeError, ValueError):
        return True
    gap = (after.year - before.year) * 12 + after.month - before.month
    return gap not in (0, 1)


def parse_rents(source: Path, destination: Path) -> int:
    """Locate columns by name, not worksheet row number or HTML attribute order."""
    workbook = load_workbook(source, read_only=True, data_only=True)
    count = 0
    try:
        sheet = workbook["Table 1"]
        indexes = None
        with destination.open("w", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(RENT_COLUMNS)
            for row in sheet.iter_rows(values_only=True):
                if indexes is None:
                    header = [str(value).strip() if value is not None else "" for value in row]
                    if set(RENT_COLUMNS).issubset(header):
                        indexes = [header.index(name) for name in RENT_COLUMNS]
                    continue
                values = [row[i] if i < len(row) else None for i in indexes]
                if str(values[1]).startswith(("E06", "E07", "E08", "E09", "W06")):
                    writer.writerow(values)
                    count += 1
        if indexes is None or not count:
            raise ValueError("PIPR workbook has no valid header or local-authority rows")
    finally:
        workbook.close()
    return count


def check_columns(con, table: str, columns: list[str]):
    actual = {row[0] for row in con.execute(f'DESCRIBE "{table}"').fetchall()}
    missing = set(columns) - actual
    if missing:
        raise ValueError(f"{table} missing required columns: {sorted(missing)}")


def load_transactions(con, release: dict):
    # Explicit 16-column contract; malformed rows fail instead of being skipped.
    con.execute("CREATE OR REPLACE TEMP TABLE incoming_pp AS SELECT *, ? AS _source_file, current_timestamp AS _loaded_at "
                "FROM read_csv(?, header=false, columns=" + repr(PP_COLUMNS) + ")",
                [release["s3_uri"], release["local_path"]])
    invalid = con.execute("""SELECT count(*) FROM incoming_pp WHERE transaction_id IS NULL
        OR record_status IS NULL OR record_status NOT IN ('A','C','D')
        OR (record_status <> 'D' AND (price IS NULL OR date_of_transfer IS NULL))""").fetchone()[0]
    duplicate = con.execute("SELECT count(*) - count(DISTINCT transaction_id) FROM incoming_pp").fetchone()[0]
    if invalid or duplicate or con.execute("SELECT count(*) FROM incoming_pp").fetchone()[0] == 0:
        raise ValueError("Price Paid release is empty, invalid, or has ambiguous duplicate transaction IDs")
    if release["mode"] == "full":
        con.execute("CREATE OR REPLACE TABLE raw_transactions AS SELECT * FROM incoming_pp WHERE record_status <> 'D'")
    else:
        con.execute("DELETE FROM raw_transactions WHERE transaction_id IN (SELECT transaction_id FROM incoming_pp)")
        con.execute("INSERT INTO raw_transactions BY NAME SELECT * FROM incoming_pp WHERE record_status <> 'D'")


def load_snapshot(con, table: str, release: dict, work: Path):
    path = Path(release["local_path"])
    if table == "raw_rents":
        path = work / "rents-normalized.csv"
        parse_rents(Path(release["local_path"]), path)
        types = {name: ("TIMESTAMP" if name == "Time period" else "DOUBLE" if name.startswith("Rental price") else "VARCHAR") for name in RENT_COLUMNS}
        con.execute("CREATE OR REPLACE TABLE raw_rents AS SELECT *, ? AS _source_file, current_timestamp AS _loaded_at "
                    "FROM read_csv(?, header=true, types=" + repr(types) + ", nullstr=['','[x]','[c]','[z]','..',':'])",
                    [release["s3_uri"], str(path)])
        check_columns(con, table, RENT_COLUMNS)
    else:
        con.execute("CREATE OR REPLACE TABLE raw_hpi AS SELECT * EXCLUDE (Date), "
                    "try_strptime(Date, ['%Y-%m-%d','%d/%m/%Y','%Y-%m-%d %H:%M:%S'])::DATE AS Date, "
                    "? AS _source_file, current_timestamp AS _loaded_at FROM read_csv(?, header=true, types={'Date':'VARCHAR'}, sample_size=-1)",
                    [release["s3_uri"], str(path)])
        check_columns(con, table, HPI_COLUMNS)


def source_metrics(path: Path) -> dict:
    metrics = {}
    with connect(path, read_only=True) as con:
        for name, table, column, keys in (
            ("price_paid", "raw_transactions", "date_of_transfer", "transaction_id"),
            ("hpi", "raw_hpi", "Date", '"Date", "AreaCode"'),
            ("rents", "raw_rents", "Time period", '"Time period", "Area code"'),
        ):
            count, latest, missing = con.execute(f'SELECT count(*), max("{column}"), count(*) FILTER (WHERE "{column}" IS NULL) FROM {table}').fetchone()
            duplicate = con.execute(f"SELECT count(*) FROM (SELECT {keys} FROM {table} GROUP BY {keys} HAVING count(*) > 1)").fetchone()[0]
            if not count or latest is None or missing or duplicate:
                raise ValueError(f"{table}: empty data, missing periods or duplicate keys")
            metrics[name] = {"rows": count, "latest_period": latest.isoformat()}
    return metrics


def build_candidate(root: Path, work: Path, previous: dict, releases: dict, force=False) -> dict:
    version = code_version()
    if previous and not force and previous.get("code_version") == version and not any(r["changed"] for r in releases.values()):
        return {"unchanged": True, "snapshot": previous["snapshot"]}
    candidate = work / "candidate.duckdb"
    if candidate.exists():
        candidate.unlink()
    if previous:
        existing = manifest_path(root, previous)
        if shutil.disk_usage(root).free < existing.stat().st_size * 3:
            raise RuntimeError("Not enough free disk space for a candidate and rebuilt marts")
        shutil.copy2(existing, candidate)
    with connect(candidate) as con:
        con.execute("BEGIN TRANSACTION")
        try:
            for name, release in releases.items():
                if not release["changed"]:
                    continue
                if name == "price_paid":
                    load_transactions(con, release)
                else:
                    load_snapshot(con, "raw_" + name, release, work)
            con.execute("COMMIT")
            con.execute("CHECKPOINT")
        except Exception:
            con.execute("ROLLBACK")
            raise
    metrics = source_metrics(candidate)
    for name, values in metrics.items():
        old = previous.get("metrics", {}).get(name, {})
        if old.get("latest_period") and values["latest_period"] < old["latest_period"]:
            raise ValueError(f"{name} regressed to an older data period")
    return {"unchanged": False, "path": str(candidate), "metrics": metrics, "code_version": version,
            "sources": {key: {k: v for k, v in value.items() if k not in ("local_path", "changed", "mode")}
                        for key, value in releases.items()}}


def run_dbt(candidate: dict, work: Path):
    if candidate["unchanged"]:
        return
    env = {**os.environ, "DB_PATH": candidate["path"], "DBT_SEND_ANONYMOUS_USAGE_STATS": "false"}
    with (work / "dbt.log").open("w") as log:
        process = subprocess.run(["dbt", "build", "--project-dir", str(PROJECT), "--profiles-dir", str(PROJECT.parent / "docker"),
                                  "--target-path", str(work / "dbt-target"), "--log-path", str(work / "dbt-logs")],
                                 env=env, stdout=log, stderr=subprocess.STDOUT, timeout=7200)
    if process.returncode:
        raise RuntimeError(f"dbt build failed; see {work / 'dbt.log'}")


def validate_snapshot(path: Path, check_deletions: bool = True) -> dict:
    with connect(path, read_only=True) as con:
        counts = {}
        for table, columns in REQUIRED_COLUMNS.items():
            check_columns(con, table, columns)
            count = con.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            if not count:
                raise ValueError(f"Required app table {table} is empty")
            counts[table] = count
        if check_deletions and con.execute("SELECT count(*) FROM fct_transactions WHERE record_status = 'D'").fetchone()[0]:
            raise ValueError("Deleted transactions leaked into the app mart")
    return counts


def file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def publish(root: Path, candidate: dict, run_id: str) -> dict:
    if candidate["unchanged"]:
        return read_manifest(root)
    path = Path(candidate["path"])
    if path != root / "work" / run_id / "candidate.duckdb":
        raise ValueError("Only this run's candidate may be published; launch the complete refresh job")
    if not candidate.get("validated_sha256") or file_digest(path) != candidate["validated_sha256"]:
        raise ValueError("Candidate has not passed validation or changed after validation")
    previous = read_manifest(root)
    snapshots = root / "snapshots"
    snapshots.mkdir(exist_ok=True)
    target = snapshots / f"{run_id}.duckdb"
    with path.open("rb") as handle:
        os.fsync(handle.fileno())
    os.replace(path, target)
    manifest = {"snapshot": str(target.relative_to(root)), "run_id": run_id,
                "published_at": datetime.now(timezone.utc).isoformat(), "previous": previous.get("snapshot"),
                **{k: candidate[k] for k in ("code_version", "metrics", "sources", "validated_sha256")}}
    atomic_json(target.with_suffix(".json"), manifest)
    atomic_json(root / "current.json", manifest)
    return manifest


def rollback(root: Path) -> dict:
    with warehouse_lock(root):
        current = read_manifest(root)
        previous = current.get("previous")
        if not previous:
            raise ValueError("No previous snapshot is available")
        path = manifest_path(root, {"snapshot": previous})
        import json
        restored = json.loads(path.with_suffix(".json").read_text())
        validate_snapshot(path)
        if file_digest(path) != restored["validated_sha256"]:
            raise ValueError("Rollback snapshot failed its checksum check")
        restored["previous"] = current["snapshot"]
        atomic_json(root / "current.json", restored)
        return restored
