#!/usr/bin/env bash
# Phase 8: remove every billable Azure resource before the startup credit ends (Mar 11, 2027).
set -euo pipefail
cd "$(dirname "$0")/.."
TFVARS="${TFVARS:-prod.tfvars}"
read -r -p "Destroy ALL Hyper-Diligence Azure resources? Type 'destroy': " answer
[ "$answer" = "destroy" ] || { echo "aborted"; exit 1; }
terraform -chdir=infra destroy -input=false -auto-approve -var-file="${TFVARS}"
# Key Vault is purged on destroy (provider feature flag); list anything still soft-deleted.
az keyvault list-deleted --query "[?contains(name, 'kv-hyperdilige')].name" -o tsv
az group list --query "[?starts_with(name, 'rg-hyperdiligence')].name" -o tsv
echo "Done. Confirm \$0 forecast in Cost Management."
