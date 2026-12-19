"""What each repository's deployment identity may change (scripts/setup-deploy-identities.sh).

Text-based, like test_workflows.py: no Azure calls. A service that deploys an image must be allowed to update every
resource the templates run that image in, else its deployment fails or leaves one of them on the old image.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _jobs_running(image_param: str) -> set[str]:
    # The names, without the cvf-<env> prefix, of the modules of main.bicep whose image is that parameter.
    modules = re.split(r"^(?=module )", _read(ROOT / "main.bicep"), flags=re.M)
    names = set()
    for module in modules:
        if re.search(rf"^\s+image: {image_param}$", module, flags=re.M):
            name = re.search(r"^\s+name: '\$\{base\}-([a-z-]+)'$", module, flags=re.M)
            assert name, f"a module running {image_param} has no name of the form '${{base}}-...'"
            names.add(name.group(1))
    return names


def _granted_to(repo: str) -> set[str]:
    # The resources, without the cvf-<env> prefix, that the setup script's deploy_to call names for the repository.
    call = re.search(rf"^deploy_to {repo} (.*)$", _read(ROOT / "scripts" / "setup-deploy-identities.sh"), flags=re.M)
    assert call, f"setup-deploy-identities.sh has no deploy_to call for {repo}"
    return set(re.findall(r"\$\{BASE\}-([a-z-]+)", call.group(1)))


def _site_block() -> str:
    # The setup script's lines for the company site, from its heading comment to the end of its if.
    block = re.search(r"^# The company site:.*?^fi$", _read(ROOT / "scripts" / "setup-deploy-identities.sh"), flags=re.M | re.S)
    assert block, "setup-deploy-identities.sh has no block for the company site"
    return block.group(0)


def test_the_site_identity_may_change_only_the_site_static_web_app():
    block = _site_block()
    assert "identity occiptera-cv-site" in block
    grants = re.findall(r"^\s*grant (.*)$", block, flags=re.M)
    assert grants == ['Contributor "$(resource_id "${BASE}-site" Microsoft.Web/staticSites)"']
    assert "AcrPush" not in block and "deploy_to" not in block
    script = _read(ROOT / "scripts" / "setup-deploy-identities.sh")
    assert script.count("identity occiptera-cv-site") == 1, "the site's identity is made, and granted, in one place"


def test_each_repository_is_told_its_own_static_web_app():
    script = _read(ROOT / "scripts" / "set-environment-variables.sh")
    assert re.search(r'^\s*occiptera-cv-site\) SWA="cvf-\$\{ENVIRONMENT\}-site" ;;$', script, flags=re.M)
    assert re.search(r'^\s*\*\) SWA="cvf-\$\{ENVIRONMENT\}-spa" ;;$', script, flags=re.M)
    assert script.count("SWA=") == 2, "SWA_NAME is chosen per repository, in the case above only"


def test_the_site_is_off_unless_the_environment_turns_it_on():
    assert re.search(r"^param enableSite bool = false$", _read(ROOT / "main.bicep"), flags=re.M)
    assert re.search(r"^module site 'modules/swa.bicep' = if \(enableSite\) \{$", _read(ROOT / "main.bicep"), flags=re.M)
    assert re.search(r"^param enableSite = true$", _read(ROOT / "parameters" / "dev.bicepparam"), flags=re.M)
    assert not re.search(r"^param enableSite\s*=\s*true\b", _read(ROOT / "parameters" / "prod.bicepparam"), flags=re.M)


def test_the_site_app_is_the_one_the_scripts_name_and_stays_free():
    block = re.search(r"^module site .*?^\}", _read(ROOT / "main.bicep"), flags=re.M | re.S)
    assert block and "params: { name: '${base}-site' }" in block.group(0)
    assert "sku: { name: 'Free', tier: 'Free' }" in _read(ROOT / "modules" / "swa.bicep")


def test_media_worker_may_update_every_job_that_runs_its_image():
    jobs = _jobs_running("mediaImage")
    assert {"media", "media-playback"} <= jobs, f"main.bicep should run the media image in both media jobs, found {jobs}"
    missing = jobs - _granted_to("occiptera-cv-media-worker")
    assert not missing, f"setup-deploy-identities.sh does not let the media worker update: {sorted(missing)}"


def test_a_worker_gets_its_identity_and_registry_push_even_when_its_job_does_not_exist():
    script = _read(ROOT / "scripts" / "setup-deploy-identities.sh")
    body = re.search(r"^deploy_to\(\) \{.*?^\}", script, flags=re.M | re.S).group(0)
    assert body.index('identity "$repo"') < body.index("for resource in"), "the identity is made before the jobs are looked for"
    assert "grant AcrPush" in body
    assert "return 0" not in body, "a missing job must not skip the identity or AcrPush"
