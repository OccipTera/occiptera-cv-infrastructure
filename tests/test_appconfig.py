"""The App Configuration store: what it holds, who reads it, and what the scripts grant.

Text-based, like test_workflows.py: no Azure calls. The store holds one set of environment values per
service label (api, media-worker, tracking-worker, training-worker): never process or bootstrap
settings, and a secret-looking key is either an empty plain value (it clears a default of the
service's settings file) or a Key Vault reference, never a real value (design docs/design/configuration/README.md, §3.3 and §3.4).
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
EXPECTED_LABELS = {"api", "media-worker", "tracking-worker", "training-worker"}

# Plain keys of the api set that are not an env name of the API container in main.bicep yet: the new
# storage auth modes, the cleared connection strings, BLOB_PUBLIC_ACCOUNT_URL, REALTIME_BACKEND and the
# PLAYBACK_COPY_ENABLED switch.
# A new key must be added here deliberately, so nothing slips into the store unseen.
API_KEYS_NOT_IN_THE_CONTAINER_ENV_YET = {
    "AZURE_TABLE_AUTH_MODE",
    "AZURE_BLOB_AUTH_MODE",
    "AZURE_STORAGE_CONNECTION_STRING",
    "AZURE_BLOB_CONNECTION_STRING",
    "AZURE_QUEUE_CONNECTION_STRING",
    "BLOB_PUBLIC_ACCOUNT_URL",
    "REALTIME_BACKEND",
    "PLAYBACK_COPY_ENABLED",
}


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _object_literal(text: str, var: str) -> str:
    # The first object literal of `var <var> = ...`: union( { ... }, ... ) or a plain { ... }.
    match = re.search(rf"^var {var} = ", text, flags=re.M)
    assert match, f"main.bicep has no var {var}"
    start = match.end()
    open_brace = text.index("{", start)
    depth = 0
    for i in range(open_brace, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[open_brace : i + 1]
    raise AssertionError(f"no closing brace for var {var}")


def _object_keys(text: str, var: str) -> list[str]:
    return re.findall(r"^\s*([A-Z][A-Z0-9_]+):", _object_literal(text, var), flags=re.M)


def _object_items(text: str, var: str) -> dict[str, str]:
    # The KEY: value pairs of the first object literal of `var <var> = ...`.
    return dict(re.findall(r"^\s*([A-Z][A-Z0-9_]+):\s*(\S.*)$", _object_literal(text, var), flags=re.M))


def _label_names(main: str, var: str = "appConfigValues") -> set[str]:
    # The label names: the top-level keys of the object literal of `var <var> = ...` (the keys at
    # the literal's own indentation, so nested object keys do not count).
    literal = _object_literal(main, var)
    lines = literal.splitlines()
    indent = min(len(line) - len(line.lstrip()) for line in lines[1:-1] if line.strip())
    return {
        name.strip("'")
        for name in re.findall(rf"^{' ' * indent}('?[A-Za-z][A-Za-z0-9-]*'?):", "\n".join(lines), flags=re.M)
    }


def test_the_store_is_free_tier_with_local_auth_off():
    text = _read(ROOT / "modules" / "appconfig.bicep")
    assert re.search(r"sku: \{ name: 'free' \}", text), "the store must be the free sku (the developer sku is billed by the day)"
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


def test_the_store_holds_one_set_per_service_label():
    main = _read(ROOT / "main.bicep")
    assert _label_names(main) == EXPECTED_LABELS, (
        f"the labels must be exactly {sorted(EXPECTED_LABELS)}: {sorted(_label_names(main))}"
    )
    assert "valuesByLabel: appConfigValues" in main, "the deployment must hand the store its values per label"
    assert "secretUrisByLabel: appConfigSecretUris" in main, "the deployment must hand the store its Key Vault references per label"


def test_no_set_holds_process_or_bootstrap_settings():
    main = _read(ROOT / "main.bicep")
    forbidden = PROCESS_KEYS | BOOTSTRAP_KEYS | {"APPLICATIONINSIGHTS_CONNECTION_STRING"}
    for var in ("appConfigApi", "appConfigWorker", "appConfigSecretUris"):
        keys = _object_keys(main, var)
        assert not set(keys) & forbidden, f"{var} must not hold process or bootstrap settings: {sorted(set(keys) & forbidden)}"


def test_secret_looking_plain_values_are_empty_and_clear_a_file_default():
    main = _read(ROOT / "main.bicep")
    for var in ("appConfigApi", "appConfigWorker"):
        items = _object_items(main, var)
        for key, value in items.items():
            if SECRET_KEY.search(key):
                assert value == "''", f"{var}: the plain value of {key} must be '' (it clears a default of the service's settings file), found {value!r}"


def test_only_secret_looking_keys_are_key_vault_references_and_only_under_the_api_label():
    main = _read(ROOT / "main.bicep")
    secrets = _object_keys(main, "appConfigSecretUris")
    assert all(SECRET_KEY.search(key) for key in secrets), (
        f"only secret-looking keys may be Key Vault references: {sorted(set(secrets))}"
    )
    assert _label_names(main, "appConfigSecretUris") == {"api"}, "the Key Vault references must live under the api label only"


def test_the_api_set_switches_storage_to_managed_identity_and_clears_the_emulator_strings():
    main = _read(ROOT / "main.bicep")
    items = _object_items(main, "appConfigApi")
    assert items["AZURE_TABLE_AUTH_MODE"] == "'managed_identity'", "the API set must set AZURE_TABLE_AUTH_MODE to managed_identity"
    assert items["AZURE_BLOB_AUTH_MODE"] == "'managed_identity'", "the API set must set AZURE_BLOB_AUTH_MODE to managed_identity"
    for key in ("AZURE_STORAGE_CONNECTION_STRING", "AZURE_BLOB_CONNECTION_STRING", "AZURE_QUEUE_CONNECTION_STRING"):
        assert items[key] == "''", f"the API set must clear {key}"
    assert "BLOB_PUBLIC_ACCOUNT_URL" in items, "the API set must set BLOB_PUBLIC_ACCOUNT_URL"


def test_every_worker_set_switches_blob_to_managed_identity_and_names_the_api():
    main = _read(ROOT / "main.bicep")
    items = _object_items(main, "appConfigWorker")
    assert items["AZURE_BLOB_AUTH_MODE"] == "'managed_identity'", "every worker set must set AZURE_BLOB_AUTH_MODE to managed_identity"
    for key in ("AZURE_BLOB_CONNECTION_STRING", "AZURE_QUEUE_CONNECTION_STRING"):
        assert items[key] == "''", f"every worker set must clear {key}"
    for key in ("WORKER_API_URL", "WORKER_API_SCOPE"):
        assert key in items, f"every worker set must set {key}"


def test_the_api_set_invents_no_key_the_container_env_does_not_have():
    # Every plain key of the api set is an env name of the API container in main.bicep, except the
    # documented list: a new key must be added to API_KEYS_NOT_IN_THE_CONTAINER_ENV_YET on purpose.
    main = _read(ROOT / "main.bicep")
    api_env = set(re.findall(r"\{ name: '([A-Z][A-Z0-9_]+)'", main))
    unknown = set(_object_keys(main, "appConfigApi")) - api_env - API_KEYS_NOT_IN_THE_CONTAINER_ENV_YET
    assert not unknown, f"the api set holds keys the container env has no name for: {sorted(unknown)}"


def test_only_the_api_container_reads_the_store_for_now():
    # The API image takes its defaults from a settings file made for a bare machine; the store's api set replaces them.
    assert "APP_CONFIG_ENDPOINT" in _read(ROOT / "main.bicep")
    assert "APP_CONFIG_ENDPOINT" not in _read(ROOT / "modules" / "worker-job.bicep"), "the workers do not read the store yet"


def test_the_store_address_is_built_from_its_name_so_the_api_and_the_store_do_not_depend_on_each_other():
    text = _read(ROOT / "main.bicep")
    assert "var appConfigEndpoint = 'https://${appConfigName}.azconfig.io'" in text
    assert "appconfig!.outputs.endpoint" not in text.split("module api ")[1].split("module mediaJob")[0]


def test_dev_turns_the_store_on_and_prod_does_not():
    dev = _read(ROOT / "parameters" / "dev.bicepparam")
    assert re.search(r"param enableAppConfiguration = true", dev), "dev.bicepparam must set enableAppConfiguration = true"
    prod = _read(ROOT / "parameters" / "prod.bicepparam")
    match = re.search(r"param enableAppConfiguration = (\S+)", prod)
    assert match is None or match.group(1) == "false", "prod.bicepparam must not enable the store"


def test_the_playback_copy_switch_is_in_the_template_and_on_in_dev_only():
    main = _read(ROOT / "main.bicep")
    assert _object_items(main, "appConfigApi")["PLAYBACK_COPY_ENABLED"] == "playbackCopyEnabled ? 'true' : 'false'"
    assert re.search(r"^param playbackCopyEnabled bool = false$", main, flags=re.M), "off unless a parameter file turns it on"
    assert re.search(r"^param playbackCopyEnabled = true$", _read(ROOT / "parameters" / "dev.bicepparam"), flags=re.M)
    assert "playbackCopyEnabled" not in _read(ROOT / "parameters" / "prod.bicepparam")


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


def test_setup_local_dev_writes_the_env_file_keys():
    text = _read(ROOT / "scripts" / "setup-local-dev.sh")
    block = re.search(r'cat > "\$ENV_FILE" <<EOF\n(.*?)\nEOF\n', text, flags=re.S).group(1)
    for key in (
        "AZURE_TENANT_ID",
        "AZURE_CLIENT_ID",
        "AZURE_CLIENT_SECRET",
        "APP_CONFIG_ENDPOINT",
        "WORKER_SHARED_SECRET",
        "WORKER_API_URL",
        "STORAGE_MIGRATIONS_ENABLED",
        "AUTH_REQUIRE_PRODUCTION",
        "API_DOCS_ENABLED",
    ):
        assert re.search(rf"^{key}=", block, flags=re.M), f"the env file must write {key}"
    assert re.search(r"^\$\{PREFIX:\+DISPATCH_QUEUE_PREFIX=\$\{PREFIX\}\}$", block, flags=re.M), (
        "DISPATCH_QUEUE_PREFIX must be written only through the PREFIX variable"
    )
    assert not re.search(r"^DISPATCH_QUEUE_PREFIX=", block, flags=re.M), "DISPATCH_QUEUE_PREFIX must not be written unconditionally"


def test_setup_local_dev_points_at_the_store_not_a_profile():
    text = _read(ROOT / "scripts" / "setup-local-dev.sh")
    assert "dev-remote" not in text, "setup-local-dev.sh must not mention dev-remote"
    for line in text.splitlines():
        if "ENDPOINT" in line:
            assert "dev-remote" not in line and "profile" not in line, f"an ENDPOINT line must not name a profile: {line!r}"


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
            params = json.loads(json.loads(result.stdout)["parametersJson"])  # build-params wraps the parameters file in "parametersJson"
            assert params["parameters"]["enableAppConfiguration"]["value"] is True, "the built dev params must enable the store"
