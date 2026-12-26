"""Local maintenance commands; production scheduling belongs to Dagster."""

import argparse
import json
import os
from pathlib import Path

from orchestration.pipeline import PROJECT, rollback, validate_snapshot
from warehouse import manifest_path, read_manifest


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["status", "validate", "rollback"])
    args = parser.parse_args()
    root = Path(os.getenv("WAREHOUSE_DIR", str(PROJECT.parent / "data"))).resolve()
    if args.command == "rollback":
        result = rollback(root)
    elif args.command == "validate":
        manifest = read_manifest(root)
        if not manifest:
            raise SystemExit("No published snapshot. Run housing_refresh first.")
        result = validate_snapshot(manifest_path(root, manifest))
    else:
        result = read_manifest(root)
    print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    main()
