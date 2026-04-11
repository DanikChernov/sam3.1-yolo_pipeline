# Vision Core Infrastructure

Infrastructure as Code for the Vision Core platform on GCP project `hh-product`.

## Architecture

```
┌─────────────────────────────────────────────────────────────────────┐
│                      GCP Project: hh-product                        │
├─────────────────────────────────────────────────────────────────────┤
│                                                                     │
│   GKE Cluster: gke-live          GKE Cluster: gke-non-live          │
│   └── ns: live                   ├── ns: development                │
│                                  ├── ns: release-candidate          │
│                                  ├── ns: staging                    │
│                                  └── ns: preview                    │
│                                                                     │
│   Managed by:                                                       │
│   • OpenTofu: GKE clusters, IAM, GCS buckets, Secret Manager        │
│   • Helm: Namespaces, Deployments, Services, ConfigMaps, HPAs       │
│                                                                     │
│   State: gs://hh-product-tf-state/{live,non-live}/                  │
│                                                                     │
└─────────────────────────────────────────────────────────────────────┘
```

## Directory Structure

```
infrastructure/
├── tf/                         # OpenTofu - GCP infrastructure only
│   ├── modules/
│   │   ├── gke-cluster/        # GKE Autopilot + Enterprise
│   │   ├── service-account/    # GCP SA + IAM + Workload Identity
│   │   ├── gcs-bucket/         # Storage buckets
│   │   └── secrets/            # Secret Manager
│   └── environments/
│       ├── live/               # Production cluster
│       └── non-live/           # Dev/RC/Staging/Preview
│
├── k8s/charts/
│   └── vision-service/         # Helm chart for deployments
│       ├── templates/
│       │   ├── namespace.yaml
│       │   ├── serviceaccount.yaml
│       │   ├── configmap.yaml
│       │   ├── deployment.yaml
│       │   ├── service.yaml
│       │   └── hpa.yaml
│       └── values-{env}.yaml   # Per-environment values
│
├── cloudbuild/                 # CI/CD configurations
│   ├── tf-plan.yaml            # PR → tofu plan
│   ├── tf-apply.yaml           # main merge → tofu apply
│   ├── helm-deploy.yaml        # Branch → Helm deploy
│   └── helm-deploy-live.yaml   # Live deploy + auto-merge preview
│
└── scripts/
    ├── bootstrap.sh            # Enable GCP APIs
    ├── deploy.sh               # Manual Helm deploy
    └── setup-triggers.sh       # Create Cloud Build triggers
```

## Git Flow & CI/CD

```
Feature Development:
  feature/* ──┬──► development ──► release_candidate ──► main (source of truth)
              │         │                  │
              │         ▼                  ▼
              │    development ns    release-candidate ns
              │    (gke-non-live)    (gke-non-live)
              │
Release Process:
  main ──► staging ──► live ──► preview (auto-merge)
              │          │          │
              ▼          ▼          ▼
          staging ns   live ns   preview ns
        (gke-non-live) (gke-live) (gke-non-live)
```

| Branch | Trigger | Action |
|--------|---------|--------|
| `development` | Push | Deploy to development namespace |
| `release_candidate` | Push | Deploy to release-candidate namespace |
| `staging` | Push | Deploy to staging namespace |
| `live` | Push | Deploy to live → auto-merge to preview |
| `preview` | Push | Deploy to preview namespace |

**Manual Triggers (OpenTofu):**

| Trigger | Command |
|---------|---------|
| `tf-plan` | `gcloud builds triggers run tf-plan --project=hh-product --branch=main` |
| `tf-apply` | `gcloud builds triggers run tf-apply --project=hh-product --branch=main` |

## Quick Start

### 1. Bootstrap GCP APIs

```bash
./scripts/bootstrap.sh hh-product
```

### 2. Deploy Infrastructure (OpenTofu)

```bash
cd tf/environments/non-live
tofu init && tofu plan && tofu apply

cd ../live
tofu init && tofu plan && tofu apply
```

### 3. Setup Cloud Build Triggers

```bash
./scripts/setup-triggers.sh hh-product vision-core haulerhero
```

### 4. Manual Helm Deploy (local development)

```bash
# Connect to cluster
gcloud container clusters get-credentials gke-non-live --region us-central1

# Deploy to development
./scripts/deploy.sh development
```

## Workload Identity

Each environment has a GCP service account with IAM bindings. Helm creates the K8s
service account with the Workload Identity annotation:

```yaml
# Helm creates this automatically
apiVersion: v1
kind: ServiceAccount
metadata:
  name: workload-sa
  annotations:
    iam.gke.io/gcp-service-account: sa-{environment}@hh-product.iam.gserviceaccount.com
```

The GCP-side IAM binding is managed by OpenTofu:

```hcl
# OpenTofu creates this
resource "google_service_account_iam_member" "workload_identity_binding" {
  member = "serviceAccount:hh-product.svc.id.goog[{namespace}/workload-sa]"
  role   = "roles/iam.workloadIdentityUser"
}
```
