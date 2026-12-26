"""Exercise the real deployment script with fake infrastructure commands."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "deploy.sh"
NEW = "a" * 40
OLD = "b" * 40


@pytest.fixture
def deployment(tmp_path):
    project = tmp_path / "project"
    binaries = tmp_path / "bin"
    binaries.mkdir()
    for revision in (NEW, OLD):
        release = project / ".deploy" / "releases" / revision
        release.mkdir(parents=True)
        (release / "docker-compose.yml").write_text("services: {}\n")
    (project / ".env").write_text("TEST_CONFIGURATION=preserve-me\n")
    (project / ".deploy" / "current").write_text(OLD + "\n")
    calls = tmp_path / "calls.jsonl"
    stub = f"#!{sys.executable}\n" + '''
import json, os, pathlib, sys
command = pathlib.Path(sys.argv[0]).name
args = sys.argv[1:]
tag = os.environ.get("HOUSING_IMAGE_TAG", "")
with open(os.environ["DEPLOY_CALLS"], "a") as handle:
    handle.write(json.dumps({"command": command, "args": args, "tag": tag}) + "\\n")
stage = os.environ.get("FAIL_STAGE")
if command == "git" and args[0] == "rev-parse":
    print(os.environ["TEST_MAIN_SHA"])
if command == "docker":
    # Like the real CLI, `compose exec` consumes stdin unless it is redirected.
    if "exec" in args:
        sys.stdin.read()
    if stage == "preflight" and "orchestration.cli" in args:
        sys.exit(42)
    if stage == "activate" and "up" in args and tag == os.environ["NEW_SHA"]:
        sys.exit(43)
if command == "curl" and stage == "health":
    sys.exit(44)
if command == "flock" and stage == "lock":
    sys.exit(1)
'''
    for command in ("git", "docker", "curl", "flock"):
        path = binaries / command
        path.write_text(stub)
        path.chmod(0o755)

    def run(stage="", main=NEW):
        env = {**os.environ, "HOUSING_DEPLOY_DIR": str(project), "DEPLOY_CALLS": str(calls),
               "TEST_MAIN_SHA": main, "NEW_SHA": NEW, "FAIL_STAGE": stage,
               "PATH": str(binaries) + os.pathsep + os.environ["PATH"]}
        # Production pipes the script over SSH, so exercise the same `bash -s` invocation.
        result = subprocess.run(["bash", "-s", "--", NEW], input=SCRIPT.read_text(), env=env, text=True, capture_output=True)
        history = [json.loads(line) for line in calls.read_text().splitlines()]
        return result, history
    return project, run


def test_deploy_uses_tested_revision_and_preserves_configuration(deployment):
    project, run = deployment
    result, calls = run()
    assert result.returncode == 0, result.stderr
    assert (project / ".deploy/current").read_text().strip() == NEW
    assert (project / ".env").read_text() == "TEST_CONFIGURATION=preserve-me\n"
    build = [c for c in calls if c["command"] == "docker" and "build" == c["args"][0]]
    assert len(build) == 2 and all(NEW in " ".join(c["args"]) for c in build)
    assert not any("pull" in c["args"] or "checkout" in c["args"] for c in calls if c["command"] == "git")


@pytest.mark.parametrize("stage", ["preflight", "lock"])
def test_failure_before_activation_leaves_services_untouched(deployment, stage):
    project, run = deployment
    result, calls = run(stage)
    assert result.returncode != 0
    assert (project / ".deploy/current").read_text().strip() == OLD
    assert not any("up" in c["args"] for c in calls)


@pytest.mark.parametrize("stage", ["activate", "health"])
def test_failed_activation_rolls_back_to_previous_images(deployment, stage):
    project, run = deployment
    result, calls = run(stage)
    assert result.returncode != 0
    activations = [c["tag"] for c in calls if c["command"] == "docker" and "up" in c["args"]]
    assert activations == [NEW, OLD]
    assert (project / ".deploy/current").read_text().strip() == OLD


def test_superseded_commit_never_builds_or_deploys(deployment):
    project, run = deployment
    result, calls = run(main="c" * 40)
    assert result.returncode == 0
    assert not any(c["command"] == "docker" for c in calls)
    assert (project / ".deploy/current").read_text().strip() == OLD


def test_first_deployment_failure_does_not_claim_a_healthy_release(deployment):
    project, run = deployment
    (project / ".deploy/current").unlink()
    result, _ = run("health")
    assert result.returncode != 0
    assert not (project / ".deploy/current").exists()
    assert "no recorded release" in result.stderr
