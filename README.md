# Infrastructure (Bicep)

Foundation for CV Foundry on Azure (see `plan/02-azure-target-architecture-and-cost.md`).

Creates: monitoring (daily-capped), managed identities, Storage (Tables/Blob/Queues, no account keys),
Redis, Key Vault (RBAC), ACR (identity pulls), a Container Apps environment (Consumption plus an optional
serverless T4 GPU profile), the API container app, a Static Web App, and the queue-driven worker Jobs:
`media` (CPU), and `tracking` and `training` (T4 profile, only when `enableGpuProfile` is true). Each job scales
from zero on its queues, runs one message per execution (`WORKER_MODE=single`) and calls the API back with a token
from its managed identity (`WORKER_API_SCOPE`), so `WORKER_SHARED_SECRET` is set nowhere.

Not yet included: the Azure Files mount for extra SAM 2 checkpoints (each GPU execution downloads a
non-default checkpoint on first use, hash-checked; the default one is in the image).

```
az bicep build -f main.bicep                        # compile; fix anything it reports first
az group create -n cvf-dev -l <region>
az deployment group what-if -g cvf-dev -f main.bicep -p parameters/dev.bicepparam
az deployment group create  -g cvf-dev -f main.bicep -p parameters/dev.bicepparam
```

Before the first deployment fill in `parameters/*.bicepparam`: `authIssuers`, `authClientId`, `authApiAudience` (from your
Entra app registrations, see `docs/auth.md`) and `corsOrigins`.

## After the first deployment (manual, Entra side)

1. **Give the workers' identity the API's `Worker` role.** The API accepts a worker's token only if it carries that app role.
   In the API app registration add an app role named `Worker` (allowed member types: Applications). Then assign it to the worker
   identity (output `workerIdentityPrincipalId`) on the API's enterprise application (portal: Enterprise applications, the API,
   Users and groups, Add assignment; or `az rest` against Microsoft Graph
   `POST /servicePrincipals/{workerIdentityPrincipalId}/appRoleAssignments`). Until this is done every worker call is refused (401).
2. Add `https://<spa hostname>` to `corsOrigins` and redeploy (the storage CORS rule and the API's `CORS_ORIGINS` follow it).
3. Build and push the images, then update the `*Image` parameters (see `.github/workflows/ci.yml` for how they are built).

Status: written but NOT yet compiled or deployed (no Bicep CLI was available when authoring). Run
`az bicep build -f main.bicep` and a `what-if` before the first deploy. Things to confirm the first time: the module API
versions, the GPU workload profile name and the CPU/memory a GPU job may ask for, that the queue scaler authenticates with the
identity (`identity:` on the scale rule), and the built-in role ids in `modules/storage.bicep`.
