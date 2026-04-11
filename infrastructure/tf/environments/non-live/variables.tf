variable "region" {
  description = "GCP region"
  type        = string
  default     = "us-central1"
}

variable "bucket_location" {
  description = "GCS bucket location"
  type        = string
  default     = "US"
}

# VPC Configuration
variable "create_vpc" {
  description = "Create a new VPC or use existing"
  type        = bool
  default     = true
}

variable "existing_vpc_name" {
  description = "Name of existing VPC (if create_vpc = false)"
  type        = string
  default     = ""
}

variable "existing_subnet_name" {
  description = "Name of existing subnet (if create_vpc = false)"
  type        = string
  default     = ""
}

variable "subnet_cidr" {
  description = "CIDR for the subnet"
  type        = string
  default     = "10.1.0.0/20"
}

variable "pods_cidr" {
  description = "CIDR for pods secondary range"
  type        = string
  default     = "10.12.0.0/14"
}

variable "services_cidr" {
  description = "CIDR for services secondary range"
  type        = string
  default     = "10.16.0.0/20"
}

variable "master_cidr" {
  description = "CIDR for GKE master"
  type        = string
  default     = "172.16.1.0/28"
}

variable "master_authorized_networks" {
  description = "Authorized networks for master access"
  type = list(object({
    cidr_block   = string
    display_name = string
  }))
  default = []
}

variable "deletion_protection" {
  description = "Enable cluster deletion protection"
  type        = bool
  default     = false  # Less strict for non-prod
}

variable "allow_bucket_force_destroy" {
  description = "Allow bucket deletion even if not empty"
  type        = bool
  default     = true  # Easier cleanup in non-prod
}
