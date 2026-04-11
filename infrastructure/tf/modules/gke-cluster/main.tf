################################################################################
# GKE Standard Cluster with GPU Node Pools
################################################################################

resource "google_container_cluster" "cluster" {
  provider = google-beta

  name     = var.cluster_name
  location = var.region
  project  = var.project_id

  # We manage node pools separately - this creates a minimal default that gets removed
  initial_node_count       = 1
  remove_default_node_pool = true

  # GKE Enterprise (Anthos) tier for advanced features
  fleet {
    project = var.project_id
  }

  # Network configuration
  network    = var.network
  subnetwork = var.subnetwork

  # Private cluster configuration
  private_cluster_config {
    enable_private_nodes    = var.enable_private_nodes
    enable_private_endpoint = var.enable_private_endpoint
    master_ipv4_cidr_block  = var.master_ipv4_cidr_block
  }

  # IP allocation for pods and services
  ip_allocation_policy {
    cluster_secondary_range_name  = var.pods_range_name != "" ? var.pods_range_name : null
    services_secondary_range_name = var.services_range_name != "" ? var.services_range_name : null
  }

  # Master authorized networks
  dynamic "master_authorized_networks_config" {
    for_each = length(var.master_authorized_networks) > 0 ? [1] : []
    content {
      dynamic "cidr_blocks" {
        for_each = var.master_authorized_networks
        content {
          cidr_block   = cidr_blocks.value.cidr_block
          display_name = cidr_blocks.value.display_name
        }
      }
    }
  }

  # Workload Identity for secure GCP service access
  workload_identity_config {
    workload_pool = "${var.project_id}.svc.id.goog"
  }

  # Enable required addons
  addons_config {
    # Horizontal Pod Autoscaling
    horizontal_pod_autoscaling {
      disabled = false
    }

    # HTTP Load Balancing
    http_load_balancing {
      disabled = false
    }

    # GKE Backup for disaster recovery
    gke_backup_agent_config {
      enabled = var.enable_backup
    }

    # GCS Fuse CSI driver for mounting buckets
    gcs_fuse_csi_driver_config {
      enabled = true
    }
  }

  # Secret Manager integration for CSI driver
  secret_manager_config {
    enabled = true
  }

  # Binary Authorization (optional, for production)
  dynamic "binary_authorization" {
    for_each = var.enable_binary_authorization ? [1] : []
    content {
      evaluation_mode = "PROJECT_SINGLETON_POLICY_ENFORCE"
    }
  }

  # Security posture configuration
  security_posture_config {
    mode               = "BASIC"
    vulnerability_mode = "VULNERABILITY_BASIC"
  }

  # Gateway API (for advanced ingress)
  gateway_api_config {
    channel = "CHANNEL_STANDARD"
  }

  # Logging and monitoring
  logging_config {
    enable_components = [
      "SYSTEM_COMPONENTS",
      "WORKLOADS",
    ]
  }

  monitoring_config {
    enable_components = [
      "SYSTEM_COMPONENTS",
      "STORAGE",
      "HPA",
      "POD",
      "DAEMONSET",
      "DEPLOYMENT",
      "STATEFULSET"
    ]

    managed_prometheus {
      enabled = true
    }
  }

  # Maintenance window
  maintenance_policy {
    recurring_window {
      start_time = var.maintenance_start_time
      end_time   = var.maintenance_end_time
      recurrence = var.maintenance_recurrence
    }
  }

  # Release channel for automatic upgrades
  release_channel {
    channel = var.release_channel
  }

  # Deletion protection
  deletion_protection = var.deletion_protection

  # Resource labels
  resource_labels = merge(
    var.labels,
    {
      managed_by  = "opentofu"
      environment = var.environment_type
    }
  )

  depends_on = [var.api_dependencies]
}

################################################################################
# GPU Node Pool (for ML workloads)
################################################################################

resource "google_container_node_pool" "gpu" {
  name     = "gpu-pool"
  location = var.region
  project  = var.project_id
  cluster  = google_container_cluster.cluster.name

  # Restrict to zones with L4 GPU availability
  node_locations = var.gpu_node_locations

  # Autoscaling configuration
  autoscaling {
    min_node_count  = var.gpu_pool_min_nodes
    max_node_count  = var.gpu_pool_max_nodes
    location_policy = "ANY"
  }

  # Node management
  management {
    auto_repair  = true
    auto_upgrade = true
  }

  # Node configuration
  node_config {
    machine_type = var.gpu_machine_type  # g2-standard-4 for L4 GPU
    disk_size_gb = var.gpu_pool_disk_size
    disk_type    = "pd-balanced"

    # GPU configuration
    guest_accelerator {
      type  = var.gpu_type  # nvidia-l4
      count = var.gpu_count_per_node
      gpu_driver_installation_config {
        gpu_driver_version = "LATEST"
      }
    }

    # OAuth scopes
    oauth_scopes = [
      "https://www.googleapis.com/auth/cloud-platform"
    ]

    # Workload Identity
    workload_metadata_config {
      mode = "GKE_METADATA"
    }

    # Shielded instance config
    shielded_instance_config {
      enable_secure_boot          = true
      enable_integrity_monitoring = true
    }

    labels = {
      pool          = "gpu"
      "gpu-type"    = var.gpu_type
      "accelerator" = "nvidia"
    }

    tags = ["gke-${var.cluster_name}", "gpu-pool"]
  }
lifecycle {
    ignore_changes = [node_locations]
  }
}

################################################################################
# Anthos Service Mesh (Managed) - Optional
# Note: Fleet membership is automatically created by the fleet{} block above
################################################################################

resource "google_gke_hub_feature" "service_mesh" {
  count    = var.enable_service_mesh ? 1 : 0
  provider = google-beta

  name     = "servicemesh"
  location = "global"
  project  = var.project_id

  fleet_default_member_config {
    mesh {
      management = "MANAGEMENT_AUTOMATIC"
    }
  }

  depends_on = [google_container_cluster.cluster]
}

resource "google_gke_hub_feature_membership" "service_mesh_membership" {
  count    = var.enable_service_mesh ? 1 : 0
  provider = google-beta

  location            = "global"
  project             = var.project_id
  feature             = google_gke_hub_feature.service_mesh[0].name
  membership          = google_container_cluster.cluster.fleet[0].membership_id
  membership_location = var.region

  mesh {
    management = "MANAGEMENT_AUTOMATIC"
  }
}
