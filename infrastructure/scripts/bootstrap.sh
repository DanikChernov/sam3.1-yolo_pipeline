#!/bin/bash
# bootstrap.sh - Enable required GCP APIs
# Run this once before initializing OpenTofu

set -euo pipefail

PROJECT_ID="${1:-hh-product}"
STATE_BUCKET="hh-product-tf-state"

echo "=== Vision Core Infrastructure Bootstrap ==="
echo "Project: ${PROJECT_ID}"
echo "State Bucket: ${STATE_BUCKET}"
echo ""

# Check if gcloud is configured
if ! gcloud config get-value project &>/dev/null; then
    echo "Error: gcloud is not configured"
    echo "Run: gcloud auth login && gcloud config set project ${PROJECT_ID}"
    exit 1
fi

# Set the project
echo "Setting project to ${PROJECT_ID}..."
gcloud config set project "${PROJECT_ID}"

# Enable required APIs
echo ""
echo "Enabling required APIs..."
APIS=(
    "artifactregistry.googleapis.com"
    "cloudbuild.googleapis.com"
    "cloudresourcemanager.googleapis.com"
    "compute.googleapis.com"
    "container.googleapis.com"
    "dns.googleapis.com"
    "gkehub.googleapis.com"
    "iam.googleapis.com"
    "logging.googleapis.com"
    "mesh.googleapis.com"
    "monitoring.googleapis.com"
    "pubsub.googleapis.com"
    "run.googleapis.com"
    "secretmanager.googleapis.com"
    "serviceusage.googleapis.com"
    "storage.googleapis.com"
)

for api in "${APIS[@]}"; do
    echo "  Enabling ${api}..."
    gcloud services enable "${api}" --quiet
done

# Verify state bucket exists
echo ""
echo "Verifying state bucket..."
if gsutil ls -b "gs://${STATE_BUCKET}" &>/dev/null; then
    echo "  ✓ Bucket ${STATE_BUCKET} exists"
else
    echo "  ✗ Error: Bucket ${STATE_BUCKET} not found"
    exit 1
fi

echo ""
echo "=== Bootstrap Complete ==="
echo ""
echo "Next steps:"
echo "  cd tf/environments/non-live && tofu init && tofu plan"
echo "  cd tf/environments/live && tofu init && tofu plan"
