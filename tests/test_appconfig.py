"""The App Configuration store: what it holds, who reads it, and what the scripts grant.

Text-based, like test_workflows.py: no Azure calls. The store must hold environment values only
(design docs/design/configuration/README.md, §3.3 and §3.4): never process-identity or bootstrap
settings, and never a secret as a plain value.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

# Process-identity settings: what a process is, set by compose or Bicep env, never the store.
PROCESS_KEYS = {
    "WORKER_MODE",
    "WORKER_QUEUES",
    "CUDA_VISIBLE_DEVICES",
    "API_HOST",
    "API_PORT",
    "UPLOAD_DIR",
}
# Bootstrap settings: how a process finds the store or its identity, never the store.
BOOTSTRAP_KEYS = {
    "APP_CONFIG_ENDPOINT",
    "APP_CONFIG_LABEL",
    "APP_CONFIG_CACHE_SECONDS",
    "CVF_PROFILE",
    "CVF_CONFIG_DIR",
    "CVF_CONFIG_OVERLAYS",
    "AZURE_CLIENT_ID",
    "AZURE_TENANT_ID",
    "AZURE_CLIENT_SECRET",
}
SECRET_KEY = re.compile(r"(_SECRET|_KEY|_PASSWORD|_TOKEN|CONNECTION_STRING)$")


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _store_keys(main: str, var: str) -> list[str]:
    # The KEY: lines between `var <var> = union(` and the next blank line.
    block = re.search(rf"var {var} = union\((.*?)\n\n", main, flags=re.S).group(1)
    return re.findall(r"^\s*([A-Z][A-Z0-9_]+):", block, flags=re.M)


def test_the_store_is_free_tier_with_local_auth_off():
    text = _read(ROOT / "modules" / "appconfig.bicep")
    assert re.search(r"sku: \{ name: 'free' \}", text), "the store must be the free sku"
    assert "disableLocalAuth: true" in text, "the store must be Entra-only (no access keys)"
    assert "'Pass-through'" in text, "the deployment writes key-values as its own identity (Pass-through)"


def test_every_key_value_the_store_writes_is_tagged_managed_by_bicep():
    text = _read(ROOT / "modules" / "appconfig.bicep")
    loops = re.findall(r"resource \w+ 'Microsoft\.AppConfiguration/configurationStores/keyValues[^']*' = \[", text)
    assert len(loops) == 2, f"expected the plain and the secrets key-value loops, found {len(loops)}"
    assert text.count("tags: { managedBy: 'bicep' }") == 2, "both key-value loops must tag their values managedBy: 'bicep'"


def test_secrets_are_key_vault_references_not_plain_values():
    text = _read(ROOT / "modules" / "appconfig.bicep")
    assert "application/vnd.microsoft.appconfig.keyvaultref+json;charset=utf-8" in text, "the secrets loop must use the Key Vault reference content type"


def test_readers_get_the_app_configuration_data_reader_role():
    text = _read(ROOT / "modules" / "appconfig.bicep")
    assert "516239f1-63e1-4d78-a4de-a74fb236a071" in text, "the readers must get the App Configuration Data Reader role"


def test_the_store_holds_environment_values_only():
    main = _read(ROOT / "main.bicep")
    plain = _store_keys(main, "appConfigValues")
    secrets = _store_keys(main, "appConfigSecretUris")
    forbidden = PROCESS_KEYS | BOOTSTRAP_KEYS | {"APPLICATIONINSIGHTS_CONNECTION_STRING"}
    assert not (set(plain) | set(secrets)) & forbidden, (
        f"the store must not hold process or bootstrap settings: {sorted((set(plain) | set(secrets)) & forbidden)}"
    )
    assert not [key for key in plain if SECRET_KEY.search(key)], (
        f"a secret must not be a plain value: {[key for key in plain if SECRET_KEY.search(key)]}"
    )
    assert all(SECRET_KEY.search(key) for key in secrets), (
        f"only secret-looking keys may be Key Vault references: {secrets}"
    )


def test_the_store_holds_the_settings_the_cloud_environment_has():
    main = _read(ROOT / "main.bicep")
    plain = _store_keys(main, "appConfigValues")
    expected = {
        "AZURE_TABLE_ACCOUNT_URL",
        "AZURE_BLOB_ACCOUNT_URL",
        "AZURE_QUEUE_ACCOUNT_URL",
        "AUTH_MODE",
        "AUTH_ISSUERS",
        "AUTH_CLIENT_ID",
        "AUTH_API_AUDIENCE",
        "CORS_ORIGINS",
        "WORKER_API_URL",
        "WORKER_API_SCOPE",
    }
    assert expected <= set(plain), f"the store is missing {sorted(expected - set(plain))}"


def test_every_key_in_the_store_is_a_setting_the_cloud_containers_get():
    # The store must not invent a setting the cloud does not have: every plain key is an env name
    # of the API container (main.bicep's module api) or of the workers (modules/worker-job.bicep).
    main = _read(ROOT / "main.bicep")
    api_env = set(re.findall(r"\{ name: '([A-Z][A-Z0-9_]+)'", main))
    worker_env = set(re.findall(r"\{ name: '([A-Z][A-Z0-9_]+)'", _read(ROOT / "modules" / "worker-job.bicep")))
    plain = _store_keys(main, "appConfigValues")
    unknown = [key for key in plain if key not in api_env | worker_env]
    assert not unknown, f"the store holds keys no container gets: {unknown}"


def test_the_containers_do_not_read_the_store_yet():
    for path in ("main.bicep", "modules/api-app.bicep", "modules/worker-job.bicep"):
        assert "APP_CONFIG_ENDPOINT" not in _read(ROOT / path), f"{path} must not give containers APP_CONFIG_ENDPOINT yet"


def test_dev_turns_the_store_on_and_prod_does_not():
    dev = _read(ROOT / "parameters" / "dev.bicepparam")
    assert re.search(r"param enableAppConfiguration = true", dev), "dev.bicepparam must set enableAppConfiguration = true"
    prod = _read(ROOT / "parameters" / "prod.bicepparam")
    match = re.search(r"param enableAppConfiguration = (\S+)", prod)
    assert match is None or match.group(1) == "false", "prod.bicepparam must not enable the store"


def test_every_cors_origin_is_one_url():
    # The storage CORS rule takes each item as one origin: an item with a comma or a space is two origins in one.
    for env in ("dev", "prod"):
        text = _read(ROOT / "parameters" / f"{env}.bicepparam")
        items = re.findall(r"param corsOrigins = \[(.*?)\]", text, flags=re.S)
        assert items, f"{env}.bicepparam has no corsOrigins list"
        urls = re.findall(r"'([^']*)'", items[0])
        for url in urls:
            assert "," not in url and " " not in url, f"{env}.bicepparam corsOrigins item is not one URL: {url!r}"
            assert url.startswith("http://") or url.startswith("https://"), f"{env}.bicepparam corsOrigins item is not a URL: {url!r}"


def test_setup_local_dev_refuses_everything_but_dev():
    text = _read(ROOT / "scripts" / "setup-local-dev.sh")
    assert '[ "$ENVIRONMENT" = "dev" ]' in text, "setup-local-dev.sh must refuse any environment except dev"


def test_setup_local_dev_never_prints_the_secrets_it_writes():
    text = _read(ROOT / "scripts" / "setup-local-dev.sh")
    for line in text.splitlines():
        assert not re.search(r"(echo|printf)\b.*\$(SECRET|SHARED)\b", line), f"the script must not print the secrets: {line!r}"


def test_setup_local_dev_writes_the_env_file_owner_only():
    text = _read(ROOT / "scripts" / "setup-local-dev.sh")
    assert "umask 077" in text, "the env file must be written under umask 077"


def test_setup_local_worker_is_replaced_by_setup_local_dev():
    assert not (ROOT / "scripts" / "setup-local-worker.sh").exists(), "setup-local-worker.sh is replaced by setup-local-dev.sh"


def test_the_deploy_identity_writes_the_store():
    text = _read(ROOT / "scripts" / "setup-deploy-identities.sh")
    assert "App Configuration Data Owner" in text, "the deploy identity must get App Configuration Data Owner (Pass-through writes)"


def test_the_templates_build_when_bicep_is_available():
    if not shutil.which("az"):
        pytest.skip("az CLI is not on PATH")
    try:
        available = subprocess.run(["az", "bicep", "version"], capture_output=True).returncode == 0
    except OSError:
        available = False  # on Windows `az` is a shell shim subprocess cannot exec
    if not available:
        pytest.skip("az bicep is not available")
    assert subprocess.run(["az", "bicep", "build", "--file", "main.bicep", "--stdout"], capture_output=True).returncode == 0, "main.bicep must build"
    for env in ("dev", "prod"):
        result = subprocess.run(
            ["az", "bicep", "build-params", "--file", f"parameters/{env}.bicepparam", "--stdout"],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, f"parameters/{env}.bicepparam must build"
        if env == "dev":
            params = json.loads(result.stdout)
            assert params["parameters"]["enableAppConfiguration"]["value"] is True, "the built dev params must enable the store"
