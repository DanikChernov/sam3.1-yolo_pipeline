################################################################################
# GCP Service Account for Environment
################################################################################

resource "google_service_account" "environment_sa" {
  project      = var.project_id
  account_id   = "sa-${replace(var.environment, "_", "-")}"
  display_name = "Service Account for ${var.environment} environment"
  description  = "Managed by OpenTofu - Service account for ${var.environment} workloads"
}

################################################################################
# IAM Bindings - Secret Manager
################################################################################

# Read access to secrets (secretAccessor)
resource "google_project_iam_member" "secret_accessor" {
  project = var.project_id
  role    = "roles/secretmanager.secretAccessor"
  member  = "serviceAccount:${google_service_account.environment_sa.email}"

  condition {
    title       = "${replace(var.environment, "_", "-")}-secrets-only"
    description = "Access only to ${var.environment} environment secrets"
    expression  = "resource.name.startsWith(\"projects/${var.project_id}/secrets/${var.environment}-\")"
  }
}

# Create secret versions (for secrets the SA owns)
resource "google_project_iam_member" "secret_version_adder" {
  project = var.project_id
  role    = "roles/secretmanager.secretVersionAdder"
  member  = "serviceAccount:${google_service_account.environment_sa.email}"

  condition {
    title       = "${replace(var.environment, "_", "-")}-secrets-only"
    description = "Create versions only for ${var.environment} environment secrets"
    expression  = "resource.name.startsWith(\"projects/${var.project_id}/secrets/${var.environment}-\")"
  }
}

# View secrets metadata (to list/view secrets the SA created)
resource "google_project_iam_member" "secret_viewer" {
  project = var.project_id
  role    = "roles/secretmanager.viewer"
  member  = "serviceAccount:${google_service_account.environment_sa.email}"

  condition {
    title       = "${replace(var.environment, "_", "-")}-secrets-only"
    description = "View only ${var.environment} environment secrets"
    expression  = "resource.name.startsWith(\"projects/${var.project_id}/secrets/${var.environment}-\")"
  }
}

################################################################################
# IAM Bindings - Pub/Sub
################################################################################

resource "google_project_iam_member" "pubsub_subscriber" {
  project = var.project_id
  role    = "roles/pubsub.subscriber"
  member  = "serviceAccount:${google_service_account.environment_sa.email}"
}

################################################################################
# Workload Identity Binding
################################################################################

# Allow the Kubernetes service account to impersonate this GCP service account
# Note: The K8s namespace and service account are created by Helm, but we can
# pre-create the IAM binding using the expected names
resource "google_service_account_iam_member" "workload_identity_binding" {
  service_account_id = google_service_account.environment_sa.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "serviceAccount:${var.project_id}.svc.id.goog[${var.kubernetes_namespace}/${var.kubernetes_service_account}]"
}
