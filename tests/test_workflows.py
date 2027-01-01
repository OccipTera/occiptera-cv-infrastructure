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


# --- publish-bundle.yml: the pipeline that holds the signing key (task #319) ---

PUBLISH = "publish-bundle.yml"
SHA_PINNED = re.compile(r"^[\w.-]+/[\w./-]+@[0-9a-f]{40}$")


def _publish_jobs() -> dict:
    return _load(PUBLISH)["jobs"]


def _steps(job: dict) -> list[dict]:
    return job.get("steps", [])


def test_every_action_in_the_bundle_pipeline_is_pinned_to_a_commit():
    for name, job in _publish_jobs().items():
        for step in _steps(job):
            if "uses" in step:
                assert SHA_PINNED.fullmatch(step["uses"]), f"{name}: {step['uses']} is not pinned to a 40-character commit"


def test_every_checkout_in_the_bundle_pipeline_drops_its_credentials():
    seen = 0
    for name, job in _publish_jobs().items():
        for step in _steps(job):
            if step.get("uses", "").startswith("actions/checkout@"):
                seen += 1
                assert step["with"].get("persist-credentials") is False, f"{name}: a checkout keeps its token in .git/config"
    assert seen >= 5


def test_no_input_is_written_into_a_script_of_the_bundle_pipeline():
    text = (WORKFLOWS / PUBLISH).read_text(encoding="utf-8")
    for name, job in _publish_jobs().items():
        for step in _steps(job):
            script = step.get("run", "")
            assert "inputs." not in script and "github.event" not in script and "${{" not in script, f"{name}: an expression inside run:"
    # the inputs reach scripts only through the workflow's env block
    assert re.search(r"^env:\n(  BUNDLE_\w+: .*\n)+", text, flags=re.M)
    assert "BUNDLE_ROLE_REF: ${{ inputs.role_ref }}" in text and "BUNDLE_VERSION: ${{ inputs.version }}" in text


def test_the_build_job_holds_no_secret_no_identity_and_no_environment():
    job = _publish_jobs()["build"]
    assert job["permissions"] == {"contents": "read"}
    assert "environment" not in job
    text = yaml.safe_dump(job)
    assert "secrets." not in text and "id-token" not in text and "vars." not in text
    assert "--stage-only" in text and "--signing-key-file" not in text


def test_the_guard_job_holds_no_environment_no_secret_and_runs_nothing_from_the_worker_checkout():
    job = _publish_jobs()["guard"]
    assert job["permissions"] == {"contents": "read"} and "environment" not in job
    text = yaml.safe_dump(job)
    assert "secrets." not in text and "vars." not in text and "id-token" not in text
    for step in _steps(job):
        assert step.get("working-directory", "builder") == "builder", "a guard step runs in the worker checkout"


def test_every_job_after_the_build_waits_for_the_guard_and_no_condition_overrides_a_failure():
    jobs = _publish_jobs()
    assert "guard" in jobs["build"]["needs"]
    for name in ("sign", "publish", "pin-api"):
        needs = jobs[name]["needs"]
        assert "guard" in ([needs] if isinstance(needs, str) else needs), name
        assert not re.search(r"always\(\)|failure\(\)|cancelled\(\)", str(jobs[name].get("if", "")))


def test_the_sign_job_has_the_keys_and_no_identity_and_runs_only_builder_code():
    job = _publish_jobs()["sign"]
    assert job["environment"] == "dev", "sign is the one approval: dev keeps its reviewer"
    assert job["permissions"] == {"contents": "read"}
    assert "id-token" not in yaml.safe_dump(job)
    assert set(re.findall(r"secrets\.(\w+)", yaml.safe_dump(job))) == {"BUNDLE_SIGNING_KEY", "BUNDLE_CODE_KEY_MASTER"}
    for step in _steps(job):
        if step.get("uses", "").startswith("actions/checkout@"):
            assert "repository" not in step["with"], "the sign job checks out only this repository"
        assert step.get("working-directory", "builder") == "builder"


def test_the_publish_and_pin_jobs_never_see_the_signing_key():
    for name in ("publish", "pin-api"):
        job = _publish_jobs()[name]
        assert job["environment"] == "bundle-publish" and job["permissions"]["id-token"] == "write"
        text = yaml.safe_dump(job)
        assert "BUNDLE_SIGNING_KEY" not in text and "BUNDLE_CODE_KEY_MASTER" not in text and "CROSS_REPO_TOKEN" not in text


def test_only_sign_uses_the_environment_with_the_reviewer_and_no_other_job_uses_dev():
    jobs = _publish_jobs()
    assert {n for n, j in jobs.items() if j.get("environment") == "dev"} == {"sign"}
    assert {n for n, j in jobs.items() if j.get("environment") == "bundle-publish"} == {"publish", "pin-api"}
    assert "bundle-approval" not in (WORKFLOWS / PUBLISH).read_text(encoding="utf-8")
    # the signing secrets exist only in sign, and the App key and the Azure variables only in the jobs of bundle-publish
    for name, job in jobs.items():
        text = yaml.safe_dump(job)
        if name != "sign":
            assert "BUNDLE_SIGNING_KEY" not in text and "RUN_TOKEN_SIGNING_KEY" not in text and "VIDEO_TICKET_SECRET" not in text
        if name not in ("publish", "pin-api"):
            assert "vars.AZURE_" not in text and "API_PR_APP_KEY" not in text


def test_the_app_token_exists_only_in_the_pin_job_and_is_limited_to_the_api():
    text = (WORKFLOWS / PUBLISH).read_text(encoding="utf-8")
    assert text.count("secrets.API_PR_APP_KEY") == 1 and text.count("secrets.API_PR_APP_ID") == 1 and text.count("create-github-app-token@") == 1
    step = next(s for s in _steps(_publish_jobs()["pin-api"]) if s.get("id") == "app")
    assert step["with"]["repositories"] == "occiptera-cv-api"
    assert {k: v for k, v in step["with"].items() if k.startswith("permission-")} == {"permission-contents": "write", "permission-pull-requests": "write"}
    script = next(s["run"] for s in _steps(_publish_jobs()["pin-api"]) if "gh pr create" in s.get("run", ""))
    assert "gh pr merge" not in script and "--auto" not in script and "--force" not in script
    assert "HEAD:refs/heads/$BRANCH" in script and "refs/heads/development" not in script


def test_the_jobs_that_use_keys_or_azure_run_only_for_a_published_run_from_development():
    for name in ("sign", "publish", "pin-api"):
        condition = _publish_jobs()[name]["if"]
        assert "inputs.publish" in condition and "github.ref == 'refs/heads/development'" in condition, name
    assert _publish_jobs()["publish"]["needs"] == ["guard", "build", "sign"]


def test_the_bundle_pipeline_has_a_run_name_a_per_bundle_group_and_no_stale_core_default():
    workflow = _load(PUBLISH)
    assert "inputs.role" in workflow["run-name"] and "inputs.version" in workflow["run-name"]
    assert workflow["concurrency"]["cancel-in-progress"] is False and "inputs.version" in workflow["concurrency"]["group"]
    inputs = _triggers(workflow)["workflow_dispatch"]["inputs"]
    assert inputs["core_ref"]["required"] is True and "default" not in inputs["core_ref"]
    assert inputs["role_ref"]["required"] is True
    assert workflow["permissions"] == {}


def test_the_builders_dependencies_are_installed_from_a_hashed_lock():
    text = (WORKFLOWS / PUBLISH).read_text(encoding="utf-8")
    assert "pip install pyyaml" not in text
    assert text.count("--require-hashes --no-deps -r scripts/bundle/requirements-builder.txt") == 5
    lock = (ROOT / "scripts" / "bundle" / "requirements-builder.txt").read_text(encoding="utf-8")
    requirement_lines = [line for line in lock.splitlines() if re.match(r"^[A-Za-z]", line)]
    assert requirement_lines and all("==" in line for line in requirement_lines) and lock.count("--hash=sha256:") >= len(requirement_lines)


def test_the_unused_reusable_bundle_workflow_says_so():
    assert "NOT USED BY THE PIPELINE" in (WORKFLOWS / "build-bundle.yml").read_text(encoding="utf-8")


def test_the_weekly_prune_is_dev_only_and_deletes_only_when_asked():
    workflow = _load("prune-registry.yml")
    triggers = _triggers(workflow)
    assert triggers["schedule"] and "cron" in triggers["schedule"][0]
    delete = triggers["workflow_dispatch"]["inputs"]["delete"]
    assert delete["type"] == "boolean" and delete["default"] is False  # a manual run is a dry run by default
    job = workflow["jobs"]["prune"]
    assert job["environment"] == "dev"
    assert workflow["concurrency"]["group"] == "infra-dev"  # shared with the dev deployment
    assert workflow["concurrency"]["cancel-in-progress"] is False
    text = (WORKFLOWS / "prune-registry.yml").read_text(encoding="utf-8")
    assert "--environment dev" in text and "prod" not in text.replace("production", "")
    assert text.count("--delete") == 1 and 'if [ "$DELETE" = "true" ]' in text
    assert "github.event_name == 'schedule' || inputs.delete" in text
    deploy = (WORKFLOWS / "deploy.yml").read_text(encoding="utf-8")
    assert "group: infra-${{ inputs.environment || 'dev' }}" in deploy
    for variable in ("ACR_NAME", "AZURE_RESOURCE_GROUP", "AZURE_CLIENT_ID"):
        assert f"vars.{variable}" in text and f"vars.{variable}" in deploy
