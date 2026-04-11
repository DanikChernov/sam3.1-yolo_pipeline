output "cluster_name" {
  description = "GKE cluster name"
  value       = module.gke_cluster.cluster_name
}

output "cluster_endpoint" {
  description = "GKE cluster endpoint"
  value       = module.gke_cluster.cluster_endpoint
  sensitive   = true
}

output "cluster_ca_certificate" {
  description = "GKE cluster CA certificate"
  value       = module.gke_cluster.cluster_ca_certificate
  sensitive   = true
}

output "workload_identity_pool" {
  description = "Workload Identity pool for the cluster"
  value       = module.gke_cluster.workload_identity_pool
}

output "environments" {
  description = "Environment configuration for Helm deployments"
  value = {
    for env, config in local.environments : env => {
      namespace       = config.namespace_name
      gcp_sa_email    = module.service_accounts[env].service_account_email
      bucket          = module.gcs_buckets[env].bucket_name
      bucket_project  = config.bucket_project_id
      secret          = module.samsara_secrets[env].secret_name
      k8s_sa_annotation = "iam.gke.io/gcp-service-account=${module.service_accounts[env].service_account_email}"
    }
  }
}

output "service_account_emails" {
  description = "Service account emails by environment"
  value = {
    for env, _ in local.environments : env => module.service_accounts[env].service_account_email
  }
}

output "bucket_names" {
  description = "GCS bucket names by environment"
  value = {
    for env, _ in local.environments : env => module.gcs_buckets[env].bucket_name
  }
}

output "secret_names" {
  description = "Secret names by environment"
  value = {
    for env, _ in local.environments : env => module.samsara_secrets[env].secret_name
  }
}
