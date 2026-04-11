output "secret_id" {
  description = "Secret ID"
  value       = google_secret_manager_secret.secret.secret_id
}

output "secret_name" {
  description = "Secret resource name"
  value       = google_secret_manager_secret.secret.name
}

output "secret_version" {
  description = "Initial secret version name"
  value       = var.create_initial_version ? google_secret_manager_secret_version.initial[0].name : null
}
