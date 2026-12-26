# Housing pipeline and deployment runbook

This supersedes the old monthly cron, GitHub refresh schedule, and direct DuckDB
write instructions. Code is implemented locally; starting Docker, configuring the
VPS, and running the first production refresh are separate rollout steps.

## Dagster and the warehouse

The `housing_refresh` job contains seven assets: Price Paid release, HPI release,
rent release, candidate warehouse, dbt models, validated warehouse, and published
warehouse. Source requests have two retries with exponential delays. One job runs
at a time, with an additional filesystem lock shared by maintenance and deployment.
The daily schedule is 08:00 Europe/London and **starts disabled** for initial setup.

The first run downloads the complete Price Paid file (approximately 5 GB), plus
HPI and ONS rents. It reconciles the historical warehouse instead of treating a
single monthly delta as a complete catch-up. Subsequent runs use conditional HTTP
requests and hashes, apply transaction additions/changes/deletions, and skip a
rebuild if neither the data nor transformation code changed. Missing or unreliable
release dates, skipped monthly publications, or an explicit repair request trigger
a full reconciliation. Original files are archived under content-addressed S3 keys.

Budget at least 20 GB free disk for the initial download and build; the downloader
requires the larger of 4 GB or four times the HTTP content length. Actual storage
needs depend on the expanded database and retained snapshots. This is more data
than the existing partial local warehouse. Keep the legacy database until the first
publication has been checked.

DuckDB is limited to 1 GB of memory (`DUCKDB_MEMORY_LIMIT` in `.env` overrides it) and
spills to disk beyond that. The `dagster-code` container is capped at 2.5 GB, so an
oversized refresh fails by itself instead of affecting other services on the server.
On the full history, a refresh peaks at about 1.7 GB with this limit and 2.2 GB with 1.5 GB,
at the same speed. The load runs in its own process, so if it is killed the run is still
recorded as failed. The next refresh clears any large files a killed run left behind.

Each run builds `data/work/<run-id>/candidate.duckdb`, executes real `dbt build`
(models and tests), verifies app tables/columns/nonempty data, and checks the file's
checksum before publication. `data/current.json` is replaced atomically. Streamlit
pins that snapshot for each page execution and keys cached data by snapshot path.
Failed runs leave the active snapshot untouched. Missing databases fail validation;
production checks cannot silently pass by skipping tests.

Snapshots are immutable. Cleanup keeps the current and previous snapshots, the
newest three snapshots, and everything younger than seven days. Older work folders
and snapshots are pruned under the writer lock at the next run. Raw S3 archives are
not deleted by this application. Dagster's database and log volume need normal
backup/retention management. Re-run the **complete job** after a failure, not an
individual asset: temporary downloads and candidate files are deliberately removed
at run teardown; dbt diagnostic logs are retained for seven days.

## First setup / migration

1. Remove only the old housing refresh entry from the VPS crontab. GitHub's refresh
   workflow is now manual submission only; Dagster owns the daily schedule.
2. Preserve the existing VPS `.env` and add `DAGSTER_POSTGRES_PASSWORD` with a unique
   value. AWS archive credentials/bucket are required; normal AWS credential-chain
   authentication is also supported. `.env.example` lists the supported settings.
3. Back up the existing DuckDB file. Verify disk/memory capacity before the initial
   full reconciliation. PostgreSQL stores orchestration metadata; DuckDB still
   stores housing data.
4. For a manual first installation from this checkout, run:

   ```bash
   docker compose up -d --build --wait --wait-timeout 240
   ```

   The app can continue reading the legacy database read-only while Dagster builds
   its first snapshot. The daemon, code service and PostgreSQL have no public ports;
   the administrative UI is bound to `127.0.0.1:3100`.
5. Open an SSH tunnel from your computer and visit `http://localhost:3100`:

   ```bash
   ssh -L 3100:127.0.0.1:3100 victor@YOUR_VPS_HOST
   ```

6. In Dagster, launch `housing_refresh`. Check every asset, the dbt log and the app.
   Then enable `daily_housing_refresh`. No app restart is needed when data publishes.
   Missing source links fail explicitly; verified URLs can be supplied using the
   overrides in `.env.example`. Discovery was last checked against the live
   publisher pages on 26 December 2026.

To request a rebuild or a full transaction repair, use Launchpad configuration:

```yaml
resources:
  runtime:
    config:
      force_rebuild: true
      reconcile_price_paid: true
```

## Local development

```bash
pip install -r requirements-dev.txt
mkdir -p .dagster data
export PYTHONPATH="$PWD/london_housing"
export DAGSTER_HOME="$PWD/.dagster"
export WAREHOUSE_DIR="$PWD/data"
dotenv -f .env run -- dagster dev -m orchestration.definitions
```

Start Streamlit in another terminal with the same `WAREHOUSE_DIR`. Local Dagster
uses its default local metadata store; the production Compose configuration uses
PostgreSQL. Source assets perform real downloads/S3 uploads when launched. Tests
use synthetic files and mocked network/archive operations instead:

```bash
cd london_housing
python -m pytest -q
```

## CI and deployment

CI runs on pushes and pull requests with read-only repository permissions. The
`tests` job installs the production dependency families on Python 3.11 and tests
the app, source parsing, real dbt builds, safe publication, rollback, and the Bash
deployment script using simulated infrastructure. The `containers` job builds both
images, checks dependencies, then starts PostgreSQL, the Dagster services and
Streamlit together. No production credentials or datasets are required. Test and
service logs are retained as GitHub Actions artifacts for 14 days. Require both
jobs in branch protection for `main`.

Deployment runs only after successful CI for a **push to this repository's main**,
never a pull-request workflow. Configure these GitHub secrets:

| Secret | Purpose |
| --- | --- |
| `VPS_HOST`, `VPS_USER` | Existing SSH endpoint |
| `VPS_SSH_KEY` | Deployment private key |
| `VPS_KNOWN_HOSTS` | Verified OpenSSH known-host entries for that endpoint |

Verify the host key through a trusted connection/provider console when configuring
`VPS_KNOWN_HOSTS`. The workflows enforce strict host-key checking; they do not trust
an unverified key fetched during deployment. Application/AWS/PostgreSQL secrets
remain in the server `.env`, which deployment no longer overwrites.

The server needs Git, Docker Compose with `up --wait` support, Bash, curl, tar and
`flock`. It must be able to fetch the repository using its existing Git credentials.
The default project path remains `~/housing-app/London-housing-analytics`; the
default Compose project name is `london-housing-analytics`. Confirm it matches
`docker compose ls` before migrating, or set `HOUSING_COMPOSE_PROJECT` on the server.

`scripts/deploy.sh` fetches main and refuses superseded commits. It archives the
exact tested SHA into `.deploy/releases/<sha>` without modifying the checkout,
builds SHA-tagged app/pipeline images, validates Dagster definitions, then waits up
to ten minutes for the warehouse lock. It validates the actual published database
with the new code before activation. Initial migration may use explicitly labelled
schema-only legacy validation until Dagster has published its first snapshot.

Only after services pass health checks is `.deploy/current` updated. Failed
activation restores the previously recorded images and Compose configuration.
The first deployment has no recorded release to restore automatically, so validate
the initial migration interactively. Code rollback does not roll back PostgreSQL
migrations; changes to the Dagster/PostgreSQL versions require a separately planned
metadata backup/upgrade. Old images/releases are retained rather than pruned during
deployment. Direct dependency versions are pinned; the server rebuilds from the
tested source SHA, rather than pulling an image artifact built by CI.

After a managed deployment, use its recorded Compose definition (not a stale
checkout's definition):

```bash
cd ~/housing-app/London-housing-analytics
release=$(cat .deploy/current)
bash ".deploy/releases/$release/scripts/production-compose.sh" ps
bash ".deploy/releases/$release/scripts/production-compose.sh" logs --tail 100 dagster-code
```

The manual GitHub **Refresh Data** action submits `housing_refresh` to this deployed
instance. A green submission workflow means the job was queued; follow completion
in Dagster. Failed scheduled runs remain visible there and the app reports the
latest refresh failure. External email/Slack notifications are not configured.

## Recovery

Use the managed Compose wrapper above (or plain `docker compose` before the first
managed deployment) with these commands:

```bash
# Read the publication manifest or validate the current warehouse.
docker compose exec -T dagster-code python -m orchestration.cli status
docker compose exec -T dagster-code python -m orchestration.cli validate

# Atomically return to the preceding validated data snapshot.
docker compose exec -T dagster-code python -m orchestration.cli rollback

# Apply the same seven-day retention policy on demand.
docker compose exec -T dagster-code python -m orchestration.cli prune
```

If the server or `dagster-code` stops during a refresh, Dagster keeps showing that run as
started and later runs wait behind it until the four-hour limit. To clear it sooner,
terminate the run in the Dagster UI and choose the force option (mark as canceled
immediately). The published snapshot is unaffected.

A source/schema/dbt failure requires fixing the cause and launching the full job
again. Review `data/work/<run-id>/dbt.log` and Dagster events. Never run the old
ingestion scripts against a published file. Keep the `data` directory and named
Dagster/PostgreSQL volumes when restarting; do not use `docker compose down -v`
on production.
