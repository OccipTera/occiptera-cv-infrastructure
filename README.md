# occiptera-cv-infrastructure

The CV Foundry Azure infrastructure: Bicep templates, the Entra setup script, the deployment
pipelines every other repository reuses, and the scripts that make the deployment identities.

| Part | What it is |
|---|---|
| `main.bicep`, `modules/`, `parameters/` | The templates and the `dev` / `prod` parameter files |
| `entra/entra_setup.py` | Creates the Entra app registrations sign-in needs (API app with scope `access_as_user` and app role `Worker`, SPA app); `--dry-run` prints every request and sends nothing |
| `.github/workflows/python-ci.yml`, `build-image.yml`, `deploy-app.yml` | Reusable workflows the other repositories call as `OccipTera/occiptera-cv-infrastructure/.github/workflows/<file>@v1` |
| `scripts/setup-deploy-identities.sh` | One deployment identity per repository per environment (federated credential, no secret), each allowed to touch only what that repository deploys |
| `scripts/setup-local-dev.sh` | Access for services you run on your own machine against dev: a service principal for your containers with the API's Worker role, and for it and for you the storage data roles, App Configuration Data Reader and Key Vault Secrets User; with `--queue-prefix` your own work queues; with `--env-file` the secrets file with the store's address and a generated `WORKER_SHARED_SECRET`. Run again to reuse it; it creates a secret only with `--env-file` |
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

The workers' identity holds Storage Queue Data Contributor on each work queue and its poison queue (to
extend a message while it works and to move a failed one aside), and on the whole account only Storage
Queue Data Reader (the job scaler) and Storage Blob Data Contributor.

An environment deployed before this held Storage Queue Data Message Processor on the whole account. A deployment
does not remove a role assignment, so remove that one once, after the deployment has succeeded and the new
assignments have had about ten minutes to apply (in Git Bash, put `MSYS_NO_PATHCONV=1` in front of the last command):

```
az role assignment list --assignee <worker identity principal id> --role "Storage Queue Data Message Processor" --all --query "[].id" -o tsv
az role assignment delete --ids <that id>
```

## Settings store (App Configuration)
`enableAppConfiguration` (on in `dev.bicepparam`, off in `prod.bicepparam`) creates a Free-tier App
Configuration store (`modules/appconfig.bicep`), Entra-only with local auth off. The deployment writes
one set of the environment's values per service label — `api`, `media-worker`, `tracking-worker`,
`training-worker` — tagged `managedBy=bicep`; a service reads its label plus the unlabelled keys,
which are shared and added by hand in the portal. An empty value clears a default of the service's
own settings file (the emulator connection strings). Secrets are Key Vault references, never plain
values. The containers do not read the store yet: their `env` stays the source until it is switched
over. One-time step: run `scripts/setup-deploy-identities.sh` again so the deploy identity gets App
Configuration Data Owner. `scripts/setup-local-dev.sh` grants a developer App Configuration Data
Reader and, with `--env-file`, writes the store's address to the secrets file.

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

## Cost budget
`budgetAmount` and `budgetContacts` create a monthly budget on the resource group (on in `dev.bicepparam`, off in
`prod.bicepparam`). An enabled budget also needs `budgetStartDate`, as `YYYY-MM-01`; without it the deployment is
refused. For a new budget that is the first day of the month it is created in. Once the budget exists, leave the value
as it is: Azure refuses to change a budget's start date.

## Video ticket secret
The API signs the tickets a video player uses in place of a sign-in. Every restart and replica must share one secret:
the GitHub environment secret `VIDEO_TICKET_SECRET` of this repository goes to Key Vault (`video-ticket-secret`), and
the API reads it from there (its container env, and a Key Vault reference in the settings store for local runs).
The deploy workflow stops before the what-if when it is missing or shorter than 32 characters. A deployment run by
hand without the variable leaves the stored secret as it is, but takes the reference off the API container, and a
deployed API refuses to start without it, so deploy through the workflow.

Set it once per environment, before that environment's first deployment with it, with a different value in each. The
value goes straight into the secret and is never printed or written to a file:

```
openssl rand -base64 48 | gh secret set VIDEO_TICKET_SECRET -R OccipTera/occiptera-cv-infrastructure --env <dev|prod>
```

Rotate it when it may have been exposed:

1. Set a new value with the same command.
2. Run the `Deploy infrastructure` workflow for that environment (for prod, from an approved release plan).
3. Restart the API's active revision (a changed Key Vault value does not create a new revision). Container Apps may
   hold the old value for up to about 30 minutes, so after an exposure check that a ticket issued before the rotation
   is refused, and restart again if it still plays:
   `az containerapp revision list -n cvf-<env>-api -g <group> --query "[?properties.active].name" -o tsv`, then
   `az containerapp revision restart -n cvf-<env>-api -g <group> --revision <name>`.

There is one key at a time: tickets already issued (valid for 30 minutes at most) fail once and the player asks for a
new one.
