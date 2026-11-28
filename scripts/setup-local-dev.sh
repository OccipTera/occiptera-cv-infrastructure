#!/usr/bin/env bash
# Let services you run on your own machine work against the dev environment: its settings store, storage, queues and sign-in.
#
#   scripts/setup-local-dev.sh dev <resource-group> [--queue-prefix <name>-] [--env-file <path>] [--dry-run]
#
# What it does (safe to run again; it reuses what exists):
#   1. App registration "cvf-dev-local" and its service principal (single tenant, no redirect URIs): the identity of the
#      containers you run in Docker. Runs from an IDE or a terminal use your own `az login` instead.
#   2. The API's "Worker" app role for that service principal (local GPU workers serving the dev API).
#   3. For the service principal AND for you (the signed-in user): Storage Blob, Queue and Table Data Contributor and Storage Blob Delegator (what the API identity holds, for upload links) on the dev
#      storage account, App Configuration Data Reader on the settings store, Key Vault Secrets User on the vault.
#   4. With --queue-prefix: your own copies of the work queues (<prefix>jobs-media, ...), so a local API's runs reach only your
#      local workers. Data roles cannot create queues, so they are created here through the management API.
#   5. With --env-file: a new client secret (1 year), the store's address and a generated WORKER_SHARED_SECRET, written to that file (normally the
#      workspace's dev/.secrets.env) with owner-only permissions. The secret is never printed. Without --env-file no secret is created.
# Run it as someone who may create app registrations, grant app roles and create role assignments. Dev only: production is
# configured by its deployment pipeline and nobody runs local services against it.
# To stop for good: delete the app registration (az ad app delete --id <client id>), then the role assignments of your user.
set -euo pipefail
# Git Bash on Windows would turn /subscriptions/... into a Windows path.
export MSYS_NO_PATHCONV=1

USAGE="usage: setup-local-dev.sh dev <resource-group> [--queue-prefix <name>-] [--env-file <path>] [--dry-run]"
ENVIRONMENT="${1:?$USAGE}"
GROUP="${2:?$USAGE}"
shift 2
ENV_FILE=""
PREFIX=""
DRY=""
while [ $# -gt 0 ]; do
  case "$1" in
    --env-file) ENV_FILE="${2:?$USAGE}"; shift 2 ;;
    --queue-prefix) PREFIX="${2:?$USAGE}"; shift 2 ;;
    --dry-run) DRY="--dry-run"; shift ;;
    *) echo "$USAGE" >&2; exit 2 ;;
  esac
done
[ "$ENVIRONMENT" = "dev" ] || { echo "only dev: production is configured by its pipeline, not from a developer machine" >&2; exit 2; }
if [ -n "$PREFIX" ] && ! [[ "$PREFIX" =~ ^[a-z0-9]([a-z0-9-]{0,14}[a-z0-9])?-$ ]]; then
  echo "--queue-prefix must be lower-case letters, digits and dashes, end with a dash and be at most 17 characters (for example: alex-)" >&2
  exit 2
fi
if [ -n "$ENV_FILE" ] && [ -e "$ENV_FILE" ]; then
  echo "$ENV_FILE already exists; remove it first or choose another path (a new secret would be lost)" >&2; exit 1
fi

BASE="cvf-${ENVIRONMENT}"
NAME="${BASE}-local"
run() { echo "+ $*"; [ "$DRY" = "--dry-run" ] || "$@"; }

TENANT="$(az account show --query tenantId -o tsv)"
API_APP="${BASE}-api"

# What the API itself is configured with: the id of its Entra app (the audience of the tokens it accepts).
API_AUDIENCE="$(az containerapp show -n "$API_APP" -g "$GROUP" \
  --query "properties.template.containers[0].env[?name=='AUTH_API_AUDIENCE'].value | [0]" -o tsv)"
[ -n "$API_AUDIENCE" ] || { echo "could not read AUTH_API_AUDIENCE from $API_APP in $GROUP" >&2; exit 1; }
API_APP_ID="${API_AUDIENCE#api://}"
API_SP="$(az ad sp list --filter "appId eq '$API_APP_ID'" --query '[0].id' -o tsv)"
WORKER_ROLE_ID="$(az ad app show --id "$API_APP_ID" --query "appRoles[?value=='Worker'] | [0].id" -o tsv)"
[ -n "$API_SP" ] && [ -n "$WORKER_ROLE_ID" ] || { echo "the API's Entra app ($API_APP_ID) has no service principal or no 'Worker' role in this tenant" >&2; exit 1; }

STORAGE_ID="$(az storage account list -g "$GROUP" --query '[0].id' -o tsv)"
STORAGE_NAME="$(az storage account list -g "$GROUP" --query '[0].name' -o tsv)"
VAULT_ID="$(az keyvault list -g "$GROUP" --query '[0].id' -o tsv)"
STORE_ID="$(az appconfig list -g "$GROUP" --query '[0].id' -o tsv)"
STORE_ENDPOINT="$(az appconfig list -g "$GROUP" --query '[0].endpoint' -o tsv)"
[ -n "$STORAGE_ID" ] || { echo "no storage account in $GROUP" >&2; exit 1; }
[ -n "$VAULT_ID" ] || { echo "no Key Vault in $GROUP" >&2; exit 1; }
[ -n "$STORE_ID" ] || { echo "no App Configuration store in $GROUP: deploy the infrastructure with enableAppConfiguration = true first" >&2; exit 1; }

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
ME_ID="$(az ad signed-in-user show --query id -o tsv)"

# 2. The API's Worker role (service principal only).
HAS_ROLE="$(az rest --method GET --url "https://graph.microsoft.com/v1.0/servicePrincipals/${SP_ID}/appRoleAssignments" \
  --query "value[?appRoleId=='${WORKER_ROLE_ID}'] | length(@)" -o tsv 2>/dev/null || echo 0)"
if [ "${HAS_ROLE:-0}" = "0" ]; then
  run az rest --method POST --url "https://graph.microsoft.com/v1.0/servicePrincipals/${API_SP}/appRoleAssignedTo" \
    --headers "Content-Type=application/json" \
    --body "{\"principalId\":\"${SP_ID}\",\"resourceId\":\"${API_SP}\",\"appRoleId\":\"${WORKER_ROLE_ID}\"}" -o none
else
  echo "the Worker role is already assigned"
fi

# 3. Data roles, for the service principal and for you.
grant() {  # <principal id> <principal type> <role> <scope> <what, for the message>
  local has
  has="$(az role assignment list --assignee "$1" --scope "$4" --role "$3" --query 'length(@)' -o tsv 2>/dev/null || echo 0)"
  if [ "${has:-0}" = "0" ]; then
    run az role assignment create --assignee-object-id "$1" --assignee-principal-type "$2" --role "$3" --scope "$4" -o none
  else
    echo "$3 on $5 is already assigned ($2)"
  fi
}
for principal in "$SP_ID ServicePrincipal" "$ME_ID User"; do
  set -- $principal
  for role in "Storage Blob Data Contributor" "Storage Blob Delegator" "Storage Queue Data Contributor" "Storage Table Data Contributor"; do
    grant "$1" "$2" "$role" "$STORAGE_ID" "$STORAGE_NAME"
  done
  grant "$1" "$2" "App Configuration Data Reader" "$STORE_ID" "the settings store"
  grant "$1" "$2" "Key Vault Secrets User" "$VAULT_ID" "the vault"
done

# 4. Your own queues.
if [ -n "$PREFIX" ]; then
  for queue in jobs-media jobs-tracking jobs-reanchor jobs-training; do
    for name in "${PREFIX}${queue}" "${PREFIX}${queue}-poison"; do
      run az rest --method PUT --url "https://management.azure.com${STORAGE_ID}/queueServices/default/queues/${name}?api-version=2023-05-01" \
        --body '{}' -o none
    done
  done
fi

# 5. The secrets file.
if [ -n "$ENV_FILE" ]; then
  if [ "$DRY" = "--dry-run" ]; then
    echo "+ az ad app credential reset --id $CLIENT_ID --append --years 1   (secret goes into $ENV_FILE, never to the screen)"
    echo "+ write $ENV_FILE"
  else
    SECRET="$(az ad app credential reset --id "$CLIENT_ID" --append --years 1 --display-name "local-$(date +%Y%m%d)" --query password -o tsv)"
    SHARED="$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n')"
    umask 077
    cat > "$ENV_FILE" <<EOF
# Written by the infrastructure repository's scripts/setup-local-dev.sh. Holds secrets: never commit it.
# Every service reads this file as its process environment, which overrides the settings store and its own appsettings.json.
#
# The identity the containers sign in with (runs from an IDE use az login instead).
AZURE_TENANT_ID=${TENANT}
AZURE_CLIENT_ID=${CLIENT_ID}
AZURE_CLIENT_SECRET=${SECRET}
# The settings store: with this set, every service reads its labelled keys from it. Delete the line to use only the defaults files.
APP_CONFIG_ENDPOINT=${STORE_ENDPOINT%/}
#
# Your local API and workers on the deployed dev resources (the main use):
# Shared by your local API and your local workers; the deployed environment never uses it.
WORKER_SHARED_SECRET=${SHARED}
WORKER_API_URL=http://api:8000
${PREFIX:+DISPATCH_QUEUE_PREFIX=${PREFIX}}
# An API with unmerged code must not migrate the shared dev tables, and the store's production checks are off for local runs.
STORAGE_MIGRATIONS_ENABLED=false
AUTH_REQUIRE_PRODUCTION=false
API_DOCS_ENABLED=true
#
# GPU workers only, serving the DEPLOYED dev API: delete WORKER_SHARED_SECRET, WORKER_API_URL and DISPATCH_QUEUE_PREFIX above (the
# store gives the workers the deployed API and its queues), then: docker compose --profile gpu up. While they run they are the only
# consumers of the dev GPU queues; stop them when you are done.
EOF
    echo "wrote $ENV_FILE (owner-only; role assignments can take a few minutes to take effect)"
  fi
else
  echo "no --env-file given: no secret was created. Run again with --env-file <path> to create one and write the file."
fi
echo "local dev: $NAME client id $CLIENT_ID, store $STORE_ENDPOINT, storage $STORAGE_NAME${PREFIX:+, queues ${PREFIX}jobs-*}"
