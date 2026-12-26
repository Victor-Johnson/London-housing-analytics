"""Launch `housing_refresh` as a whole; transient candidates never cross runs."""

import os
import shutil
from datetime import datetime, timezone
from pathlib import Path

from dagster import (
    AssetExecutionContext, AssetSelection, Backoff, DefaultScheduleStatus, Definitions, MetadataValue,
    RetryPolicy, ScheduleDefinition, asset, define_asset_job, in_process_executor, resource,
)

from orchestration import pipeline, sources
from warehouse import atomic_json, read_manifest


@resource(config_schema={"force_rebuild": bool, "reconcile_price_paid": bool})
def runtime(context):
    root = Path(os.getenv("WAREHOUSE_DIR", str(pipeline.PROJECT.parent / "data"))).resolve()
    with pipeline.warehouse_lock(root):
        pipeline.prune(root)
        work = root / "work" / context.run.run_id
        work.mkdir(parents=True, exist_ok=True)
        state = {"root": root, "work": work, "previous": read_manifest(root), "completed": False,
                 **context.resource_config}
        status = {"run_id": context.run.run_id, "started_at": datetime.now(timezone.utc).isoformat(), "status": "running"}
        atomic_json(root / "last_refresh.json", status)
        try:
            yield state
        finally:
            atomic_json(root / "last_refresh.json", {**status,
                        "finished_at": datetime.now(timezone.utc).isoformat(),
                        "status": "succeeded" if state["completed"] else "failed"})
            # Keep dbt diagnostic logs, but not large temporary downloads or failed databases.
            for path in work.iterdir():
                if path.is_file() and path.name != "dbt.log":
                    path.unlink(missing_ok=True)
                elif path.name == "candidate.duckdb.tmp" and path.is_dir():
                    shutil.rmtree(path)


RETRY = RetryPolicy(max_retries=2, delay=30, backoff=Backoff.EXPONENTIAL)


@asset(required_resource_keys={"runtime"}, retry_policy=RETRY, group_name="sources")
def price_paid_release(context: AssetExecutionContext) -> dict:
    state = context.resources.runtime
    previous = state["previous"].get("sources", {}).get("price_paid", {})
    monthly = sources.archive_release("price_paid", sources.download_release(
        "price_paid", sources.discover_pp(), state["work"], previous))
    reconcile = state["reconcile_price_paid"] or pipeline.needs_reconciliation(previous, monthly)
    if reconcile:
        context.log.info("Reconciling from the complete Price Paid file (first run, requested repair or release gap).")
        full = sources.archive_release("price_paid_full", sources.download_release(
            "price_paid_full", sources.discover_pp(full=True), state["work"]))
        if monthly.get("last_modified") and full.get("last_modified"):
            monthly_date = pipeline.parsedate_to_datetime(monthly["last_modified"])
            full_date = pipeline.parsedate_to_datetime(full["last_modified"])
            if (full_date.year, full_date.month) < (monthly_date.year, monthly_date.month):
                raise ValueError("Complete Price Paid file is behind the monthly update; wait for publication to finish")
        # Ensure the monthly marker didn't advance while the full file downloaded.
        confirmation = sources.download_release("pp_confirmation", monthly["url"], state["work"], monthly)
        if confirmation["changed"]:
            raise RuntimeError("Price Paid publication changed during reconciliation; retry the complete refresh")
        monthly = {**monthly, "local_path": full["local_path"], "s3_uri": full["s3_uri"], "changed": True,
                   "baseline": {k: v for k, v in full.items() if k not in ("local_path", "changed")}}
    result = {**monthly, "mode": "full" if reconcile else "delta", "reconciled": True}
    context.add_output_metadata({"changed": result["changed"], "mode": result["mode"], "sha256": result["sha256"]})
    return result


def fetch_source(context, name, discover):
    state = context.resources.runtime
    previous = state["previous"].get("sources", {}).get(name, {})
    release = sources.archive_release(name, sources.download_release(name, discover(), state["work"], previous))
    context.add_output_metadata({"changed": release["changed"], "sha256": release["sha256"], "url": MetadataValue.url(release["url"])})
    return release


@asset(required_resource_keys={"runtime"}, retry_policy=RETRY, group_name="sources")
def hpi_release(context: AssetExecutionContext) -> dict:
    return fetch_source(context, "hpi", sources.discover_hpi)


@asset(required_resource_keys={"runtime"}, retry_policy=RETRY, group_name="sources")
def rents_release(context: AssetExecutionContext) -> dict:
    return fetch_source(context, "rents", sources.discover_rents)


@asset(required_resource_keys={"runtime"}, group_name="warehouse")
def candidate_warehouse(context: AssetExecutionContext, price_paid_release: dict, hpi_release: dict, rents_release: dict) -> dict:
    state = context.resources.runtime
    result = pipeline.build_candidate(state["root"], state["work"], state["previous"],
        {"price_paid": price_paid_release, "hpi": hpi_release, "rents": rents_release}, state["force_rebuild"])
    context.add_output_metadata({"unchanged": result["unchanged"], "source_metrics": MetadataValue.json(result.get("metrics", {}))})
    return result


@asset(required_resource_keys={"runtime"}, group_name="warehouse")
def dbt_models(context: AssetExecutionContext, candidate_warehouse: dict) -> dict:
    pipeline.run_dbt(candidate_warehouse, context.resources.runtime["work"])
    return candidate_warehouse


@asset(required_resource_keys={"runtime"}, group_name="warehouse")
def validated_warehouse(context: AssetExecutionContext, dbt_models: dict) -> dict:
    if dbt_models["unchanged"]:
        return dbt_models
    path = Path(dbt_models["path"])
    counts = pipeline.validate_snapshot(path)
    context.add_output_metadata({"table_counts": MetadataValue.json(counts)})
    return {**dbt_models, "validated_sha256": pipeline.file_digest(path)}


@asset(required_resource_keys={"runtime"}, group_name="warehouse")
def published_warehouse(context: AssetExecutionContext, validated_warehouse: dict) -> dict:
    state = context.resources.runtime
    result = pipeline.publish(state["root"], validated_warehouse, context.run.run_id)
    state["completed"] = True
    context.add_output_metadata({"snapshot": result["snapshot"], "unchanged": validated_warehouse["unchanged"]})
    return result


refresh_job = define_asset_job(
    "housing_refresh", selection=AssetSelection.assets(price_paid_release, hpi_release, rents_release, candidate_warehouse,
                                                       dbt_models, validated_warehouse, published_warehouse), executor_def=in_process_executor,
    config={"resources": {"runtime": {"config": {"force_rebuild": False, "reconcile_price_paid": False}}}},
    tags={"dagster/max_runtime": "14400"},
)
daily_refresh = ScheduleDefinition(job=refresh_job, cron_schedule="0 8 * * *", execution_timezone="Europe/London",
                                  name="daily_housing_refresh", default_status=DefaultScheduleStatus.STOPPED)
defs = Definitions(assets=[price_paid_release, hpi_release, rents_release, candidate_warehouse,
                           dbt_models, validated_warehouse, published_warehouse],
                   jobs=[refresh_job], schedules=[daily_refresh], resources={"runtime": runtime})
