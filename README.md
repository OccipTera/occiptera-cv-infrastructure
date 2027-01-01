# occiptera-cv-infrastructure

The OccipLab Azure infrastructure: Bicep templates, the Entra setup script, the deployment
pipelines every other repository reuses, and the scripts that make the deployment identities.

| Part | What it is |
|---|---|
| `main.bicep`, `modules/`, `parameters/` | The templates and the `dev` / `prod` parameter files |
| `entra/entra_setup.py` | Creates the Entra app registrations sign-in needs (API app with scope `access_as_user` and app role `Worker`, SPA app); `--dry-run` prints every request and sends nothing |
| `.github/workflows/python-ci.yml`, `build-image.yml`, `deploy-app.yml` | Reusable workflows the other repositories call as `OccipTera/occiptera-cv-infrastructure/.github/workflows/<file>@v1` |
| `scripts/setup-deploy-identities.sh` | One deployment identity per repository per environment (federated credential, no secret), each allowed to touch only what that repository deploys |
| `scripts/setup-local-dev.sh` | Access for services you run on your own machine against dev: a service principal for your containers with the API's Worker role, and for it and for you the storage data roles, App Configuration Data Reader and Key Vault Secrets User; with `--queue-prefix` your own work queues; with `--env-file` the secrets file with the store's address and a generated `WORKER_SHARED_SECRET`. Run again to reuse it; it creates a secret only with `--env-file` |
| `scripts/prune_registry.py` | Removes old images from the dev registry; the deploy workflow runs it after each dev deployment (see [Registry pruning](#registry-pruning-dev)). Without `--delete` it only says what it would remove |
| `scripts/set-environment-variables.sh` | Sets the GitHub Environment variables every repository's pipeline reads |
| `.github/workflows/publish-bundle.yml`, `scripts/bundle/` | Builds, signs and publishes a worker's runtime bundle and opens the API pull request that pins it (see [Runtime bundles](#runtime-bundles)) |
| `tests/` | Checks the workflows and the templates agree with each other |

## What the templates create
Monitoring (daily-capped), managed identities, Storage (Tables/Blob/Queues, no account keys), Redis
(optional; off in `dev`, on in `prod`), Key Vault (RBAC), ACR (identity pulls), a Container Apps
environment (Consumption plus an optional serverless T4 GPU profile), the API container app
(`cvf-<env>-api`), a Static Web App (`cvf-<env>-spa`), with `enableSite` (on in `dev.bicepparam`, off in
`prod.bicepparam`) a second Free Static Web App for the company site (`cvf-<env>-site`), and the queue-driven worker Jobs: `media`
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
values. In dev the API reads the store when it starts; the workers do not yet, and their `env` stays
their source until they are switched over. `PLAYBACK_COPY_ENABLED` is written from the parameter `playbackCopyEnabled`
(on in dev), so change it there: a value edited in the portal is overwritten by the next deployment.
One-time step: run `scripts/setup-deploy-identities.sh` again so the deploy identity gets App
Configuration Data Owner. `scripts/setup-local-dev.sh` grants a developer App Configuration Data
Reader and, with `--env-file`, writes the store's address to the secrets file.

The Free tier costs nothing and allows 1,000 requests a day (resetting at midnight UTC; a service reads the store
once when it starts, and a deployment writes one request per value), 10 MB, and three Free stores per region in a
subscription. It has no soft delete.

### Moving an existing store to the Free tier
Azure does not move a store down to Free: a deployment that tries fails on the `appconfig` module and leaves the
store as it is. The store has to be deleted, and the next deployment recreates it with the same name. A what-if or
`az deployment group validate` does not catch this: both accept the change. While there is no store, an API replica
cannot start, so delete it only when the deployment can run straight after. Merging to `development` deploys at
once, so delete the store just before merging.

1. Look for values the templates do not write (they would be lost; put them in the templates first):
   `az appconfig kv list --endpoint https://<store>.azconfig.io --auth-mode login --all --query "[?tags.managedBy!='bicep'].{key:key,label:label}" -o table`
   and for role assignments made by hand on the store:
   `az role assignment list --scope <store resource id> --query "[].{role:roleDefinitionName,who:principalName}" -o table`.
2. `az appconfig delete -n <store> -g <group> --yes`. A Developer store is gone at once and its name is free. (A store
   with soft delete, Standard or Premium, also needs `az appconfig purge -n <store> --yes` before the name can be used.)
3. Run the `Deploy infrastructure` workflow.
4. Run `scripts/setup-local-dev.sh dev <group>` again (without `--env-file`: the store's address and your secrets file
   stay as they are), and grant again any other role you had added by hand.

## What dev costs while idle
`dev.bicepparam` keeps the fixed cost down; `prod.bicepparam` leaves these at their defaults.

| Parameter | Default | Dev | Effect in dev |
|---|---|---|---|
| `apiMinReplicas` | 1 | 0 | The API sleeps when nobody calls it and is not billed then; the first request afterwards waits for it to start. A running connector or an open browser tab keeps it awake, at the active rate |
| `mediaMaxExecutions` | 3 | 1 | Uploads are checked one after another |
| `playbackMaxExecutions` | 2 | 1 | One playback copy at a time |

### Registry pruning (dev)
After each dev deployment the workflow runs `scripts/prune_registry.py --delete`. It keeps the 5 newest images of
`cvf-api` and `cvf-worker-media`, the newest of `cvf-worker-tracking` and `cvf-worker-training`, every image a
container app (any active revision) or a job refers to, and the parts of every image it keeps. Other repositories
are left alone, and so is anything locked (a manifest, a tag or a repository). If it cannot read what is in use, or
the API app does not run an image from the registry, it deletes nothing and the run fails. Just before deleting it
reads again, and spares what has since been tagged or deployed. It refuses any environment
but dev. A removed image cannot be deployed again: to go back that far, build it again from its commit.

A weekly workflow (`prune-registry.yml`, Mondays 03:17 UTC, dev only, the same concurrency group as the deployment) runs it too, so the
registry is trimmed between deployments. Started by hand it is a dry run unless its `delete` input is ticked.

To see what it would remove, changing nothing:
```
python scripts/prune_registry.py --environment dev --registry <name> --resource-group <group>
```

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

Where `enableSite` is on, `occiptera-cv-site` has its own identity, which may change only `cvf-<env>-site` (the
script skips it while that app does not exist). Create the `<env>` environment in that repository first;
`set-environment-variables.sh` sets `SWA_NAME` to `cvf-<env>-site` for it and to `cvf-<env>-spa` for the others.
To set up only the site, give the script an ids file that holds just the `occiptera-cv-site` line.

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

## Runtime bundles

`publish-bundle.yml` is started by `gh workflow run` (a worker repository's `bundle-v*` tag workflow, or by hand) on the `development` branch. Its inputs are
all untrusted and are checked before any secret is used (`scripts/bundle/validate_inputs.py`): role `tracking` or `training`, version `X.Y.Z`, core_ref `vX.Y.Z`,
and for a published run role_ref = the worker's tag `bundle-vX.Y.Z` (the same version) on its `development` branch, with `bundle.yaml` naming the role and
`requirements_core.txt` pinning core_ref.

| Job | Holds | Does |
|---|---|---|
| `guard` | `contents: read` only (no environment, no secret, no variable, no `id-token`) | reads the worker with git only, validates, resolves the tag to a commit |
| `build` | `contents: read` only (no environment, no secret, no `id-token`) | builds the worker's code into unsigned layer archives |
| `sign` | environment `dev` (required reviewer: the one approval of a run): `BUNDLE_SIGNING_KEY`, `BUNDLE_CODE_KEY_MASTER` | this repository's code only: encrypts the code layer, signs the manifest; the key must be in `scripts/bundle/trusted_keys.json` |
| `publish` | environment `bundle-publish`: Azure login (`AZURE_*`, `STORAGE_ACCOUNT`), no signing key | uploads (checks every digest and the signature first) |
| `pin-api` | environment `bundle-publish`: `API_PR_APP_ID`, `API_PR_APP_KEY` (a GitHub App on `occiptera-cv-api` only) | re-reads the manifest from the container, verifies it, edits one block of the API's `bundles.yaml` and opens a pull request; never merges |

A run asks for approval once, at `sign`: environment `dev` keeps its required reviewer, so the owner approves right before the signing keys are used (after the build).
`publish` and `pin-api` use environment `bundle-publish`: no required reviewer, a deployment branch policy of `development` only, the variables `AZURE_CLIENT_ID`,
`AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID`, `STORAGE_ACCOUNT` and the secrets `API_PR_APP_ID`, `API_PR_APP_KEY`, and its own Azure federated credential (subject
`environment:bundle-publish`). The App key therefore never shares an environment with the signing key, and `deploy.yml` keeps its gate on `dev`. Re-running only a failed
`publish` or `pin-api` job does not ask again (same inputs, same workflow commit, artifacts kept 1 day).

Setup, in this order, before the first run after the merge (until then a run asks three times, on `dev`): create environment `bundle-publish` with a deployment branch
policy of `development` only and no reviewer; set its variables and secrets (copy them from `dev`, then delete the `API_PR_APP_*` secrets from `dev`); create the
federated credential for subject `environment:bundle-publish` on the identity `AZURE_CLIENT_ID` names; merge. GitHub creates a missing environment on first use with
no branch policy, so create it before the merge. A build-only run (`publish` off) needs no approval and no environment.

`scripts/bundle/trusted_keys.json` lists the public keys the pipeline accepts (the same ones the connector embeds); changing it is a reviewed pull request.
`build_local.py` still builds and signs on one machine (with a throwaway key); `--stage-only` is the pipeline's build half. `build-bundle.yml` is not used.
