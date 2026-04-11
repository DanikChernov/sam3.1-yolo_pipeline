variable "project_id" {
  description = "GCP project ID"
  type        = string
}

variable "project_number" {
  description = "GCP project number (for service account references)"
  type        = string
}

variable "location" {
  description = "Artifact Registry location"
  type        = string
  default     = "us-central1"
}

variable "repository_id" {
  description = "Repository ID"
  type        = string
}

variable "description" {
  description = "Repository description"
  type        = string
  default     = "Docker container images"
}

variable "keep_count" {
  description = "Number of recent versions to keep"
  type        = number
  default     = 10
}

variable "untagged_retention_days" {
  description = "Days to retain untagged images"
  type        = number
  default     = 7
}

variable "labels" {
  description = "Resource labels"
  type        = map(string)
  default     = {}
}
