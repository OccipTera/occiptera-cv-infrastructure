#!/usr/bin/env bash
# One deployment identity per repository and environment, each allowed to touch only what that repository deploys.
# Run once per environment after the first infrastructure deployment, as someone who may create identities and role assignments.
#
#   scripts/setup-deploy-identities.sh <dev|prod> <resource-group> [--dry-run]
#
# Each identity gets a federated credential (no secret): subject repo:OccipTera/<repo>:environment:<env>.
#   occiptera-cv-infrastructure  Contributor + User Access Administrator + App Configuration Data Owner on the resource group
#                                (it owns the templates and writes the settings store's key-values)
#   occiptera-cv-api             Contributor on the API app only, AcrPush on the registry
#   occiptera-cv-media-worker    Contributor on the media and media playback jobs only (both run its image), AcrPush on the registry
#   occiptera-cv-tracking-worker Contributor on the tracking job only, AcrPush on the registry
#   occiptera-cv-training-worker Contributor on the training job only (none while the job does not exist), AcrPush on the registry
#   occiptera-cv-ui              Contributor on the web app's Static Web App only
#   occiptera-cv-site            Contributor on the site's Static Web App only (when it exists)
set -euo pipefail
# Git Bash on Windows would turn /subscriptions/... into a Windows path.
export MSYS_NO_PATHCONV=1

ENVIRONMENT="${1:?usage: setup-deploy-identities.sh <dev|prod> <resource-group> [--dry-run]}"
GROUP="${2:?usage: setup-deploy-identities.sh <dev|prod> <resource-group> [--dry-run]}"
DRY="${3:-}"
ORG="OccipTera"
BASE="cvf-${ENVIRONMENT}"

run() { echo "+ $*"; [ "$DRY" = "--dry-run" ] || "$@"; }

SUBSCRIPTION="$(az account show --query id -o tsv)"
GROUP_ID="/subscriptions/${SUBSCRIPTION}/resourceGroups/${GROUP}"
REGISTRY_ID="$(az acr list -g "$GROUP" --query '[0].id' -o tsv)"

# GitHub puts the numeric ids of the organisation and the repository in the token's subject when the organisation uses
# immutable (id-based) subjects: repo:<org>@<org id>/<repo>@<repo id>:environment:<env>. Use whichever the repository emits.
oidc_subject() {
  local repo="$1"
  echo "repo:${ORG}@$(gh api "orgs/${ORG}" --jq .id)/${repo}@$(gh api "repos/${ORG}/${repo}" --jq .id):environment:${ENVIRONMENT}"
}

identity() {
  local repo="$1"
  local name="${BASE}-deploy-${repo#occiptera-cv-}"
  run az identity create --name "$name" --resource-group "$GROUP" -o none
  # Safe to run again: update the credential when it already exists.
  for verb in create update; do
  if run az identity federated-credential "$verb" --name "github-${ENVIRONMENT}" --identity-name "$name" --resource-group "$GROUP" \
    --issuer "https://token.actions.githubusercontent.com" --subject "$(oidc_subject "$repo")" \
    --audiences api://AzureADTokenExchange -o none 2>/dev/null; then break; fi
  done
  PRINCIPAL="$(az identity show --name "$name" --resource-group "$GROUP" --query principalId -o tsv 2>/dev/null || echo "<principal-of-${name}>")"
  CLIENT="$(az identity show --name "$name" --resource-group "$GROUP" --query clientId -o tsv 2>/dev/null || echo "<client-of-${name}>")"
}

grant() { run az role assignment create --assignee-object-id "$PRINCIPAL" --assignee-principal-type ServicePrincipal --role "$1" --scope "$2" -o none; }

resource_id() { az resource show -g "$GROUP" -n "$1" --resource-type "$2" --query id -o tsv 2>/dev/null || echo "<id-of-$1>"; }

identity occiptera-cv-infrastructure
grant Contributor "$GROUP_ID"
grant "User Access Administrator" "$GROUP_ID"
grant "App Configuration Data Owner" "$GROUP_ID"
echo "occiptera-cv-infrastructure AZURE_CLIENT_ID=$CLIENT"

# deploy_to <repo> <resource type> <resource>...: the identity and AcrPush on the registry always, so the repository can push its
# image; Contributor on each of the resources that exist. A resource that does not exist yet (the GPU jobs, while enableGpuProfile
# is off) gets no grant: run again after the infrastructure creates it.
deploy_to() {
  local repo="$1" type="$2" resource
  shift 2
  identity "$repo"
  for resource in "$@"; do
    if [ "$DRY" != "--dry-run" ] && ! az resource show -g "$GROUP" -n "$resource" --resource-type "$type" -o none 2>/dev/null; then
      echo "no Contributor for $repo on $resource: it does not exist in $GROUP yet (for the GPU workers: enableGpuProfile is off); run again after the infrastructure creates it"
    else
      grant Contributor "$(resource_id "$resource" "$type")"
    fi
  done
  grant AcrPush "$REGISTRY_ID"
  echo "$repo AZURE_CLIENT_ID=$CLIENT"
}

deploy_to occiptera-cv-api Microsoft.App/containerApps "${BASE}-api"
deploy_to occiptera-cv-media-worker Microsoft.App/jobs "${BASE}-media" "${BASE}-media-playback"
deploy_to occiptera-cv-tracking-worker Microsoft.App/jobs "${BASE}-tracking"
deploy_to occiptera-cv-training-worker Microsoft.App/jobs "${BASE}-training"

identity occiptera-cv-ui
grant Contributor "$(resource_id "${BASE}-spa" Microsoft.Web/staticSites)"
echo "occiptera-cv-ui AZURE_CLIENT_ID=$CLIENT"

# The company site: only its own Static Web App, and no registry (it has no image). Where it is off there is nothing to grant.
if [ "$DRY" != "--dry-run" ] && ! az resource show -g "$GROUP" -n "${BASE}-site" --resource-type Microsoft.Web/staticSites -o none 2>/dev/null; then
  echo "skipped occiptera-cv-site: ${BASE}-site does not exist in $GROUP yet (enableSite is off); run again after the infrastructure creates it"
else
  identity occiptera-cv-site
  grant Contributor "$(resource_id "${BASE}-site" Microsoft.Web/staticSites)"
  echo "occiptera-cv-site AZURE_CLIENT_ID=$CLIENT"
fi

echo "Set AZURE_CLIENT_ID (per repository, from the lines above), AZURE_TENANT_ID, AZURE_SUBSCRIPTION_ID, AZURE_RESOURCE_GROUP,"
echo "ACR_NAME and SWA_NAME as variables of the '${ENVIRONMENT}' environment in each repository (scripts/set-environment-variables.sh)."
