variable "project_id" {
  description = "GCP project ID"
  type        = string
}

variable "cluster_name" {
  description = "Name of the GKE cluster"
  type        = string
}

variable "region" {
  description = "GCP region for the cluster"
  type        = string
}

variable "network" {
  description = "VPC network name or self_link"
  type        = string
}

variable "subnetwork" {
  description = "VPC subnetwork name or self_link"
  type        = string
}

variable "environment_type" {
  description = "Type of environment: 'live' or 'non-live'"
  type        = string
  validation {
    condition     = contains(["live", "non-live"], var.environment_type)
    error_message = "environment_type must be 'live' or 'non-live'"
  }
}

variable "enable_private_nodes" {
  description = "Enable private nodes (no public IPs)"
  type        = bool
  default     = true
}

variable "enable_private_endpoint" {
  description = "Enable private control plane endpoint"
  type        = bool
  default     = false
}

variable "master_ipv4_cidr_block" {
  description = "CIDR block for the master's private IP"
  type        = string
  default     = "172.16.0.0/28"
}

variable "pods_range_name" {
  description = "Name of the secondary range for pods"
  type        = string
  default     = ""
}

variable "services_range_name" {
  description = "Name of the secondary range for services"
  type        = string
  default     = ""
}

variable "master_authorized_networks" {
  description = "List of authorized networks for master access"
  type = list(object({
    cidr_block   = string
    display_name = string
  }))
  default = []
}

################################################################################
# GPU Node Pool Configuration
################################################################################

variable "gpu_machine_type" {
  description = "Machine type for GPU nodes (must support the GPU type)"
  type        = string
  default     = "g2-standard-4"  # Designed for L4 GPU
}

variable "gpu_type" {
  description = "GPU accelerator type"
  type        = string
  default     = "nvidia-l4"
}

variable "gpu_count_per_node" {
  description = "Number of GPUs per node"
  type        = number
  default     = 1
}

variable "gpu_pool_min_nodes" {
  description = "Minimum nodes in GPU pool"
  type        = number
  default     = 0  # Scale to zero when not in use
}

variable "gpu_pool_max_nodes" {
  description = "Maximum nodes in GPU pool"
  type        = number
  default     = 3
}

variable "gpu_pool_disk_size" {
  description = "Disk size in GB for GPU pool nodes"
  type        = number
  default     = 200  # Larger for ML workloads/models
}

variable "gpu_node_locations" {
  description = "Zones where GPU nodes can be created (must have GPU availability)"
  type        = list(string)
  default     = []  # Empty means all zones in the region
}

################################################################################
# Cluster Features
################################################################################

variable "enable_service_mesh" {
  description = "Enable Anthos Service Mesh"
  type        = bool
  default     = false  # Disabled by default - adds complexity
}

variable "enable_backup" {
  description = "Enable GKE Backup agent"
  type        = bool
  default     = true
}

variable "enable_binary_authorization" {
  description = "Enable Binary Authorization"
  type        = bool
  default     = false
}

################################################################################
# Maintenance & Upgrades
################################################################################

variable "maintenance_start_time" {
  description = "Maintenance window start time (RFC3339)"
  type        = string
  default     = "2024-01-01T02:00:00Z"
}

variable "maintenance_end_time" {
  description = "Maintenance window end time (RFC3339)"
  type        = string
  default     = "2024-01-01T10:00:00Z"
}

variable "maintenance_recurrence" {
  description = "Maintenance window recurrence (RRULE format)"
  type        = string
  default     = "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR,SA,SU"
}

variable "release_channel" {
  description = "Release channel for cluster upgrades"
  type        = string
  default     = "REGULAR"
  validation {
    condition     = contains(["RAPID", "REGULAR", "STABLE"], var.release_channel)
    error_message = "release_channel must be RAPID, REGULAR, or STABLE"
  }
}

################################################################################
# Other
################################################################################

variable "deletion_protection" {
  description = "Enable deletion protection"
  type        = bool
  default     = true
}

variable "labels" {
  description = "Resource labels"
  type        = map(string)
  default     = {}
}

variable "api_dependencies" {
  description = "List of API resources to depend on"
  type        = list(any)
  default     = []
}
