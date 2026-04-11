output "service_account_id" {
  description = "Service account ID"
  value       = google_service_account.environment_sa.id
}

output "service_account_email" {
  description = "Service account email"
  value       = google_service_account.environment_sa.email
}

output "service_account_name" {
  description = "Service account fully qualified name"
  value       = google_service_account.environment_sa.name
}

output "service_account_member" {
  description = "Service account member string for IAM bindings"
  value       = "serviceAccount:${google_service_account.environment_sa.email}"
}
