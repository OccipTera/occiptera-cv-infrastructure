"""Create the Entra ID app registrations OccipLab needs, through Microsoft Graph (via the Azure CLI).

    az login
    python infra/entra/entra_setup.py --name cvfoundry-dev --spa-redirect https://<your SPA host>/ \
        --spa-redirect http://localhost:5173/ [--worker-principal-id <object id of the workers' managed identity>]

Add ``--dry-run`` to print every request without sending any (nothing is created).

The apps show as "OccipLab" (the SPA) and "OccipLab API" on the Microsoft sign-in and consent screens; ``--environment dev`` adds
" (dev)" to both. ``--rename-existing`` does not create anything: it finds the apps an earlier run made (``<name>-api`` and
``<name>-spa``) and changes only their display names and consent texts, keeping every id, identifier URI, scope value, role value
and redirect URI.

What it makes, and why (see docs/auth.md):

* an **API app** that exposes the delegated scope ``access_as_user`` and an app role ``Worker`` (for the workers' managed
  identity), issuing version 2.0 access tokens (the API validates the ``login.microsoftonline.com/<tenant>/v2.0`` issuer);
* a **SPA app** the browser signs in with (authorisation code + PKCE, no secret), allowed to use ``access_as_user`` without a
  consent prompt (it is pre-authorised on the API app);
* optionally, the ``Worker`` role assigned to the workers' managed identity.

At the end it prints the values for the API's settings and for ``infra/parameters/*.bicepparam``. It is safe to read first and
run once per environment; creating does not look for existing apps, so running it twice makes two sets (delete the extra ones). Give ``--environment`` so dev and prod apps can be told apart.

Not run against a real tenant when written: use ``--dry-run`` first and read the requests.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Callable
from typing import Any

GRAPH = "https://graph.microsoft.com/v1.0"
SCOPE_NAME = "access_as_user"
ROLE_NAME = "Worker"
NAME_PATTERN = re.compile(r"[A-Za-z0-9._-]+")

Graph = Callable[[str, str, dict[str, Any] | None], dict[str, Any]]


PRODUCT = "OccipLab"


def display_names(environment: str | None) -> tuple[str, str]:
    """The names people see on the Microsoft screens: (API app, SPA app)."""
    suffix = f" ({environment})" if environment else ""
    return f"{PRODUCT} API{suffix}", f"{PRODUCT}{suffix}"


SCOPE_TEXTS = {
    "adminConsentDisplayName": f"Use {PRODUCT} as the signed-in user",
    "adminConsentDescription": f"Lets the app call the {PRODUCT} API on behalf of the signed-in user.",
    "userConsentDisplayName": f"Use {PRODUCT} on your behalf",
    "userConsentDescription": f"Lets the app call the {PRODUCT} API on your behalf.",
}
ROLE_TEXTS = {
    "displayName": f"{PRODUCT} worker",
    "description": f"A queue worker that reports run progress and results to the {PRODUCT} API.",
}


def api_app_body(name: str, scope_id: str, role_id: str, environment: str | None = None) -> dict[str, Any]:
    """The API app: v2 tokens, the delegated scope, and the Worker app role."""
    return {
        "displayName": display_names(environment)[0],
        "signInAudience": "AzureADMyOrg",
        "api": {
            "requestedAccessTokenVersion": 2,
            "oauth2PermissionScopes": [
                {
                    "id": scope_id,
                    "value": SCOPE_NAME,
                    "type": "User",
                    "isEnabled": True,
                    **SCOPE_TEXTS,
                }
            ],
        },
        "appRoles": [
            {
                "id": role_id,
                "value": ROLE_NAME,
                **ROLE_TEXTS,
                "allowedMemberTypes": ["Application"],
                "isEnabled": True,
            }
        ],
    }


def spa_app_body(name: str, redirect_uris: list[str], api_app_id: str, scope_id: str, environment: str | None = None) -> dict[str, Any]:
    """The SPA app: public client for the browser, asking for the API's scope."""
    return {
        "displayName": display_names(environment)[1],
        "signInAudience": "AzureADMyOrg",
        "spa": {"redirectUris": redirect_uris},
        "requiredResourceAccess": [
            {"resourceAppId": api_app_id, "resourceAccess": [{"id": scope_id, "type": "Scope"}]}
        ],
    }


def pre_authorize_body(api_app: dict[str, Any], spa_app_id: str, scope_id: str) -> dict[str, Any]:
    """Let the SPA use the scope without asking each user to consent.

    The whole ``api`` object is sent again with the addition, so the update cannot be read as replacing the scope with nothing.
    """
    return {"api": {**api_app["api"], "preAuthorizedApplications": [{"appId": spa_app_id, "delegatedPermissionIds": [scope_id]}]}}


def role_assignment_body(worker_principal_id: str, api_service_principal_id: str, role_id: str) -> dict[str, Any]:
    return {"principalId": worker_principal_id, "resourceId": api_service_principal_id, "appRoleId": role_id}


def run(graph: Graph, *, name: str, redirect_uris: list[str], tenant_id: str, worker_principal_id: str | None,
        environment: str | None = None) -> dict[str, str]:
    """Do the whole setup through ``graph(method, url, body)``; returns the values to configure the app with."""
    scope_id, role_id = str(uuid.uuid4()), str(uuid.uuid4())

    api_definition = api_app_body(name, scope_id, role_id, environment)
    api_app = graph("POST", f"{GRAPH}/applications", api_definition)
    api_app_id = api_app["appId"]
    # The Application ID URI can only be set once the app has an id.
    graph("PATCH", f"{GRAPH}/applications/{api_app['id']}", {"identifierUris": [f"api://{api_app_id}"]})
    api_sp = graph("POST", f"{GRAPH}/servicePrincipals", {"appId": api_app_id})

    spa_app = graph("POST", f"{GRAPH}/applications", spa_app_body(name, redirect_uris, api_app_id, scope_id, environment))
    graph("POST", f"{GRAPH}/servicePrincipals", {"appId": spa_app["appId"]})
    graph("PATCH", f"{GRAPH}/applications/{api_app['id']}", pre_authorize_body(api_definition, spa_app["appId"], scope_id))

    if worker_principal_id:
        graph(
            "POST",
            f"{GRAPH}/servicePrincipals/{api_sp['id']}/appRoleAssignedTo",
            role_assignment_body(worker_principal_id, api_sp["id"], role_id),
        )

    return {
        "tenantId": tenant_id,
        "AUTH_ISSUERS": f"https://login.microsoftonline.com/{tenant_id}/v2.0",
        "AUTH_CLIENT_ID": spa_app["appId"],
        "AUTH_API_AUDIENCE": f"api://{api_app_id}",
        "WORKER_API_SCOPE": f"api://{api_app_id}/.default",
        "apiAppObjectId": api_app["id"],
        "apiServicePrincipalId": api_sp["id"],
        "workerRoleId": role_id,
    }


def _find_one(graph: Graph, display_name: str) -> dict[str, Any]:
    found = graph("GET", f"{GRAPH}/applications?$filter=displayName eq '{display_name}'&$select=id,appId,displayName,identifierUris,api,appRoles,spa,requiredResourceAccess", None)
    apps = found.get("value", [])
    if len(apps) != 1:
        raise SystemExit(f"Expected exactly one app named {display_name!r}, found {len(apps)}; nothing was changed.")
    return apps[0]


def rename_existing(graph: Graph, *, name: str, environment: str | None) -> None:
    """Give the apps an earlier run made (``<name>-api``, ``<name>-spa``) the OccipLab names and consent texts.

    Only display texts change. The API app's ``api`` object and ``appRoles`` are sent whole with the same ids and values, so
    nothing is replaced by less; identifier URIs, redirect URIs and application ids are not touched. Both apps are looked up and
    checked before either is changed.
    """
    if not NAME_PATTERN.fullmatch(name):
        raise SystemExit("--name may hold only letters, digits, '.', '_' and '-'.")
    api_name, spa_name = display_names(environment)
    api_app = _find_one(graph, f"{name}-api")
    spa_app = _find_one(graph, f"{name}-spa")
    if f"api://{api_app.get('appId')}" not in (api_app.get("identifierUris") or []):
        raise SystemExit(f"{name}-api does not look like the API app this script made (its identifier URI is not api://<appId>); nothing was changed.")
    needs_api = [r.get("resourceAppId") for r in spa_app.get("requiredResourceAccess") or []]
    if api_app.get("appId") not in needs_api:
        raise SystemExit(f"{name}-spa does not ask for {name}-api's scope; nothing was changed.")
    api = dict(api_app["api"])
    api["oauth2PermissionScopes"] = [
        {**scope, **SCOPE_TEXTS} if scope.get("value") == SCOPE_NAME else scope for scope in api.get("oauth2PermissionScopes", [])
    ]
    roles = [{**role, **ROLE_TEXTS} if role.get("value") == ROLE_NAME else role for role in api_app.get("appRoles", [])]
    graph("PATCH", f"{GRAPH}/applications/{api_app['id']}", {"displayName": api_name, "api": api, "appRoles": roles})
    graph("PATCH", f"{GRAPH}/applications/{spa_app['id']}", {"displayName": spa_name})
    if graph is not dry_graph:
        after = graph("GET", f"{GRAPH}/applications/{api_app['id']}?$select=appId,identifierUris", None)
        if after.get("appId") != api_app["appId"] or after.get("identifierUris") != api_app.get("identifierUris"):
            raise SystemExit("The API app changed more than its display texts; check it in the portal.")


# -- talking to Graph ---------------------------------------------------------------------------------------------------


def az_graph(method: str, url: str, body: dict[str, Any] | None) -> dict[str, Any]:
    """One Graph call through ``az rest`` (it handles sign-in and tokens)."""
    command = ["az", "rest", "--method", method, "--url", url, "--headers", "Content-Type=application/json"]
    body_file = None
    if body is not None:
        # A file, not the command line: on Windows the shell mangles the quotes of a JSON argument.
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as handle:
            json.dump(body, handle)
            body_file = handle.name
        command += ["--body", f"@{body_file}"]
    try:
        done = subprocess.run(command, capture_output=True, text=True, check=False, shell=sys.platform == "win32")
    finally:
        if body_file:
            os.unlink(body_file)
    if done.returncode != 0:
        raise SystemExit(f"{method} {url} failed:\n{done.stderr.strip()}")
    return json.loads(done.stdout) if done.stdout.strip() else {}


def dry_graph(method: str, url: str, body: dict[str, Any] | None) -> dict[str, Any]:
    if method == "GET":  # reads change nothing, so a dry run shows the real apps and the real requests
        return az_graph(method, url, body)
    print(f"\n{method} {url}")
    if body is not None:
        print(json.dumps(body, indent=2))
    # Plausible ids so the later requests can be shown.
    return {"id": str(uuid.uuid4()), "appId": str(uuid.uuid4())}


def tenant_id() -> str:
    done = subprocess.run(["az", "account", "show", "--query", "tenantId", "-o", "tsv"], capture_output=True, text=True,
                          check=False, shell=sys.platform == "win32")
    if done.returncode != 0 or not done.stdout.strip():
        raise SystemExit("Run `az login` first (could not read the tenant).")
    return done.stdout.strip()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--name", required=True, help="short name, e.g. cvfoundry-dev; only used to find the apps of an earlier run with --rename-existing")
    parser.add_argument("--spa-redirect", action="append", default=[], dest="redirects",
                        help="where the SPA may return after sign-in, e.g. https://app.example.com/ (repeatable)")
    parser.add_argument("--worker-principal-id", help="object id of the workers' managed identity (output workerIdentityPrincipalId)")
    parser.add_argument("--environment", help="added to the display names, e.g. dev gives 'OccipLab (dev)' and 'OccipLab API (dev)'")
    parser.add_argument("--rename-existing", action="store_true",
                        help="rename the apps an earlier run made (<name>-api, <name>-spa) instead of creating any; display texts only")
    parser.add_argument("--dry-run", action="store_true", help="print the requests, send nothing")
    args = parser.parse_args(argv)

    if not args.rename_existing and not args.redirects:
        raise SystemExit("--spa-redirect is required (unless --rename-existing)")
    for uri in args.redirects:
        if not (uri.startswith("https://") or uri.startswith("http://localhost")):
            raise SystemExit(f"Redirect {uri!r} must be https:// (or http://localhost for development)")

    graph = dry_graph if args.dry_run else az_graph
    if args.rename_existing:
        rename_existing(graph, name=args.name, environment=args.environment)
        print("Dry run: nothing was changed." if args.dry_run else "Renamed. No id, identifier URI, scope value, role value or redirect URI was changed.")
        return 0
    tenant = "<tenant id>" if args.dry_run else tenant_id()
    values = run(graph, name=args.name, redirect_uris=args.redirects, tenant_id=tenant, worker_principal_id=args.worker_principal_id,
                 environment=args.environment)

    print("\n--- settings ---")
    print("API environment (the API's .env or the container app):")
    for key in ("AUTH_ISSUERS", "AUTH_CLIENT_ID", "AUTH_API_AUDIENCE"):
        print(f"  {key}={values[key]}")
    print("Workers (cloud):")
    print(f"  WORKER_API_SCOPE={values['WORKER_API_SCOPE']}   (leave WORKER_SHARED_SECRET unset)")
    print("infra/parameters/*.bicepparam:")
    print(f"  param authIssuers = ['{values['AUTH_ISSUERS']}']")
    print(f"  param authClientId = '{values['AUTH_CLIENT_ID']}'")
    print(f"  param authApiAudience = '{values['AUTH_API_AUDIENCE']}'")
    if not args.worker_principal_id:
        print("\nThe Worker role is not assigned yet: the workers' identity only exists after the first Bicep deployment.")
        print("Then assign it (put the identity's object id, the Bicep output workerIdentityPrincipalId, in place of <worker>):")
        print(
            "  az rest --method POST --headers Content-Type=application/json "
            f"--url {GRAPH}/servicePrincipals/{values['apiServicePrincipalId']}/appRoleAssignedTo "
            f"--body '{json.dumps(role_assignment_body('<worker>', values['apiServicePrincipalId'], values['workerRoleId']))}'"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
