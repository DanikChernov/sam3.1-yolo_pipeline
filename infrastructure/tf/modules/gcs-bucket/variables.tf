variable "project_id" {
  description = "GCP project ID"
  type        = string
}

variable "bucket_name" {
  description = "Name of the GCS bucket"
  type        = string
}

variable "location" {
  description = "GCS bucket location"
  type        = string
  default     = "US"
}

variable "environment" {
  description = "Environment name for labeling"
  type        = string
}

variable "force_destroy" {
  description = "Allow bucket deletion even if not empty"
  type        = bool
  default     = false
}

variable "archive_after_days" {
  description = "Days before transitioning to Archive storage class"
  type        = number
  default     = 90
}

variable "delete_noncurrent_after_days" {
  description = "Days before deleting archived objects"
  type        = number
  default     = 365
}

variable "versions_to_keep" {
  description = "Number of newer versions to keep before deleting old ones"
  type        = number
  default     = 3
}

variable "noncurrent_version_expiration_days" {
  description = "Days before deleting noncurrent versions"
  type        = number
  default     = 180
}

variable "soft_delete_retention_seconds" {
  description = "Soft delete retention period in seconds (default 7 days)"
  type        = number
  default     = 604800
}

variable "writer_service_account_member" {
  description = "Service account member string to grant write access"
  type        = string
}

variable "labels" {
  description = "Additional labels to apply"
  type        = map(string)
  default     = {}
}
