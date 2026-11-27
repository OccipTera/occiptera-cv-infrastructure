"""The workflows and the templates agree with each other (they are only exercised for real in Azure)."""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
REUSABLE = ("python-ci.yml", "build-image.yml", "deploy-app.yml", "build-bundle.yml")
IMAGE_VARIABLES = {"API_IMAGE", "MEDIA_IMAGE", "TRACKING_IMAGE", "TRAINING_IMAGE"}


def _load(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def _triggers(workflow: dict) -> dict:
    # YAML 1.1 reads the key ``on`` as the boolean True.
    return workflow.get("on") or workflow.get(True)


def test_every_workflow_is_valid_yaml_with_jobs():
    for path in WORKFLOWS.glob("*.yml"):
        workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert workflow.get("jobs"), f"{path.name} has no jobs"


def test_the_shared_workflows_can_be_called_by_other_repositories():
    for name in REUSABLE:
        assert "workflow_call" in _triggers(_load(name)), f"{name} is not reusable"


def test_the_deploy_pipeline_hands_every_live_image_to_the_templates():
    text = (WORKFLOWS / "deploy.yml").read_text(encoding="utf-8")
    for variable in IMAGE_VARIABLES:
        assert f"{variable}=" in text, f"deploy.yml does not set {variable}"
    for env in ("dev", "prod"):
        params = (ROOT / "parameters" / f"{env}.bicepparam").read_text(encoding="utf-8")
        read = set(re.findall(r"readEnvironmentVariable\('([A-Z_]+)'", params))
        assert IMAGE_VARIABLES <= read, f"{env}.bicepparam does not read {sorted(IMAGE_VARIABLES - read)}"


def test_the_deploy_pipeline_deploys_only_infrastructure():
    text = (WORKFLOWS / "deploy.yml").read_text(encoding="utf-8")
    assert "docker build" not in text and "build-push-action" not in text
    assert "staticwebapp" not in text


def test_the_deploy_pipeline_uses_short_lived_azure_credentials():
    text = (WORKFLOWS / "deploy.yml").read_text(encoding="utf-8")
    assert re.search(r"azure/login@v\d+", text) and "id-token: write" in text  # any major version: Dependabot keeps it current
    assert "AZURE_CREDENTIALS" not in text and "client-secret" not in text


def test_every_template_module_the_main_template_names_exists():
    main = (ROOT / "main.bicep").read_text(encoding="utf-8")
    for module in re.findall(r"^module \w+ '(modules/[^']+)'", main, flags=re.M):
        assert (ROOT / module).is_file(), f"main.bicep uses {module}, which does not exist"
