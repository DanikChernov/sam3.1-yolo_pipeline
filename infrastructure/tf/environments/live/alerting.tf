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

  # DLQ subscription short name
  dlq_subscription_id = "${each.key}-wo-status-events-sub-dlq"

  # Use existing Slack notification channel
  slack_channel_display_name = "VISIONALERT"

  labels = merge(local.common_labels, {
    environment = each.key
    service     = "vision-service"
  })

  depends_on = [module.gke_cluster]
}
