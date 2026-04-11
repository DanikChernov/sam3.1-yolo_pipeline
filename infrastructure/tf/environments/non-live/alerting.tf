################################################################################
# Vision Service Alerting
# Alerts for DLQ, GKE node resources, and CronJob failures
################################################################################

module "vision_alerting" {
  source   = "../../modules/alerting"
  for_each = local.environments

  project_id   = local.project_id
  environment  = each.key
  cluster_name = local.cluster_name
  namespace    = each.value.namespace_name

  # Extract subscription short name from full path defined in environments
  # Format: projects/hh-product/subscriptions/{subscription-id}
  dlq_subscription_id = "${replace(each.key, "_", "-")}-wo-status-events-sub-dlq"

  # Use existing Slack notification channel
  slack_channel_display_name = "VISIONALERT"

  labels = merge(local.common_labels, {
    environment = each.key
    service     = "vision-service"
  })

  depends_on = [module.gke_cluster]
}
