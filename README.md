# occiptera-cv-infrastructure

The CV Foundry Azure infrastructure: Bicep templates, the Entra setup script, the deployment
pipelines every other repository reuses, and the scripts that make the deployment identities.

| Part | What it is |
|---|---|
| `main.bicep`, `modules/`, `parameters/` | The templates and the `dev` / `prod` parameter files |
| `entra/entra_setup.py` | Creates the Entra app registrations sign-in needs (API app with scope `access_as_user` and app role `Worker`, SPA app); `--dry-run` prints every request and sends nothing |
| `.github/workflows/python-ci.yml`, `build-image.yml`, `deploy-app.yml` | Reusable workflows the other repositories call as `OccipTera/occiptera-cv-infrastructure/.github/workflows/<file>@v1` |
| `scripts/setup-deploy-identities.sh` | One deployment identity per repository per environment (federated credential, no secret), each allowed to touch only what that repository deploys |
| `scripts/setup-local-dev.sh` | Access for services you run on your own machine against dev (the workspace profiles `dev` and `dev-remote`): a service principal for your containers with the API's Worker role, and for it and for you the storage data roles, App Configuration Data Reader and Key Vault Secrets User; with `--queue-prefix` your own work queues; with `--env-file` the workspace's `dev/.secrets.env`. Run again to reuse it; it creates a secret only with `--env-file` |
| `scripts/set-environment-variables.sh` | Sets the GitHub Environment variables every repository's pipeline reads |
| `tests/` | Checks the workflows and the templates agree with each other |

## What the templates create
Monitoring (daily-capped), managed identities, Storage (Tables/Blob/Queues, no account keys), Redis
(optional; off in `dev`, on in `prod`), Key Vault (RBAC), ACR (identity pulls), a Container Apps
environment (Consumption plus an optional serverless T4 GPU profile), the API container app
(`cvf-<env>-api`), a Static Web App (`cvf-<env>-spa`), and the queue-driven worker Jobs: `media`
(CPU) and `tracking` and `training` (T4 profile, only when `enableGpuProfile` is true). Each worker
job scales from zero on its queues, runs one message per execution (`WORKER_MODE=single`) and calls
the API back with a token from its managed identity (`WORKER_API_SCOPE`).

## Settings store (App Configuration)
`enableAppConfiguration` (on in `dev.bicepparam`, off in `prod.bicepparam`) creates a Free-tier App
Configuration store (`modules/appconfig.bicep`), Entra-only with local auth off. The deployment writes
the environment's values — storage endpoints, sign-in, CORS, the feature switches — under the label
`envName`, tagged `managedBy=bicep`; secrets are written as Key Vault references, never plain values.
The containers do not read the store yet: their `env` stays the source until it is switched over.
One-time step: run `scripts/setup-deploy-identities.sh` again so the infrastructure deploy identity
gets App Configuration Data Owner (it writes the key-values as its own identity). A developer gets
access with `scripts/setup-local-dev.sh` (App Configuration Data Reader, and with `--env-file` the
store's address in `dev/.secrets.env`).

## Check
```
az bicep build --file main.bicep --stdout > /dev/null
az bicep build-params --file parameters/dev.bicepparam --stdout > /dev/null
python entra/entra_setup.py --name ci --spa-redirect https://app.example.com/ --dry-run
pip install pytest pyyaml
python -m pytest -q tests
```

## Deploying
This repository deploys only the infrastructure. It never changes what runs in the apps: before
every deployment it reads the images that are live (the services deploy those themselves) and hands
them to the templates, so an infrastructure change cannot roll a service back to a placeholder.
Each service repository builds and deploys its own image through the reusable workflows; a push to
`development` means dev, and a manual run can choose prod.

One-time setup per environment: run `scripts/setup-deploy-identities.sh <env> <resource-group>`
(after the first deployment), then `scripts/set-environment-variables.sh` to set the GitHub
Environment variables each repository needs: `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`,
`AZURE_SUBSCRIPTION_ID`, `AZURE_RESOURCE_GROUP`, `ACR_NAME`, `SWA_NAME`. The service repositories
also need the secrets `CORE_TOKEN` (to read the core repository) and `CROSS_REPO_TOKEN` (for the
cross-repository checks).

Before the first deployment fill in `parameters/*.bicepparam`: `authIssuers`, `authClientId`,
`authApiAudience` (from your Entra app registrations) and `corsOrigins`.

The other repositories reference this repository's workflows at the tag `v1`. Create that tag once
the workflows are stable, and move it only on purpose: a move changes every repository's CI at once.
