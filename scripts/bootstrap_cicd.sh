#!/usr/bin/env bash
# Idempotent: stand up the keyless GitHub -> GCP CI/CD spine (PRD §9, §10).
# No service-account keys are ever created. GitHub Actions authenticates via
# Workload Identity Federation (OIDC), restricted to this one repo.
#
#   * Artifact Registry (Docker) repo for built images
#   * deploy SA `aegis-deployer` with least-privilege deploy roles
#   * Workload Identity Pool + OIDC provider bound to github.com/Vinylfigure/Aegis
#
# Usage: bash scripts/bootstrap_cicd.sh
set -euo pipefail

PROJECT="${AEGIS_PROJECT:-aegis-8472}"
PROJECT_NUMBER="$(gcloud projects describe "$PROJECT" --format='value(projectNumber)')"
REGION="${AEGIS_REGION:-europe-west1}"
REPO="${GITHUB_REPO:-Vinylfigure/Aegis}"
AR_REPO="${AEGIS_AR_REPO:-aegis}"
POOL="github-pool"
PROVIDER="github-provider"
DEPLOYER="aegis-deployer"
DEPLOYER_EMAIL="${DEPLOYER}@${PROJECT}.iam.gserviceaccount.com"

echo "[1/5] Enabling CI/CD APIs (idempotent)..."
gcloud services enable \
  artifactregistry.googleapis.com \
  iamcredentials.googleapis.com \
  sts.googleapis.com \
  run.googleapis.com \
  --project "$PROJECT"

echo "[2/5] Artifact Registry Docker repo..."
gcloud artifacts repositories describe "$AR_REPO" --location "$REGION" --project "$PROJECT" >/dev/null 2>&1 || \
  gcloud artifacts repositories create "$AR_REPO" \
    --repository-format=docker --location "$REGION" --project "$PROJECT" \
    --description="Aegis container images"

echo "[3/5] Deploy service account (no key — used only via WIF impersonation)..."
gcloud iam service-accounts describe "$DEPLOYER_EMAIL" --project "$PROJECT" >/dev/null 2>&1 || \
  gcloud iam service-accounts create "$DEPLOYER" --project "$PROJECT" \
    --display-name "Aegis CI/CD deployer (keyless, WIF only)"
for ROLE in roles/run.admin roles/artifactregistry.writer roles/iam.serviceAccountUser; do
  gcloud projects add-iam-policy-binding "$PROJECT" \
    --member "serviceAccount:${DEPLOYER_EMAIL}" --role "$ROLE" --condition=None >/dev/null
done

echo "[4/5] Workload Identity Pool + OIDC provider (restricted to ${REPO})..."
gcloud iam workload-identity-pools describe "$POOL" --location=global --project "$PROJECT" >/dev/null 2>&1 || \
  gcloud iam workload-identity-pools create "$POOL" --location=global --project "$PROJECT" \
    --display-name="GitHub Actions pool"
gcloud iam workload-identity-pools providers describe "$PROVIDER" \
    --location=global --workload-identity-pool="$POOL" --project "$PROJECT" >/dev/null 2>&1 || \
  gcloud iam workload-identity-pools providers create-oidc "$PROVIDER" \
    --location=global --workload-identity-pool="$POOL" --project "$PROJECT" \
    --display-name="GitHub OIDC" \
    --issuer-uri="https://token.actions.githubusercontent.com" \
    --attribute-mapping="google.subject=assertion.sub,attribute.repository=assertion.repository,attribute.repository_owner=assertion.repository_owner" \
    --attribute-condition="assertion.repository=='${REPO}'"

echo "[5/5] Bind the repo's OIDC principalSet to the deploy SA (workloadIdentityUser)..."
MEMBER="principalSet://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${POOL}/attribute.repository/${REPO}"
gcloud iam service-accounts add-iam-policy-binding "$DEPLOYER_EMAIL" \
  --project "$PROJECT" --role roles/iam.workloadIdentityUser --member "$MEMBER" >/dev/null

cat <<EOF

== CI/CD spine ready. Use these (NON-SECRET) values in the GitHub workflow ==
  WORKLOAD_IDENTITY_PROVIDER:
    projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${POOL}/providers/${PROVIDER}
  DEPLOY_SERVICE_ACCOUNT:
    ${DEPLOYER_EMAIL}
  IMAGE_REPO:
    ${REGION}-docker.pkg.dev/${PROJECT}/${AR_REPO}
EOF
