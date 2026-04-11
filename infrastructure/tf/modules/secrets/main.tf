################################################################################
# Secret Manager Secrets
################################################################################

resource "google_secret_manager_secret" "secret" {
  project   = var.project_id
  secret_id = var.secret_id

  replication {
    auto {}
  }

  labels = merge(
    var.labels,
    {
      managed_by  = "opentofu"
      environment = var.environment
    }
  )
}

################################################################################
# Secret IAM - Accessor Permission for Service Account
################################################################################

resource "google_secret_manager_secret_iam_member" "accessor" {
  project   = var.project_id
  secret_id = google_secret_manager_secret.secret.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = var.accessor_service_account_member
}

# Also grant version manager so SA can add versions to this specific secret
resource "google_secret_manager_secret_iam_member" "version_manager" {
  project   = var.project_id
  secret_id = google_secret_manager_secret.secret.secret_id
  role      = "roles/secretmanager.secretVersionAdder"
  member    = var.accessor_service_account_member
}

################################################################################
# Initial Secret Version (Optional - for placeholder)
################################################################################

resource "google_secret_manager_secret_version" "initial" {
  count = var.create_initial_version ? 1 : 0

  secret      = google_secret_manager_secret.secret.id
  secret_data = var.initial_secret_value

  lifecycle {
    ignore_changes = [
      # Ignore changes to secret data after initial creation
      # This allows manual updates without drift
      secret_data,
    ]
  }
}
