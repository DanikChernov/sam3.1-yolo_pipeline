# Non-Live Environment Configuration
# Using existing default VPC

region          = "us-central1"
bucket_location = "US"

# Use existing default VPC instead of creating new one
create_vpc           = false
existing_vpc_name    = "default"
existing_subnet_name = "default"

# Less strict for non-prod environments
deletion_protection        = false
allow_bucket_force_destroy = true
