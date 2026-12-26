"""Local maintenance commands; production scheduling belongs to Dagster."""

import argparse
import json
import os
from pathlib import Path

from orchestration.pipeline import PROJECT, prune, rollback, validate_snapshot, warehouse_lock
from warehouse import manifest_path, read_manifest


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["status", "validate", "rollback", "prune"])
    parser.add_argument("--allow-legacy", action="store_true", help="Allow schema-only validation of DB_PATH before the first Dagster publication")
    args = parser.parse_args()
    root = Path(os.getenv("WAREHOUSE_DIR", str(PROJECT.parent / "data"))).resolve()
    if args.command == "rollback":
        result = rollback(root)
    elif args.command == "prune":
        with warehouse_lock(root):
            result = {"snapshots_removed": prune(root)}
    elif args.command == "validate":
        manifest = read_manifest(root)
        if not manifest:
            if not args.allow_legacy or not os.getenv("DB_PATH"):
                raise SystemExit("No published snapshot. Run housing_refresh first.")
            result = {"legacy_unreconciled": True, "tables": validate_snapshot(Path(os.environ["DB_PATH"]), check_deletions=False)}
        else:
            result = validate_snapshot(manifest_path(root, manifest))
    else:
        result = read_manifest(root)
    print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    main()
