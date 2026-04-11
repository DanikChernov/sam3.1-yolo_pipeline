variable "project_id" {
  description = "GCP project ID"
  type        = string
}

variable "environment" {
  description = "Environment name (e.g., development, staging, live)"
  type        = string
}

variable "cluster_name" {
  description = "GKE cluster name for node alerts"
  type        = string
}

variable "namespace" {
  description = "Kubernetes namespace where vision-service is deployed"
  type        = string
}

variable "dlq_subscription_id" {
  description = "Pub/Sub DLQ subscription ID (short name, not full path)"
  type        = string
}

variable "slack_channel_display_name" {
  description = "Display name of the Slack notification channel in Cloud Monitoring"
  type        = string
  default     = "VISIONALERT"
}

variable "labels" {
  description = "Labels to apply to alert policies"
  type        = map(string)
  default     = {}
}
