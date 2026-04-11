# OpenTofu Infrastructure

Manages GKE clusters, IAM, storage, and secrets for Vision Core.

## State Backend

State is stored in `gs://hh-product-tf-state/`:
- `live/` - Production infrastructure
- `non-live/` - Non-production infrastructure

## Modules

| Module          | Description                                      |
|-----------------|--------------------------------------------------|
| gke-cluster     | GKE Autopilot with Service Mesh, Knative         |
| environment     | K8s namespace + Workload Identity setup          |
| service-account | GCP SA with IAM bindings                         |
| gcs-bucket      | Storage bucket with lifecycle policies           |
| secrets         | Secret Manager secrets + IAM                     |

## Usage

```bash
# Initialize
cd environments/non-live
tofu init

# Plan
tofu plan -out=tfplan

# Apply
tofu apply tfplan

# Destroy (careful!)
tofu destroy
```

## Adding a New Environment

1. Add entry to `local.environments` in `environments/non-live/main.tf`
2. Run `tofu plan` to see new resources
3. Apply changes

## Inputs

See `variables.tf` in each environment directory for configurable options.
