# Infrastructure (Bicep)

Foundation for CV Foundry on Azure (see `plan/02-azure-target-architecture-and-cost.md`).

Creates: monitoring (daily-capped), managed identities, Storage (Tables/Blob/Queues, no account keys),
Redis, Key Vault (RBAC), ACR (identity pulls), a Container Apps environment (Consumption plus an optional
serverless T4 GPU profile), the API container app, a Static Web App, and the queue-driven worker Jobs:
`media` (CPU), and `tracking` and `training` (T4 profile, only when `enableGpuProfile` is true). Each job scales
from zero on its queues, runs one message per execution (`WORKER_MODE=single`) and calls the API back with a token
from its managed identity (`WORKER_API_SCOPE`), so `WORKER_SHARED_SECRET` is set nowhere.

**Redis is optional** (`enableRedis`, false in `dev.bicepparam`, true in `prod.bicepparam`). Off, no cache is created, the API gets
`CACHE_ENABLED=false` and `REALTIME_BACKEND=memory` (live logs and progress stay inside the one API process) and is limited to one replica;
events are lost on a restart and the web app falls back to polling. To turn it back on set `enableRedis = true`. Note that Azure Cache
for Redis is being retired for new instances (a deployment is refused with "create Azure Managed Redis instead"), so `modules/redis.bicep`
must first be moved to `Microsoft.Cache/redisEnterprise` (Azure Managed Redis) before it can be enabled in a new subscription.

Not yet included: the Azure Files mount for extra SAM 2 checkpoints (each GPU execution downloads a
non-default checkpoint on first use, hash-checked; the default one is in the image).

```
az bicep build -f main.bicep                        # compile; fix anything it reports first
az group create -n cvf-dev -l <region>
az deployment group what-if -g cvf-dev -f main.bicep -p parameters/dev.bicepparam
az deployment group create  -g cvf-dev -f main.bicep -p parameters/dev.bicepparam
```

Set `budgetAmount` (and `budgetContacts`) to get a monthly cost budget with e-mail warnings at 80 % and 100 % and when 100 % is forecast;
with a GPU profile that is worth doing before the first real run.

Before the first deployment fill in `parameters/*.bicepparam`: `authIssuers`, `authClientId`, `authApiAudience` (from your
Entra app registrations, see `docs/auth.md`) and `corsOrigins`.

## Deploying from GitHub (`.github/workflows/deploy.yml`)

A manual workflow (Actions tab, choose `dev` or `prod`): it compiles the templates, shows a what-if, deploys the infrastructure,
builds and pushes the four images to the registry tagged with the commit, redeploys with those images, and publishes the web app
(with its `config.json` and Content-Security-Policy). It signs in to Azure with a short-lived token, so no secret is stored.
One-time setup per environment:

1. Create an Entra app (or use a managed identity) for deployments and give it **Contributor** on the resource group
   (and **User Access Administrator** or Owner if the template creates role assignments, which it does).
2. On that app add a **federated credential**: issuer `https://token.actions.githubusercontent.com`, subject
   `repo:<owner>/<repo>:environment:<dev|prod>`.
3. In GitHub, create the Environments `dev` and `prod`, add the variables `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`,
   `AZURE_SUBSCRIPTION_ID`, `AZURE_RESOURCE_GROUP` to each, and add required reviewers to `prod`.

The parameter files read the image names from the environment (`readEnvironmentVariable`), so the first deployment, before any
image exists, starts the apps with a placeholder. It has not been run.

## Entra app registrations (before the first deployment)

`infra/entra/entra_setup.py` creates what sign-in needs through Microsoft Graph (it uses the Azure CLI's sign-in; you need
permission to create app registrations in the tenant):

```
az login
python infra/entra/entra_setup.py --name cvfoundry-dev --spa-redirect https://<spa host>/ --spa-redirect http://localhost:5173/ --dry-run
python infra/entra/entra_setup.py --name cvfoundry-dev --spa-redirect https://<spa host>/ --spa-redirect http://localhost:5173/
```

Read the `--dry-run` output first: it prints every request and sends nothing. It makes an API app (scope `access_as_user`, app role
`Worker`, version 2.0 tokens) and a SPA app (browser sign-in, pre-authorised for the scope, no secret), and prints the values for the
API (`AUTH_ISSUERS`, `AUTH_CLIENT_ID`, `AUTH_API_AUDIENCE`), the workers (`WORKER_API_SCOPE`) and `parameters/*.bicepparam`.
The workers' identity only exists after the first Bicep deployment, so the script ends by printing the exact `az rest` command that assigns
the `Worker` role (fill in the Bicep output `workerIdentityPrincipalId`). Do not run the script twice for one environment: it creates new apps each time. It has not been run against a real tenant.

## What is reachable from the internet (known, accepted for now)

Storage (TLS 1.2, no public blob access, no shared keys), Redis (TLS only, key-authenticated), Key Vault (RBAC only) and the
Container Apps ingress all have public endpoints; access is by identity or key, not by network. Putting Redis and Key Vault behind
private endpoints needs a virtual network joined to the Container Apps environment, which these templates do not create. If your
policy requires it, that is the next piece of infrastructure to add (and Redis then moves off its public endpoint). The Redis key
is stored in Key Vault and given to the API as a secret reference, never as plain text in the container's settings.

## After the first deployment (manual, Entra side)

1. **Give the workers' identity the API's `Worker` role.** The API accepts a worker's token only if it carries that app role.
   In the API app registration add an app role named `Worker` (allowed member types: Applications). Then assign it to the worker
   identity (output `workerIdentityPrincipalId`) on the API's enterprise application (portal: Enterprise applications, the API,
   Users and groups, Add assignment; or `az rest` against Microsoft Graph
   `POST /servicePrincipals/{workerIdentityPrincipalId}/appRoleAssignments`). Until this is done every worker call is refused (401).
2. Add `https://<spa hostname>` to `corsOrigins` and redeploy (the storage CORS rule and the API's `CORS_ORIGINS` follow it).
3. Build and push the images, then update the `*Image` parameters (see `.github/workflows/ci.yml` for how they are built).

Status: compiled and linted clean with Bicep 0.49.2 (all modules, `main.bicep` and both parameter files build); NOT yet deployed.
The compile found one real problem, fixed: the queue scale rule's `identity` is only accepted from `Microsoft.App/jobs@2025-01-01`. CI now compiles them on every change (job `infra`). A what-if and the first deployment need a subscription. Things to confirm the
first time: the GPU workload profile name and the CPU/memory a GPU job may ask for, that the queue scaler authenticates with the
identity, and the built-in role ids in `modules/storage.bicep` (a compile cannot check them).
