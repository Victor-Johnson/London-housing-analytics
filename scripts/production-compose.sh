#!/usr/bin/env bash
set -Eeuo pipefail
project=${HOUSING_DEPLOY_DIR:-"$HOME/housing-app/London-housing-analytics"}
cd "$project"
project=$(pwd -P)
read -r revision < "$project/.deploy/current"
[[ "$revision" =~ ^[0-9a-f]{40}$ ]] || { echo "Invalid deployment marker" >&2; exit 2; }
export HOUSING_IMAGE_TAG="$revision"
export HOUSING_RELEASE_DIR="$project/.deploy/releases/$revision"
export HOUSING_ENV_FILE="$project/.env"
export COMPOSE_PROJECT_NAME=${HOUSING_COMPOSE_PROJECT:-london-housing-analytics}
exec docker compose --project-directory "$project" --env-file "$project/.env" \
    -f "$HOUSING_RELEASE_DIR/docker-compose.yml" "$@"
