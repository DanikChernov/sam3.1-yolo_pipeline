variable "project_id" {
  description = "GCP project ID"
  type        = string
}

variable "secret_id" {
  description = "Secret ID (name)"
  type        = string
}

variable "environment" {
  description = "Environment name for labeling"
  type        = string
}

variable "accessor_service_account_member" {
  description = "Service account member string to grant accessor permission"
  type        = string
}

variable "labels" {
  description = "Additional labels to apply"
  type        = map(string)
  default     = {}
}

variable "create_initial_version" {
  description = "Create an initial placeholder version"
  type        = bool
  default     = true
}

variable "initial_secret_value" {
  description = "Initial secret value (placeholder)"
  type        = string
  default     = "PLACEHOLDER_VALUE_UPDATE_ME"
  sensitive   = true
}
