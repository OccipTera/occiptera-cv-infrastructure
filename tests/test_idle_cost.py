"""Dev costs as little as it can while idle; prod keeps the defaults."""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
# parameter -> (default, which prod uses; dev's value)
SIZES = {"apiMinReplicas": ("1", "0"), "mediaMaxExecutions": ("3", "1"), "playbackMaxExecutions": ("2", "1")}


def _read(*parts: str) -> str:
    return ROOT.joinpath(*parts).read_text(encoding="utf-8")


def test_dev_is_sized_down_and_prod_keeps_the_defaults():
    main, dev, prod = _read("main.bicep"), _read("parameters", "dev.bicepparam"), _read("parameters", "prod.bicepparam")
    for name, (default, in_dev) in SIZES.items():
        assert re.search(rf"^param {name} int = {default}$", main, flags=re.M), f"{name} must default to {default}"
        assert re.search(rf"^param {name} = {in_dev}$", dev, flags=re.M), f"dev must set {name} = {in_dev}"
        assert name not in prod, f"prod must keep the default of {name}"


def test_the_sizes_reach_the_api_and_the_jobs():
    main = _read("main.bicep")
    modules = {name: body for name, body in re.findall(r"^module (\w+) '[^']+' =[^\n]*\{\n(.*?)^\}", main, flags=re.M | re.S)}
    assert "minReplicas: apiMinReplicas" in modules["api"]
    assert "maxExecutions: mediaMaxExecutions" in modules["mediaJob"]
    assert "maxExecutions: playbackMaxExecutions" in modules["playbackJob"]


def test_old_images_are_pruned_after_a_dev_deployment_only():
    workflow = yaml.safe_load(_read(".github", "workflows", "deploy.yml"))
    steps = workflow["jobs"]["deploy"]["steps"]
    names = [step.get("name") for step in steps]
    pruning = [step for step in steps if "prune_registry.py" in step.get("run", "")]
    assert len(pruning) == 1
    assert pruning[0]["if"] == "env.ENVIRONMENT == 'dev'"
    assert "--delete" in pruning[0]["run"]
    # After the deployment, so that the images read as in use are the ones the apps and jobs have now.
    assert names.index(pruning[0]["name"]) > names.index("Deploy")


def test_the_playback_job_outlives_its_copy_limit_by_a_short_margin():
    # #254: a replica that never started working was billed for the whole timeout, so the job must stay short.
    main = _read("main.bicep")
    body = re.search(r"^module playbackJob '[^']+' =[^\n]*\{\n(.*?)^\}", main, flags=re.M | re.S).group(1)
    timeout = int(re.search(r"replicaTimeoutSeconds: (\d+)", body).group(1))
    copy_limit = int(re.search(r"name: 'PLAYBACK_COPY_TIMEOUT_SECONDS', value: '(\d+)'", body).group(1))
    assert timeout <= 3600, "a playback job that hangs must not run for hours"
    assert timeout >= copy_limit + 1200, "the worker needs 20 minutes after the copy limit to report and clean up"
