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


def test_media_worker_may_update_every_job_that_runs_its_image():
    jobs = _jobs_running("mediaImage")
    assert {"media", "media-playback"} <= jobs, f"main.bicep should run the media image in both media jobs, found {jobs}"
    missing = jobs - _granted_to("occiptera-cv-media-worker")
    assert not missing, f"setup-deploy-identities.sh does not let the media worker update: {sorted(missing)}"
