#!/usr/bin/env bash
# Let the GPU workers that run in Docker on your own machine work against a cloud environment (dev): one service principal,
# allowed to do exactly what the cloud workers' managed identity does, and an env file for the workspace's compose.cloud.yaml.
#
#   scripts/setup-local-worker.sh <dev|prod> <resource-group> [--env-file <path>] [--dry-run]
#
# What it does (safe to run again; it reuses what exists):
#   1. App registration "cvf-<env>-local-worker" and its service principal (single tenant, no redirect URIs).
#   2. The API's "Worker" app role for it (what the workers' managed identity holds; the API accepts nothing else on /internal/v1).
#   3. Storage Queue Data Contributor and Storage Blob Data Contributor on the environment's storage account (workers never use Tables).
#   4. With --env-file: a new client secret (1 year) and the file the workspace reads, written with owner-only permissions.
#      The secret is never printed. Without --env-file no secret is created.
# Run it as someone who may create app registrations, grant app roles and create role assignments.
#
# Then, in the workspace repository:
#   cp <path> dev/.env.cloud     (or pass --env-file dev/.env.cloud from there)
#   docker compose --env-file .env.cloud -f compose.yaml -f compose.cloud.yaml --profile gpu up --build worker-tracking worker-training
# While they run, these workers are the only consumers of the environment's tracking and training queues. Stop them when done.
# To stop for good: delete the app registration (az ad app delete --id <client id>), which removes its secret and role assignments' principal.
set -euo pipefail
# Git Bash on Windows would turn /subscriptions/... into a Windows path.
export MSYS_NO_PATHCONV=1

USAGE="usage: setup-local-worker.sh <dev|prod> <resource-group> [--env-file <path>] [--dry-run]"
ENVIRONMENT="${1:?$USAGE}"
GROUP="${2:?$USAGE}"
shift 2
ENV_FILE=""
DRY=""
while [ $# -gt 0 ]; do
  case "$1" in
    --env-file) ENV_FILE="${2:?$USAGE}"; shift 2 ;;
    --dry-run) DRY="--dry-run"; shift ;;
    *) echo "$USAGE" >&2; exit 2 ;;
  esac
done

BASE="cvf-${ENVIRONMENT}"
NAME="${BASE}-local-worker"
run() { echo "+ $*"; [ "$DRY" = "--dry-run" ] || "$@"; }

TENANT="$(az account show --query tenantId -o tsv)"
API_APP="${BASE}-api"

# What the API itself is configured with: its address and the id of its Entra app (the audience of the tokens it accepts).
API_FQDN="$(az containerapp show -n "$API_APP" -g "$GROUP" --query properties.configuration.ingress.fqdn -o tsv)"
API_AUDIENCE="$(az containerapp show -n "$API_APP" -g "$GROUP" \
  --query "properties.template.containers[0].env[?name=='AUTH_API_AUDIENCE'].value | [0]" -o tsv)"
[ -n "$API_FQDN" ] && [ -n "$API_AUDIENCE" ] || { echo "could not read the API's address and AUTH_API_AUDIENCE from $API_APP in $GROUP" >&2; exit 1; }
API_APP_ID="${API_AUDIENCE#api://}"
API_SP="$(az ad sp list --filter "appId eq '$API_APP_ID'" --query '[0].id' -o tsv)"
WORKER_ROLE_ID="$(az ad app show --id "$API_APP_ID" --query "appRoles[?value=='Worker'] | [0].id" -o tsv)"
[ -n "$API_SP" ] && [ -n "$WORKER_ROLE_ID" ] || { echo "the API's Entra app ($API_APP_ID) has no service principal or no 'Worker' role in this tenant" >&2; exit 1; }

STORAGE_ID="$(az storage account list -g "$GROUP" --query '[0].id' -o tsv)"
STORAGE_NAME="$(az storage account list -g "$GROUP" --query '[0].name' -o tsv)"
[ -n "$STORAGE_ID" ] || { echo "no storage account in $GROUP" >&2; exit 1; }

# 1. The app registration and its service principal.
CLIENT_ID="$(az ad app list --display-name "$NAME" --query '[0].appId' -o tsv)"
if [ -z "$CLIENT_ID" ]; then
  echo "creating app registration $NAME"
  if [ "$DRY" = "--dry-run" ]; then
    echo "+ az ad app create --display-name $NAME --sign-in-audience AzureADMyOrg"; CLIENT_ID="<client-id-of-$NAME>"
  else
    CLIENT_ID="$(az ad app create --display-name "$NAME" --sign-in-audience AzureADMyOrg --query appId -o tsv)"
  fi
else
  echo "reusing app registration $NAME ($CLIENT_ID)"
fi
SP_ID="$(az ad sp list --filter "appId eq '$CLIENT_ID'" --query '[0].id' -o tsv 2>/dev/null || true)"
if [ -z "$SP_ID" ]; then
  if [ "$DRY" = "--dry-run" ]; then echo "+ az ad sp create --id $CLIENT_ID"; SP_ID="<principal-of-$NAME>"
  else SP_ID="$(az ad sp create --id "$CLIENT_ID" --query id -o tsv)"; fi
fi

# 2. The API's Worker role.
HAS_ROLE="$(az rest --method GET --url "https://graph.microsoft.com/v1.0/servicePrincipals/${SP_ID}/appRoleAssignments" \
  --query "value[?appRoleId=='${WORKER_ROLE_ID}'] | length(@)" -o tsv 2>/dev/null || echo 0)"
if [ "${HAS_ROLE:-0}" = "0" ]; then
  run az rest --method POST --url "https://graph.microsoft.com/v1.0/servicePrincipals/${API_SP}/appRoleAssignedTo" \
    --headers "Content-Type=application/json" \
    --body "{\"principalId\":\"${SP_ID}\",\"resourceId\":\"${API_SP}\",\"appRoleId\":\"${WORKER_ROLE_ID}\"}" -o none
else
  echo "the Worker role is already assigned"
fi

# 3. Storage data roles (queues and blobs only).
for role in "Storage Queue Data Contributor" "Storage Blob Data Contributor"; do
  HAS="$(az role assignment list --assignee "$SP_ID" --scope "$STORAGE_ID" --role "$role" --query 'length(@)' -o tsv 2>/dev/null || echo 0)"
  if [ "${HAS:-0}" = "0" ]; then
    run az role assignment create --assignee-object-id "$SP_ID" --assignee-principal-type ServicePrincipal --role "$role" --scope "$STORAGE_ID" -o none
  else
    echo "$role is already assigned on $STORAGE_NAME"
  fi
done

# 4. The secret and the env file.
if [ -n "$ENV_FILE" ]; then
  if [ -e "$ENV_FILE" ]; then echo "$ENV_FILE already exists; remove it first or choose another path (a new secret would be lost)" >&2; exit 1; fi
  if [ "$DRY" = "--dry-run" ]; then
    echo "+ az ad app credential reset --id $CLIENT_ID --append --years 1   (secret goes into $ENV_FILE, never to the screen)"
    echo "+ write $ENV_FILE"
  else
    SECRET="$(az ad app credential reset --id "$CLIENT_ID" --append --years 1 --display-name "local-$(date +%Y%m%d)" --query password -o tsv)"
    umask 077
    cat > "$ENV_FILE" <<EOF
# Written by scripts/setup-local-worker.sh for compose.cloud.yaml. Holds a secret: never commit it.
DEV_API_URL=https://${API_FQDN}
DEV_API_SCOPE=${API_AUDIENCE}/.default
DEV_QUEUE_URL=https://${STORAGE_NAME}.queue.core.windows.net/
DEV_BLOB_URL=https://${STORAGE_NAME}.blob.core.windows.net/
DEV_TENANT_ID=${TENANT}
DEV_WORKER_CLIENT_ID=${CLIENT_ID}
DEV_WORKER_SECRET=${SECRET}

# compose.yaml still requires these to be set when it is parsed; the cloud override ignores them.
AZURE_STORAGE_CONNECTION_STRING=unused
AZURE_BLOB_CONNECTION_STRING=unused
AZURE_QUEUE_CONNECTION_STRING=unused
WORKER_SHARED_SECRET=unused
EOF
    echo "wrote $ENV_FILE (owner-only; role assignments can take a few minutes to take effect)"
  fi
else
  echo "no --env-file given: no secret was created. Run again with --env-file <path> to create one and write the file."
fi
echo "local worker: $NAME client id $CLIENT_ID, API https://${API_FQDN}, storage $STORAGE_NAME"
