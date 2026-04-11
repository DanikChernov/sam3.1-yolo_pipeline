#!/bin/bash
# setup-triggers.sh - Create Cloud Build triggers for CI/CD
#
# Git Flow:
#   development branch       → deploy to development
#   release_candidate branch → deploy to release-candidate
#   staging branch           → deploy to staging
#   live branch              → deploy to live, then auto-merge to preview
#   preview branch           → deploy to preview
#
# OpenTofu is triggered manually via Cloud Console or gcloud
#
# Run once after connecting your repository to Cloud Build

set -euo pipefail

PROJECT_ID="${1:-hh-product}"

# Repository: git@github.com:haulerhero/vision-core.git
REPO_OWNER="haulerhero"
REPO_NAME="vision-core"

echo "=== Setting up Cloud Build Triggers ==="
echo "Project: ${PROJECT_ID}"
echo "Repository: ${REPO_OWNER}/${REPO_NAME}"
echo ""

# Helm deploy to development
echo "Creating trigger: ${REPO_NAME}-helm-deploy-development..."
gcloud builds triggers create github \
    --project="${PROJECT_ID}" \
    --name="${REPO_NAME}-helm-deploy-development" \
    --description="Deploy to development namespace" \
    --repo-name="${REPO_NAME}" \
    --repo-owner="${REPO_OWNER}" \
    --branch-pattern="^development$" \
    --build-config="infrastructure/cloudbuild/helm-deploy.yaml" \
    --substitutions="_ENVIRONMENT=development,_CLUSTER=gke-non-live,_REGION=us-central1,_VALUES_FILE=values-development.yaml"

# Helm deploy to release-candidate
echo "Creating trigger: ${REPO_NAME}-helm-deploy-release-candidate..."
gcloud builds triggers create github \
    --project="${PROJECT_ID}" \
    --name="${REPO_NAME}-helm-deploy-release-candidate" \
    --description="Deploy to release-candidate namespace" \
    --repo-name="${REPO_NAME}" \
    --repo-owner="${REPO_OWNER}" \
    --branch-pattern="^release_candidate$" \
    --build-config="infrastructure/cloudbuild/helm-deploy.yaml" \
    --substitutions="_ENVIRONMENT=release-candidate,_CLUSTER=gke-non-live,_REGION=us-central1,_VALUES_FILE=values-release-candidate.yaml"

# Helm deploy to staging
echo "Creating trigger: ${REPO_NAME}-helm-deploy-staging..."
gcloud builds triggers create github \
    --project="${PROJECT_ID}" \
    --name="${REPO_NAME}-helm-deploy-staging" \
    --description="Deploy to staging namespace" \
    --repo-name="${REPO_NAME}" \
    --repo-owner="${REPO_OWNER}" \
    --branch-pattern="^staging$" \
    --build-config="infrastructure/cloudbuild/helm-deploy.yaml" \
    --substitutions="_ENVIRONMENT=staging,_CLUSTER=gke-non-live,_REGION=us-central1,_VALUES_FILE=values-staging.yaml"

# Helm deploy to live (with auto-merge to preview)
echo "Creating trigger: ${REPO_NAME}-helm-deploy-live..."
gcloud builds triggers create github \
    --project="${PROJECT_ID}" \
    --name="${REPO_NAME}-helm-deploy-live" \
    --description="Deploy to live namespace, then merge to preview" \
    --repo-name="${REPO_NAME}" \
    --repo-owner="${REPO_OWNER}" \
    --branch-pattern="^live$" \
    --build-config="infrastructure/cloudbuild/helm-deploy-live.yaml" \
    --substitutions="_REGION=us-central1"

# Helm deploy to preview
echo "Creating trigger: ${REPO_NAME}-helm-deploy-preview..."
gcloud builds triggers create github \
    --project="${PROJECT_ID}" \
    --name="${REPO_NAME}-helm-deploy-preview" \
    --description="Deploy to preview namespace" \
    --repo-name="${REPO_NAME}" \
    --repo-owner="${REPO_OWNER}" \
    --branch-pattern="^preview$" \
    --build-config="infrastructure/cloudbuild/helm-deploy.yaml" \
    --substitutions="_ENVIRONMENT=preview,_CLUSTER=gke-non-live,_REGION=us-central1,_VALUES_FILE=values-preview.yaml"

# Manual OpenTofu triggers (no automatic branch trigger)
echo ""
echo "Creating manual trigger: ${REPO_NAME}-tf-plan..."
gcloud builds triggers create manual \
    --project="${PROJECT_ID}" \
    --name="${REPO_NAME}-tf-plan" \
    --description="[MANUAL] Run OpenTofu plan" \
    --repo="https://github.com/${REPO_OWNER}/${REPO_NAME}" \
    --repo-type="GITHUB" \
    --branch="main" \
    --build-config="infrastructure/cloudbuild/tf-plan.yaml"

echo "Creating manual trigger: ${REPO_NAME}-tf-apply..."
gcloud builds triggers create manual \
    --project="${PROJECT_ID}" \
    --name="${REPO_NAME}-tf-apply" \
    --description="[MANUAL] Run OpenTofu apply" \
    --repo="https://github.com/${REPO_OWNER}/${REPO_NAME}" \
    --repo-type="GITHUB" \
    --branch="main" \
    --build-config="infrastructure/cloudbuild/tf-apply.yaml"

echo ""
echo "=== Triggers Created ==="
echo ""
echo "Automatic Helm Deploys (branch push):"
echo "  development branch       → development namespace (gke-non-live)"
echo "  release_candidate branch → release-candidate namespace (gke-non-live)"
echo "  staging branch           → staging namespace (gke-non-live)"
echo "  live branch              → live namespace (gke-live) → auto-merge to preview"
echo "  preview branch           → preview namespace (gke-non-live)"
echo ""
echo "Manual OpenTofu (run via Console or gcloud):"
echo "  ${REPO_NAME}-tf-plan  → tofu plan for both environments"
echo "  ${REPO_NAME}-tf-apply → tofu apply for both environments"
echo ""
echo "To run manual triggers:"
echo "  gcloud builds triggers run ${REPO_NAME}-tf-plan --project=${PROJECT_ID} --branch=main"
echo "  gcloud builds triggers run ${REPO_NAME}-tf-apply --project=${PROJECT_ID} --branch=main"
echo ""
gcloud builds triggers list --project="${PROJECT_ID}" --format="table(name,description)"
