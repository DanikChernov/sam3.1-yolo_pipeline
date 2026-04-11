#!/bin/bash
# deploy.sh - Deploy vision-service via Helm
# Usage: ./deploy.sh <environment> [image_tag]

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CHART_DIR="${SCRIPT_DIR}/../k8s/charts/vision-service"

ENVIRONMENT="${1:-}"
IMAGE_TAG="${2:-}"

if [[ -z "${ENVIRONMENT}" ]]; then
    echo "Usage: $0 <environment> [image_tag]"
    echo ""
    echo "Environments: development, release-candidate, staging, preview, live"
    echo ""
    echo "Examples:"
    echo "  $0 development"
    echo "  $0 staging v1.2.3"
    echo "  $0 live v1.2.3"
    exit 1
fi

# Map environment to values file and namespace
case "${ENVIRONMENT}" in
    development|dev)
        VALUES_FILE="values-development.yaml"
        NAMESPACE="development"
        CLUSTER="gke-non-live"
        ;;
    release-candidate|release_candidate|rc)
        VALUES_FILE="values-release-candidate.yaml"
        NAMESPACE="release-candidate"
        CLUSTER="gke-non-live"
        ;;
    staging|stage)
        VALUES_FILE="values-staging.yaml"
        NAMESPACE="staging"
        CLUSTER="gke-non-live"
        ;;
    preview)
        VALUES_FILE="values-preview.yaml"
        NAMESPACE="preview"
        CLUSTER="gke-non-live"
        ;;
    live|prod|production)
        VALUES_FILE="values-live.yaml"
        NAMESPACE="live"
        CLUSTER="gke-live"
        ;;
    *)
        echo "Error: Unknown environment '${ENVIRONMENT}'"
        exit 1
        ;;
esac

echo "=== Deploying Vision Service ==="
echo "Environment: ${ENVIRONMENT}"
echo "Namespace:   ${NAMESPACE}"
echo "Cluster:     ${CLUSTER}"
echo "Values:      ${VALUES_FILE}"
[[ -n "${IMAGE_TAG}" ]] && echo "Image Tag:   ${IMAGE_TAG}"
echo ""

# Verify values file exists
if [[ ! -f "${CHART_DIR}/${VALUES_FILE}" ]]; then
    echo "Error: Values file not found: ${CHART_DIR}/${VALUES_FILE}"
    exit 1
fi

# Build helm command
HELM_CMD=(
    helm upgrade --install vision-service "${CHART_DIR}"
    --namespace "${NAMESPACE}"
    --values "${CHART_DIR}/values.yaml"
    --values "${CHART_DIR}/${VALUES_FILE}"
    --wait
    --timeout 5m
)

# Add image tag if specified
if [[ -n "${IMAGE_TAG}" ]]; then
    HELM_CMD+=(--set "image.tag=${IMAGE_TAG}")
fi

# Dry run first
echo "Running dry-run..."
"${HELM_CMD[@]}" --dry-run

echo ""
read -p "Proceed with deployment? [y/N] " -n 1 -r
echo ""

if [[ $REPLY =~ ^[Yy]$ ]]; then
    echo "Deploying..."
    "${HELM_CMD[@]}"
    echo ""
    echo "=== Deployment Complete ==="
    kubectl rollout status deployment/vision-service -n "${NAMESPACE}"
else
    echo "Deployment cancelled."
    exit 0
fi
