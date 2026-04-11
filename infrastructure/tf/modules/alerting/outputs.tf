output "dlq_alert_policy_id" {
  description = "Alert policy ID for DLQ messages"
  value       = google_monitoring_alert_policy.pubsub_dlq_messages.name
}

output "cpu_alert_policy_id" {
  description = "Alert policy ID for GKE node CPU"
  value       = google_monitoring_alert_policy.gke_node_cpu_high.name
}

output "memory_alert_policy_id" {
  description = "Alert policy ID for GKE node memory"
  value       = google_monitoring_alert_policy.gke_node_memory_high.name
}

output "cronjob_alert_policy_id" {
  description = "Alert policy ID for CronJob failures (log-based)"
  value       = google_monitoring_alert_policy.cronjob_failure_logs.name
}

output "notification_channel_name" {
  description = "Notification channel used for alerts"
  value       = data.google_monitoring_notification_channel.slack.name
}
