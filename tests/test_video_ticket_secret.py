"""The video playback ticket secret reaches the API: one value per environment, shared by every restart and replica.

Text-based, like test_workflows.py: no Azure calls. A ``<video>`` request carries no sign-in, so the ticket is its only
authorisation; without a configured secret each API process signs with its own random one and tickets stop working at a restart.
The path is the GitHub environment secret VIDEO_TICKET_SECRET, a secure parameter, Key Vault, then a secret reference.
"""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def _read(*parts: str) -> str:
    return ROOT.joinpath(*parts).read_text(encoding="utf-8")


def _block(text: str, start: str) -> str:
    # From the line that starts with ``start`` to the first closing brace in the first column.
    match = re.search(rf"^{re.escape(start)}.*?^\}}", text, flags=re.M | re.S)
    assert match, f"no block starting with {start!r}"
    return match.group(0)


def test_the_secret_is_a_secure_parameter_that_defaults_to_empty():
    for path in (("main.bicep",), ("modules", "keyvault.bicep")):
        text = _read(*path)
        assert re.search(r"@secure\(\)\r?\n(@description\(.*\)\r?\n)?param videoTicketSecret string = ''", text), (
            f"{path[-1]} must declare videoTicketSecret as a @secure() parameter with an empty default"
        )


def test_key_vault_stores_the_secret_only_when_there_is_one():
    vault = _read("modules", "keyvault.bicep")
    resource = _block(vault, "resource videoTicket ")
    assert "= if (!empty(videoTicketSecret))" in resource, "an empty value must never overwrite the stored secret"
    assert "name: 'video-ticket-secret'" in resource
    assert "value: videoTicketSecret" in resource
    assert "output videoTicketSecretUri string = videoTicket.?properties.secretUri ?? ''" in vault, "the URI must be versionless"
    assert "videoTicketSecret: videoTicketSecret" in _block(_read("main.bicep"), "module keyvault ")


def test_the_api_container_reads_it_through_key_vault_never_as_a_plain_value():
    api = _block(_read("main.bicep"), "module api ")
    assert "{ name: 'video-ticket-key', keyVaultUrl: keyvault.outputs.videoTicketSecretUri, identity: identities.outputs.apiId }" in api
    assert "{ name: 'VIDEO_TICKET_SECRET', secretRef: 'video-ticket-key' }" in api
    assert "VIDEO_TICKET_SECRET', value" not in _read("main.bicep")
    # One condition for the secret and one for the env entry, neither tied to Redis or the machines switch.
    assert len(re.findall(r"!empty\(videoTicketSecret\) \? \[", api)) == 2


def test_the_settings_store_holds_a_key_vault_reference_under_the_api_label():
    main = _read("main.bicep")
    uris = _block(main, "var appConfigSecretUris ")
    assert re.search(
        r"!empty\(videoTicketSecret\) \? \{\s*VIDEO_TICKET_SECRET: keyvault\.outputs\.videoTicketSecretUri\s*\} : \{\}", uris
    ), "the api label needs the Key Vault reference, only when there is a secret"
    assert "VIDEO_TICKET_SECRET" not in _block(main, "var appConfigApi "), "the store never holds the value itself"


def test_both_parameter_files_read_the_secret_from_the_environment():
    for env in ("dev", "prod"):
        params = _read("parameters", f"{env}.bicepparam")
        assert "param videoTicketSecret = readEnvironmentVariable('VIDEO_TICKET_SECRET', '')" in params, env


def _deploy_steps() -> list[dict]:
    return yaml.safe_load(_read(".github", "workflows", "deploy.yml"))["jobs"]["deploy"]["steps"]


def test_the_pipeline_hands_the_secret_to_what_if_and_deploy():
    steps = {step.get("name"): step for step in _deploy_steps()}
    for name in ("What would change", "Deploy"):
        assert steps[name]["env"]["VIDEO_TICKET_SECRET"] == "${{ secrets.VIDEO_TICKET_SECRET }}", name


def test_the_pipeline_stops_before_what_if_when_the_secret_is_short():
    steps = _deploy_steps()
    names = [step.get("name") for step in steps]
    guards = [i for i, step in enumerate(steps) if '"${#VIDEO_TICKET_SECRET}" -lt 32' in step.get("run", "")]
    assert len(guards) == 1, "one step must check the secret's length"
    guard = steps[guards[0]]
    assert guards[0] < names.index("What would change")
    assert guard["env"]["VIDEO_TICKET_SECRET"] == "${{ secrets.VIDEO_TICKET_SECRET }}"
    assert "exit 1" in guard["run"]
    assert "if" not in guard and not guard.get("continue-on-error"), "the guard must not be skippable"
    # The value itself is never expanded into the log; only its length is used.
    assert not re.search(r"\$\{?VIDEO_TICKET_SECRET", guard["run"])
