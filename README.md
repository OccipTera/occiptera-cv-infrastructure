# Infrastructure (Bicep)

Foundation for CV Foundry on Azure (see `plan/02-azure-target-architecture-and-cost.md`).

Creates: monitoring (daily-capped), managed identities, Storage (Tables/Blob/Queues, no account keys),
Redis, Key Vault (RBAC), ACR (identity pulls), a Container Apps environment (Consumption plus an optional
serverless T4 GPU profile), the API container app, and a Static Web App.

Not yet included (blocked on plans 03 and 10): the worker ACA Jobs (tracking, training, media) with their
KEDA queue scalers, the Azure Files model mount, and the app-side code that reads these settings.

```
az group create -n cvf-dev -l <region>
az deployment group what-if -g cvf-dev -f main.bicep -p parameters/dev.bicepparam
az deployment group create  -g cvf-dev -f main.bicep -p parameters/dev.bicepparam
```

Status: written but NOT yet compiled or deployed (no Bicep CLI was available when authoring). Run
`az bicep build -f main.bicep` and a `what-if` before the first deploy. Confirm the module API versions,
the GPU workload profile name, and the app environment variable names against the code once plans 03/09
define them.
