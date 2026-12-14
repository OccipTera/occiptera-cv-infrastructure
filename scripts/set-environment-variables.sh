#!/usr/bin/env bash
# Sets the GitHub Environment variables every repository's pipeline reads, from the names the templates produce.
#
#   scripts/set-environment-variables.sh <dev|prod> <resource-group> <repo-client-ids-file> [--dry-run]
#
# <repo-client-ids-file> has one "<repository> <client id>" per line (the lines printed by setup-deploy-identities.sh).
# Needs the GitHub CLI signed in as someone who administers the repositories.
set -euo pipefail

ENVIRONMENT="${1:?usage: set-environment-variables.sh <dev|prod> <resource-group> <client-ids-file> [--dry-run]}"
GROUP="${2:?missing resource group}"
IDS="${3:?missing client-ids file}"
DRY="${4:-}"
ORG="OccipTera"

run() { echo "+ $*"; [ "$DRY" = "--dry-run" ] || "$@"; }

TENANT="$(az account show --query tenantId -o tsv)"
SUBSCRIPTION="$(az account show --query id -o tsv)"
REGISTRY="$(az acr list -g "$GROUP" --query '[0].name' -o tsv)"
API_URL="https://$(az containerapp show --name "cvf-${ENVIRONMENT}-api" --resource-group "$GROUP" --query properties.configuration.ingress.fqdn -o tsv)"
STORAGE_ACCOUNT="$(az storage account list --resource-group "$GROUP" --query '[0].name' -o tsv)"

while read -r repo client || [ -n "${repo:-}" ]; do
  [ -n "${repo:-}" ] || continue
  # The company site deploys to its own Static Web App; every other repository is told the web app's.
  case "$repo" in
    occiptera-cv-site) SWA="cvf-${ENVIRONMENT}-site" ;;
    *) SWA="cvf-${ENVIRONMENT}-spa" ;;
  esac
  for pair in "AZURE_CLIENT_ID=$client" "AZURE_TENANT_ID=$TENANT" "AZURE_SUBSCRIPTION_ID=$SUBSCRIPTION" \
              "AZURE_RESOURCE_GROUP=$GROUP" "ACR_NAME=$REGISTRY" "SWA_NAME=$SWA" "API_URL=$API_URL" "STORAGE_ACCOUNT=$STORAGE_ACCOUNT"; do
    run gh variable set "${pair%%=*}" --body "${pair#*=}" --env "$ENVIRONMENT" --repo "${ORG}/${repo}"
  done
done < <(sed -e 's/ AZURE_CLIENT_ID=/ /' "$IDS")
