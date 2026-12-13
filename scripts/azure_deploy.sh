#!/usr/bin/env bash
# One-command Azure deploy for Hyper-Diligence (minimum version: API + Postgres + Blob).
#
# Prereqs: `az login` on the startup-credit subscription, infra/prod.tfvars filled in.
# Stages exist because the registry must exist before an image can be built into it.
# Stage 2 brings the API up before the slower resources, so a bad image fails fast.
# (It once also produced the API's egress IPs for per-IP Postgres rules; Postgres now
# uses a single "allow Azure services" rule. See docs/OPERATIONS.md.)
# Re-running is safe: every stage is idempotent and ingestion skips filings it already has.
set -euo pipefail

cd "$(dirname "$0")/.."
TFVARS="${TFVARS:-prod.tfvars}"
TF="terraform -chdir=infra"
log() { printf '\n==> %s\n' "$*"; }

[ -f "infra/${TFVARS}" ] || { echo "infra/${TFVARS} missing: copy infra/prod.tfvars.example" >&2; exit 1; }
az account show --query '{subscription:name, id:id}' -o table

log "Registering resource providers (no-op if already registered)"
for ns in Microsoft.App Microsoft.OperationalInsights Microsoft.DBforPostgreSQL Microsoft.ContainerRegistry \
          Microsoft.KeyVault Microsoft.Storage Microsoft.ManagedIdentity Microsoft.Consumption Microsoft.CognitiveServices; do
  az provider register --namespace "$ns" --wait -o none
done

$TF init -input=false -upgrade=false >/dev/null

log "Stage 1/4: resource group, registry, budget"
$TF apply -input=false -auto-approve -var-file="${TFVARS}" \
  -target=azurerm_resource_group.main -target=azurerm_container_registry.main \
  -target=azurerm_consumption_budget_resource_group.main

ACR="$($TF output -raw acr_name)"
TAG="${IMAGE_TAG:-$(git rev-parse --short=12 HEAD)$(git diff --quiet && git diff --cached --quiet || echo -dirty)}"
if az acr repository show-tags -n "$ACR" --repository hyper-diligence -o tsv 2>/dev/null | grep -qx "$TAG"; then
  log "Image hyper-diligence:${TAG} already in ACR ${ACR}; skipping build"
else
  log "Building image hyper-diligence:${TAG} in ACR ${ACR} (cloud build; no local Docker needed)"
  az acr build -r "$ACR" -t "hyper-diligence:${TAG}" . -o none
fi

log "Stage 2/4: Container Apps environment and API"
$TF apply -input=false -auto-approve -var-file="${TFVARS}" -var="image_tag=${TAG}" \
  -target=azurerm_container_app.api

log "Stage 3/4: everything else (Postgres, Key Vault, jobs)"
$TF apply -input=false -auto-approve -var-file="${TFVARS}" -var="image_tag=${TAG}"

RG="$($TF output -raw resource_group)"
API="$($TF output -raw api_name)"
URL="$($TF output -raw api_url)"

log "Stage 4/4: ingest the pinned corpus from EDGAR (~5 min; skips filings already loaded)"
JOB="$($TF output -raw ingest_job)"
EXEC="$(az containerapp job start -n "$JOB" -g "$RG" --query name -o tsv)"
echo "execution: $EXEC"
for _ in $(seq 1 120); do
  STATUS="$(az containerapp job execution show -n "$JOB" -g "$RG" --job-execution-name "$EXEC" --query properties.status -o tsv)"
  [ "$STATUS" = "Running" ] || [ "$STATUS" = "Processing" ] || break
  sleep 15
done
echo "ingest status: $STATUS"
[ "$STATUS" = "Succeeded" ] || { echo "Ingest failed: az containerapp job logs show -n $JOB -g $RG --execution $EXEC --container ingest" >&2; exit 1; }

log "Restarting the API so it rebuilds its in-memory BM25 index over the new chunks"
REV="$(az containerapp revision list -n "$API" -g "$RG" --query '[?properties.active].name | [0]' -o tsv)"
az containerapp revision restart -n "$API" -g "$RG" --revision "$REV" -o none

log "Waiting for ${URL}/health"
curl --fail --silent --show-error --retry 30 --retry-all-errors --retry-delay 10 "${URL}/health"
echo
log "Live: ${URL}"
echo "Parity check: az containerapp job start -n $($TF output -raw evals_job) -g $RG   (results in the job's logs)"
