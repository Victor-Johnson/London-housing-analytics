#!/usr/bin/env bash
# Executed over SSH by the successful-CI workflow. Never changes the server checkout.
set -Eeuo pipefail

# CI pipes this file into `bash -s`. The braces make Bash read all of it before running
# anything, and children get no stdin; otherwise `compose exec` swallows the remaining lines.
{
exec </dev/null

revision=${1:?A tested commit SHA is required}
[[ "$revision" =~ ^[0-9a-f]{40}$ ]] || { echo "Invalid commit SHA" >&2; exit 2; }
project=${HOUSING_DEPLOY_DIR:-"$HOME/housing-app/London-housing-analytics"}
cd "$project"
project=$(pwd -P)
[[ -f .env ]] || { echo "Provision the server .env before deploying" >&2; exit 2; }
git fetch --no-tags origin main
if [[ "$revision" != "$(git rev-parse origin/main)" ]]; then
    echo "Skipping a superseded commit; only the current main tip may deploy."
    exit 0
fi

mkdir -p "$project/.deploy/releases" "$project/data"
release="$project/.deploy/releases/$revision"
if [[ ! -d "$release" ]]; then
    temporary=$(mktemp -d "$project/.deploy/releases/.prepare-XXXXXX")
    git archive "$revision" | tar -x -C "$temporary"
    mv "$temporary" "$release"
fi

export HOUSING_IMAGE_TAG="$revision"
export HOUSING_RELEASE_DIR="$release"
export HOUSING_ENV_FILE="$project/.env"
export COMPOSE_PROJECT_NAME=${HOUSING_COMPOSE_PROJECT:-london-housing-analytics}
compose() {
    docker compose --project-directory "$project" --env-file "$project/.env" \
        -f "$HOUSING_RELEASE_DIR/docker-compose.yml" "$@"
}

compose config --quiet
docker build --target app -t "london-housing-app:$revision" "$release"
docker build --target pipeline -t "london-housing-pipeline:$revision" "$release"
docker run --rm --network none "london-housing-pipeline:$revision" python -c \
    'from dagster import Definitions; from orchestration.definitions import defs; Definitions.validate_loadable(defs)'

# Share the same Linux filesystem lock as Dagster. No live writer can overlap activation.
[[ -e "$project/data/refresh.lock" ]] || touch "$project/data/refresh.lock"
exec 9<"$project/data/refresh.lock"
flock -w 600 9 || { echo "Refresh is still active; no services were changed. Retry this deployment later." >&2; exit 75; }

# Readiness is stronger than HTTP health: the new code must accept the actual warehouse.
docker run --rm --network none \
    -v "$project/data:/data:ro" -v "$project/london_housing:/legacy:ro" \
    -e WAREHOUSE_DIR=/data -e DB_PATH=/legacy/london_housing.duckdb \
    "london-housing-pipeline:$revision" python -m orchestration.cli validate --allow-legacy

previous=""
if [[ -f "$project/.deploy/current" ]]; then
    read -r previous < "$project/.deploy/current"
    [[ "$previous" =~ ^[0-9a-f]{40}$ ]] || { echo "Invalid deployment marker" >&2; exit 2; }
fi
activated=0
recover() {
    result=$?
    trap - ERR
    if [[ "$activated" == 1 && -n "$previous" ]]; then
        echo "Deployment failed; restoring previously healthy images and Compose configuration." >&2
        export HOUSING_IMAGE_TAG="$previous"
        export HOUSING_RELEASE_DIR="$project/.deploy/releases/$previous"
        compose up -d --no-build --remove-orphans --wait --wait-timeout 180 || \
            echo "Automatic rollback failed; inspect Docker and Dagster logs." >&2
    elif [[ "$activated" == 1 ]]; then
        echo "First deployment failed; no recorded release exists for automatic code rollback." >&2
    fi
    exit "$result"
}
trap recover ERR
activated=1
compose up -d --no-build --remove-orphans --wait --wait-timeout 180
curl --fail --silent --show-error --max-time 10 http://127.0.0.1:8501/_stcore/health >/dev/null
curl --fail --silent --show-error --max-time 10 http://127.0.0.1:3000/server_info >/dev/null
compose exec -T dagster-daemon dagster-daemon liveness-check
printf '%s\n' "$revision" > "$project/.deploy/current.tmp"
mv "$project/.deploy/current.tmp" "$project/.deploy/current"
activated=0
echo "Deployed tested commit $revision. Previous images and snapshots have been retained."
exit 0
}
