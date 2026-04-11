variable "project_id" {
  description = "GCP project ID"
  type        = string
}

variable "environment" {
  description = "Environment name (e.g., development, staging, live)"
  type        = string
}

variable "kubernetes_namespace" {
  description = "Kubernetes namespace where the service will run"
  type        = string
}

variable "kubernetes_service_account" {
  description = "Kubernetes service account name to bind"
  type        = string
  default     = "default"
}
