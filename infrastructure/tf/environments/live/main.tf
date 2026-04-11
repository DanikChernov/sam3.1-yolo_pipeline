################################################################################
# Live Environment - Production GKE Cluster
################################################################################

locals {
  project_id   = "hh-product"
  region       = var.region
  environment  = "live"
  cluster_name = "gke-live"

  # Live environment configuration
  # bucket_project_id: The Firebase/product project where the storage bucket lives.
  # For live, this is hh-product itself (Firebase project target: --project hh-product)
  environments = {
    live = {
      namespace_name    = "live"
      bucket_name       = "hh-vision-core-videos-live"
      bucket_project_id = "hh-product"
      secret_name       = "live-samsara-api-key-internal"
      db_secret_name    = "live-db-connection-string-vision-core"
      db_ro_secret_name = "live-db-ro-connection-string-vision-core"
    }
  }

  namespace_name            = "live"
  kubernetes_service_account = "workload-sa"

  bucket_name = "hh-vision-core-videos-live"
  secret_name = "live-samsara-api-key-internal"

  common_labels = {
    project     = "hh-product"
    environment = "live"
    managed_by  = "opentofu"
  }
}

################################################################################
# Enable Required APIs
################################################################################

resource "google_project_service" "required_apis" {
  for_each = toset([
    "artifactregistry.googleapis.com",
    "cloudbuild.googleapis.com",
    "cloudresourcemanager.googleapis.com",
    "compute.googleapis.com",
    "container.googleapis.com",
    "dns.googleapis.com",
    "gkehub.googleapis.com",
    "iam.googleapis.com",
    "logging.googleapis.com",
    "mesh.googleapis.com",
    "monitoring.googleapis.com",
    "pubsub.googleapis.com",
    "run.googleapis.com",
    "secretmanager.googleapis.com",
    "serviceusage.googleapis.com",
    "storage.googleapis.com",
  ])

  project            = local.project_id
  service            = each.value
  disable_on_destroy = false
}

################################################################################
# VPC Network (if not using existing)
################################################################################

resource "google_compute_network" "vpc" {
  count = var.create_vpc ? 1 : 0

  project                 = local.project_id
  name                    = "vpc-${local.environment}"
  auto_create_subnetworks = false
}

resource "google_compute_subnetwork" "subnet" {
  count = var.create_vpc ? 1 : 0

  project       = local.project_id
  name          = "subnet-${local.environment}-${local.region}"
  ip_cidr_range = var.subnet_cidr
  region        = local.region
  network       = google_compute_network.vpc[0].id

  secondary_ip_range {
    range_name    = "pods"
    ip_cidr_range = var.pods_cidr
  }

  secondary_ip_range {
    range_name    = "services"
    ip_cidr_range = var.services_cidr
  }

  private_ip_google_access = true
}

################################################################################
# GKE Cluster
################################################################################

module "gke_cluster" {
  source = "../../modules/gke-cluster"

  project_id       = local.project_id
  cluster_name     = local.cluster_name
  region           = local.region
  environment_type = "live"

  network    = var.create_vpc ? google_compute_network.vpc[0].name : var.existing_vpc_name
  subnetwork = var.create_vpc ? google_compute_subnetwork.subnet[0].name : var.existing_subnet_name

  pods_range_name     = var.create_vpc ? "pods" : ""
  services_range_name = var.create_vpc ? "services" : ""

  master_ipv4_cidr_block     = var.master_cidr
  master_authorized_networks = var.master_authorized_networks

  deletion_protection = var.deletion_protection

  labels = local.common_labels

  depends_on = [google_project_service.required_apis]
}

# Provider for Kubernetes resources
data "google_client_config" "default" {}

provider "kubernetes" {
  host                   = "https://${module.gke_cluster.cluster_endpoint}"
  cluster_ca_certificate = base64decode(module.gke_cluster.cluster_ca_certificate)
  token                  = data.google_client_config.default.access_token
}

# ==============================================================================
# CSI Driver Permissions
# ==============================================================================
resource "kubernetes_cluster_role_binding" "csi_driver_secret_writer" {
  metadata {
    name = "csi-driver-secret-writer"
  }

  role_ref {
    api_group = "rbac.authorization.k8s.io"
    kind      = "ClusterRole"
    name      = "cluster-admin"
  }

  subject {
    kind      = "ServiceAccount"
    name      = "secrets-store-csi-driver-gke"
    namespace = "kube-system"
  }

  depends_on = [module.gke_cluster]
}

################################################################################
# Service Account
################################################################################

module "service_accounts" {
  source   = "../../modules/service-account"
  for_each = local.environments

  project_id                 = local.project_id
  environment                = each.key
  kubernetes_namespace       = each.value.namespace_name
  kubernetes_service_account = local.kubernetes_service_account

  depends_on = [module.gke_cluster]
}

################################################################################
# GCS Bucket
# For live, bucket stays in hh-product (same Firebase project target)
################################################################################

module "gcs_buckets" {
  source   = "../../modules/gcs-bucket"
  for_each = local.environments

  project_id                    = each.value.bucket_project_id
  bucket_name                   = each.value.bucket_name
  location                      = var.bucket_location
  environment                   = each.key
  writer_service_account_member = module.service_accounts[each.key].service_account_member

  archive_after_days                 = 90
  delete_noncurrent_after_days       = 365
  noncurrent_version_expiration_days = 180

  force_destroy = var.allow_bucket_force_destroy

  labels = merge(local.common_labels, {
    environment = each.key
  })

  depends_on = [module.service_accounts]
}

################################################################################
# Secret
################################################################################

module "samsara_secrets" {
  source   = "../../modules/secrets"
  for_each = local.environments

  project_id                      = local.project_id
  secret_id                       = each.value.secret_name
  environment                     = each.key
  accessor_service_account_member = module.service_accounts[each.key].service_account_member

  create_initial_version = true
  initial_secret_value   = "PLACEHOLDER_UPDATE_VIA_CONSOLE_OR_CLI"

  labels = merge(local.common_labels, {
    environment = each.key
  })

  depends_on = [module.service_accounts]
}

################################################################################
# DB Connection String Secret
################################################################################

module "db_secrets" {
  source   = "../../modules/secrets"
  for_each = local.environments

  project_id                      = local.project_id
  secret_id                       = each.value.db_secret_name
  environment                     = each.key
  accessor_service_account_member = module.service_accounts[each.key].service_account_member

  create_initial_version = true
  initial_secret_value   = "postgresql://HOST:5432/DATABASE?user=USER&password=PLACEHOLDER"

  labels = merge(local.common_labels, {
    environment = each.key
    type        = "database"
  })

  depends_on = [module.service_accounts]
}

module "db_ro_secrets" {
  source   = "../../modules/secrets"
  for_each = local.environments

  project_id                      = local.project_id
  secret_id                       = each.value.db_ro_secret_name
  environment                     = each.key
  accessor_service_account_member = module.service_accounts[each.key].service_account_member

  create_initial_version = true
  initial_secret_value   = "postgresql://HOST:5432/DATABASE?user=USER&password=PLACEHOLDER"

  labels = merge(local.common_labels, {
    environment = each.key
    type        = "database"
  })

  depends_on = [module.service_accounts]
}
