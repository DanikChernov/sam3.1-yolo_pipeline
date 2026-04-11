################################################################################
# GCS Bucket with Lifecycle Policy
################################################################################

resource "google_storage_bucket" "bucket" {
  project  = var.project_id
  name     = var.bucket_name
  location = var.location

  # Prevent accidental deletion
  force_destroy = var.force_destroy

  # Uniform bucket-level access (recommended)
  uniform_bucket_level_access = true

  # Versioning
  versioning {
    enabled = true
  }

  # Lifecycle rules for archival policy
  lifecycle_rule {
    condition {
      age = var.archive_after_days # Default 90 days
    }
    action {
      type          = "SetStorageClass"
      storage_class = "ARCHIVE"
    }
  }

  # Optional: Delete old versions after extended period
  lifecycle_rule {
    condition {
      age                   = var.delete_noncurrent_after_days # Default 365 days
      with_state            = "ARCHIVED"
      num_newer_versions    = var.versions_to_keep
    }
    action {
      type = "Delete"
    }
  }

  # Delete noncurrent versions after specified days
  lifecycle_rule {
    condition {
      days_since_noncurrent_time = var.noncurrent_version_expiration_days
      with_state                 = "ANY"
    }
    action {
      type = "Delete"
    }
  }

  # Soft delete policy (recovery window)
  soft_delete_policy {
    retention_duration_seconds = var.soft_delete_retention_seconds
  }

  # Labels
  labels = merge(
    var.labels,
    {
      managed_by  = "opentofu"
      environment = var.environment
    }
  )

  # Public access prevention
  public_access_prevention = "enforced"
}

################################################################################
# IAM Binding - Service Account Write Access
################################################################################

resource "google_storage_bucket_iam_member" "sa_object_admin" {
  bucket = google_storage_bucket.bucket.name
  role   = "roles/storage.objectUser"
  member = var.writer_service_account_member
}

# Also grant legacy bucket writer for some operations
resource "google_storage_bucket_iam_member" "sa_legacy_writer" {
  bucket = google_storage_bucket.bucket.name
  role   = "roles/storage.legacyBucketWriter"
  member = var.writer_service_account_member
}
