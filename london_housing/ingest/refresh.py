"""Compatibility entrypoint: submit a Dagster refresh, never modify the live database."""
import argparse
import os
from pathlib import Path
import subprocess
import sys

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="Validate the published snapshot without refreshing")
    args = parser.parse_args()
    if args.dry_run:
        from orchestration.cli import main as maintenance
        sys.argv = [sys.argv[0], "validate"]
        maintenance()
    else:
        if not os.getenv("DAGSTER_HOME"):
            raise SystemExit("Run this inside dagster-code, or launch housing_refresh from the Dagster UI.")
        subprocess.run(["dagster", "job", "launch", "-w", str(PROJECT.parent / "docker/dagster/workspace.yaml"), "-j", "housing_refresh"],
                       cwd=PROJECT, check=True)


if __name__ == "__main__":
    main()
