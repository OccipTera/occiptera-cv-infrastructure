"""The Entra setup script asks Microsoft Graph for exactly what the API and the app need (checked without Azure)."""

import importlib.util
import json
import re
import uuid
from pathlib import Path

import pytest

# The repository root, which holds entra/entra_setup.py.
REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("entra_setup", REPO / "entra" / "entra_setup.py")


def _env_example() -> Path | None:
    """The API's .env.example, when it is reachable: the API repository's, next to this one in the workspace."""
    for candidate in (REPO.parent / "occiptera-cv-api" / ".env.example", REPO / ".env.example"):
        if candidate.is_file():
            return candidate
    return None
entra = importlib.util.module_from_spec(spec)
spec.loader.exec_module(entra)

UUID = re.compile(r"^[0-9a-f]{8}-([0-9a-f]{4}-){3}[0-9a-f]{12}$")


class Recorder:
    """A stand-in for Graph that remembers the calls and answers with ids."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict | None]] = []

    def __call__(self, method, url, body):
        self.calls.append((method, url, body))
        return {"id": str(uuid.uuid4()), "appId": str(uuid.uuid4())}

    def bodies(self, method: str, suffix: str) -> list[dict]:
        return [b for m, u, b in self.calls if m == method and u.endswith(suffix) and b is not None]


def _run(worker: str | None = "worker-oid"):
    graph = Recorder()
    values = entra.run(graph, name="cvf-dev", redirect_uris=["https://app.example.com/", "http://localhost:5173/"],
                       tenant_id="tenant-1", worker_principal_id=worker)
    return graph, values


def test_the_api_app_issues_v2_tokens_and_exposes_the_scope_and_the_worker_role():
    graph, _ = _run()
    api = graph.bodies("POST", "/applications")[0]
    assert api["displayName"] == "OccipLab API" and api["signInAudience"] == "AzureADMyOrg"
    assert api["api"]["requestedAccessTokenVersion"] == 2  # the API validates the v2.0 issuer
    (scope,) = api["api"]["oauth2PermissionScopes"]
    assert scope["value"] == "access_as_user" and scope["isEnabled"] and UUID.match(scope["id"])
    (role,) = api["appRoles"]
    assert role["value"] == "Worker" and role["allowedMemberTypes"] == ["Application"] and UUID.match(role["id"])


def test_the_scope_and_role_names_are_the_ones_the_api_checks():
    claims = pytest.importorskip("cvf_core.auth.claims", reason="the core package is not installed in this repository")

    assert entra.SCOPE_NAME == "access_as_user"  # AUTH_REQUIRED_SCOPE's default
    assert entra.ROLE_NAME == claims.WORKER_ROLE


def test_the_spa_app_is_a_public_browser_client_asking_for_the_apis_scope():
    graph, values = _run()
    spa = graph.bodies("POST", "/applications")[1]
    assert spa["spa"]["redirectUris"] == ["https://app.example.com/", "http://localhost:5173/"]
    assert "web" not in spa and "passwordCredentials" not in spa  # no secret, no server redirect
    api_body = graph.bodies("POST", "/applications")[0]
    (need,) = spa["requiredResourceAccess"]
    assert need["resourceAccess"] == [{"id": api_body["api"]["oauth2PermissionScopes"][0]["id"], "type": "Scope"}]
    assert need["resourceAppId"] and values["AUTH_CLIENT_ID"] != need["resourceAppId"]


def test_the_application_id_uri_is_set_after_creation_and_the_spa_is_pre_authorised_without_losing_the_scope():
    graph, values = _run()
    patches = [b for m, u, b in graph.calls if m == "PATCH"]
    assert patches[0]["identifierUris"][0] == values["AUTH_API_AUDIENCE"] and values["AUTH_API_AUDIENCE"].startswith("api://")
    pre = patches[1]["api"]
    assert pre["preAuthorizedApplications"][0]["appId"] == values["AUTH_CLIENT_ID"]
    assert pre["oauth2PermissionScopes"] and pre["requestedAccessTokenVersion"] == 2  # sent whole, so nothing is replaced by less


def test_the_worker_role_is_assigned_to_the_given_identity_on_the_apis_service_principal():
    graph, values = _run(worker="worker-oid")
    (assignment,) = [(u, b) for m, u, b in graph.calls if u.endswith("/appRoleAssignedTo")]
    url, body = assignment
    assert body["principalId"] == "worker-oid" and body["resourceId"] == values["apiServicePrincipalId"]
    assert url.endswith(f"/servicePrincipals/{values['apiServicePrincipalId']}/appRoleAssignedTo")
    api_body = graph.bodies("POST", "/applications")[0]
    assert body["appRoleId"] == api_body["appRoles"][0]["id"]


def test_without_a_worker_identity_no_role_is_assigned():
    graph, _ = _run(worker=None)
    assert not [u for _, u, _ in graph.calls if u.endswith("/appRoleAssignedTo")]


def test_the_values_it_prints_are_the_ones_the_api_and_the_workers_read():
    _, values = _run()
    assert values["AUTH_ISSUERS"] == "https://login.microsoftonline.com/tenant-1/v2.0"
    assert values["WORKER_API_SCOPE"] == values["AUTH_API_AUDIENCE"] + "/.default"
    env_example = _env_example()
    if env_example is None:
        pytest.skip("the API's .env.example is not reachable from this layout")
    env = env_example.read_text(encoding="utf-8")
    for name in ("AUTH_ISSUERS", "AUTH_CLIENT_ID", "AUTH_API_AUDIENCE", "WORKER_API_SCOPE"):
        assert re.search(rf"^#?\s*{name}=", env, re.M), f"{name} is not documented in .env.example"


def test_a_dry_run_sends_nothing_and_redirects_must_be_https_or_localhost(capsys):
    assert entra.main(["--name", "x", "--spa-redirect", "https://a.example.com/", "--dry-run"]) == 0
    assert "POST https://graph.microsoft.com/v1.0/applications" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        entra.main(["--name", "x", "--spa-redirect", "http://evil.example.com/", "--dry-run"])


def test_the_apps_carry_the_occiplab_names_and_consent_texts():
    graph = Recorder()
    entra.run(graph, name="cvf-dev", redirect_uris=["https://a.example.com/"], tenant_id="t", worker_principal_id=None, environment="dev")
    api, spa = graph.bodies("POST", "/applications")
    assert api["displayName"] == "OccipLab API (dev)" and spa["displayName"] == "OccipLab (dev)"
    (scope,) = api["api"]["oauth2PermissionScopes"]
    assert scope["adminConsentDisplayName"] == "Use OccipLab as the signed-in user"
    assert scope["userConsentDisplayName"] == "Use OccipLab on your behalf"
    assert api["appRoles"][0]["displayName"] == "OccipLab worker"
    assert "CV Foundry" not in json.dumps([api, spa])


def _rename_graph(calls, *, api_extra=None, matches=1):
    scope = {"id": "s-1", "value": "access_as_user", "type": "User", "isEnabled": True, "adminConsentDisplayName": "old"}
    other = {"id": "s-2", "value": "other", "type": "User", "isEnabled": True, "adminConsentDisplayName": "keep"}
    role = {"id": "r-1", "value": "Worker", "displayName": "old", "allowedMemberTypes": ["Application"], "isEnabled": True}
    other_role = {"id": "r-2", "value": "Other", "displayName": "keep", "allowedMemberTypes": ["User"], "isEnabled": True}
    api = {"id": "obj-api", "appId": "app-api", "identifierUris": ["api://app-api"],
           "api": {"requestedAccessTokenVersion": 2, "oauth2PermissionScopes": [scope, other],
                   "preAuthorizedApplications": [{"appId": "app-spa", "delegatedPermissionIds": ["s-1"]}]},
           "appRoles": [role, other_role], **(api_extra or {})}
    spa = {"id": "obj-spa", "appId": "app-spa", "requiredResourceAccess": [{"resourceAppId": "app-api"}]}

    def graph(method, url, body):
        calls.append((method, url, body))
        if method == "GET" and "$filter" in url:
            app = api if "-api'" in url else spa
            return {"value": [app] * matches}
        if method == "GET":
            return {"appId": "app-api", "identifierUris": ["api://app-api"]}
        return {}

    return graph


def test_renaming_existing_apps_changes_only_display_texts():
    calls = []
    entra.rename_existing(_rename_graph(calls), name="cvf-dev", environment=None)
    patches = {u.rsplit("/", 1)[1]: b for m, u, b in calls if m == "PATCH"}
    assert patches["obj-spa"] == {"displayName": "OccipLab"}
    api = patches["obj-api"]
    assert api["displayName"] == "OccipLab API"
    scope, other = api["api"]["oauth2PermissionScopes"]
    assert scope["id"] == "s-1" and scope["value"] == "access_as_user" and scope["adminConsentDisplayName"].startswith("Use OccipLab")
    assert other["adminConsentDisplayName"] == "keep"
    assert api["api"]["requestedAccessTokenVersion"] == 2 and api["api"]["preAuthorizedApplications"]
    role, other_role = api["appRoles"]
    assert role["id"] == "r-1" and role["value"] == "Worker" and role["displayName"] == "OccipLab worker"
    assert other_role["displayName"] == "keep"
    assert not any("identifierUris" in (b or {}) or "spa" in (b or {}) for _, _, b in calls)


@pytest.mark.parametrize("matches", [0, 2])
def test_renaming_changes_nothing_unless_each_name_matches_exactly_one_app(matches):
    calls = []
    with pytest.raises(SystemExit):
        entra.rename_existing(_rename_graph(calls, matches=matches), name="cvf-dev", environment=None)
    assert not [c for c in calls if c[0] == "PATCH"]


def test_renaming_refuses_an_app_that_is_not_the_one_the_script_made():
    calls = []
    with pytest.raises(SystemExit):
        entra.rename_existing(_rename_graph(calls, api_extra={"identifierUris": ["api://someone-else"]}), name="cvf-dev", environment=None)
    assert not [c for c in calls if c[0] == "PATCH"]


def test_a_hostile_name_is_refused_before_any_request():
    calls = []
    with pytest.raises(SystemExit):
        entra.rename_existing(_rename_graph(calls), name="x' or displayName ne 'y", environment=None)
    assert not calls
