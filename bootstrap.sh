#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

CUSTOMER="${CUSTOMER:-}"
PLAN_ARGS=()
APPLY_ARGS=()
MAKE_CUSTOMER_ARG=""

if [ -n "${CUSTOMER}" ]; then
  if [[ ! "${CUSTOMER}" =~ ^[a-z0-9][a-z0-9_-]*$ ]]; then
    echo "Error: invalid CUSTOMER '${CUSTOMER}'. Must match ^[a-z0-9][a-z0-9_-]*$." >&2
    exit 1
  fi
  DEPLOY_DIR="deployments/${CUSTOMER}"
  PLANS_DIR="${DEPLOY_DIR}/.plans"
  MAKE_CUSTOMER_ARG=" CUSTOMER=${CUSTOMER}"
  mkdir -p "${DEPLOY_DIR}"
  PLAN_ARGS+=(-var="license_allocations_path=${DEPLOY_DIR}/config/license_allocations.json")
  if [ -f "${DEPLOY_DIR}/terraform.tfvars.json" ]; then
    PLAN_ARGS+=(-var-file="${DEPLOY_DIR}/terraform.tfvars.json")
  elif [ -f "${DEPLOY_DIR}/terraform.tfvars" ]; then
    PLAN_ARGS+=(-var-file="${DEPLOY_DIR}/terraform.tfvars")
  fi
  if [ ! -f backend.tf ]; then
    PLAN_ARGS+=(-state="${DEPLOY_DIR}/terraform.tfstate")
    APPLY_ARGS+=(-state="${DEPLOY_DIR}/terraform.tfstate")
  fi
else
  DEPLOY_DIR="."
  PLANS_DIR=".plans"
fi

# Prompt or load configuration for bootstrap project
if [ -z "${BOOTSTRAP_PROJECT:-}" ]; then
  read -r -p "Enter GCP Bootstrap Project ID: " BOOTSTRAP_PROJECT
fi

SA_NAME="gemini-provisioner"
SA_EMAIL="${SA_NAME}@${BOOTSTRAP_PROJECT}.iam.gserviceaccount.com"

echo "=== Stage 1: Creating Provisioner Service Account in ${BOOTSTRAP_PROJECT} ==="
if ! gcloud iam service-accounts describe "${SA_EMAIL}" --project "${BOOTSTRAP_PROJECT}" &>/dev/null; then
  gcloud iam service-accounts create "${SA_NAME}" \
    --display-name="Prism — Gemini IaC Provisioner" \
    --project "${BOOTSTRAP_PROJECT}"
  echo "Service account created: ${SA_EMAIL}"
else
  echo "Service account already exists: ${SA_EMAIL}"
fi

echo "=== Stage 2: Granting Service Account Token Creator to Active User ==="
ACTIVE_USER=$(gcloud config get-value account 2>/dev/null || echo "")
if [ -n "${ACTIVE_USER}" ]; then
  echo "Granting roles/iam.serviceAccountTokenCreator on ${SA_EMAIL} to ${ACTIVE_USER}..."
  gcloud iam service-accounts add-iam-policy-binding "${SA_EMAIL}" \
    --member="user:${ACTIVE_USER}" \
    --role="roles/iam.serviceAccountTokenCreator" \
    --project "${BOOTSTRAP_PROJECT}" --quiet
fi

echo ""
echo "=========================================================================="
echo " Stage 1 Foundation: Terraform Init & Apply"
echo "=========================================================================="
echo "Initial foundation provisioning creates projects, APIs, Cloud Identity groups,"
echo "service agent identities, and user stores (with connectors disabled)."
echo "=========================================================================="
echo ""

if [ -f backend.tf ] && [ -n "${CUSTOMER}" ] && [ -f "${DEPLOY_DIR}/backend.hcl" ]; then
  terraform init -backend-config="${DEPLOY_DIR}/backend.hcl"
else
  terraform init
fi
mkdir -m 0700 -p "${PLANS_DIR}" && chmod 0700 "${PLANS_DIR}"
(umask 077 && terraform plan -input=false \
  -var="enable_connectors=false" \
  -var="enable_jira_connector=false" \
  -var="enable_confluence_connector=false" \
  -var="enable_slack_connector=false" \
  -var="enable_people_directory_connector=false" \
  -var="enable_hubspot_connector=false" \
  -var="sa_email=${SA_EMAIL}" \
  -var="billing_project=${BOOTSTRAP_PROJECT}" \
  ${PLAN_ARGS[@]+"${PLAN_ARGS[@]}"} \
  -out="${PLANS_DIR}/foundation.tfplan") && chmod 0600 "${PLANS_DIR}/foundation.tfplan"
python3 "${SCRIPT_DIR}/scripts/plan_guard.py" "${PLANS_DIR}/foundation.tfplan"
terraform apply -input=false ${APPLY_ARGS[@]+"${APPLY_ARGS[@]}"} "${PLANS_DIR}/foundation.tfplan"

echo ""
echo "=========================================================================="
echo " NEXT STEPS: Workspace Admin Domain-Wide Delegation (DWD)"
echo "=========================================================================="
echo "1. Run the following command to retrieve the DWD authorization checklist:"
echo "   make dwd-checklist${MAKE_CUSTOMER_ARG}"
echo "2. Authorize each environment's Discovery Engine service agent in the Admin Console:"
echo "   https://admin.google.com/ac/owl/domainwidedelegation"
echo "3. After authorization, validate prerequisites and enable planned connectors:"
echo "   make enable-connectors${MAKE_CUSTOMER_ARG}"
echo "4. Plan (guarded) and apply Workspace connectors & Gemini Enterprise apps:"
echo "   make plan-connectors${MAKE_CUSTOMER_ARG} && make apply-connectors${MAKE_CUSTOMER_ARG}"
echo "5. Distribute seat licenses to projects (runs dry-run preflight automatically):"
echo "   make licenses${MAKE_CUSTOMER_ARG}"
echo "6. Verify the deployment:"
echo "   make verify${MAKE_CUSTOMER_ARG}"
echo "=========================================================================="
