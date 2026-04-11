################################################################################
# Vision Service Alerting Module
# Creates Cloud Monitoring alert policies for:
# 1. Pub/Sub DLQ message count > 0
# 2. GKE node CPU/Memory >= 90% for 5+ minutes
# 3. CronJob failures
################################################################################

# Look up existing Slack notification channel by display name
data "google_monitoring_notification_channel" "slack" {
  display_name = var.slack_channel_display_name
  project      = var.project_id
}

################################################################################
# Alert 1: Pub/Sub DLQ Message Count > 0
################################################################################

resource "google_monitoring_alert_policy" "pubsub_dlq_messages" {
  project      = var.project_id
  display_name = "[${var.environment}] Vision DLQ Messages Detected"
  combiner     = "OR"

  documentation {
    content   = <<-EOT
      ## Pub/Sub Dead Letter Queue Alert

      Messages have been sent to the Dead Letter Queue for the Vision service in the **${var.environment}** environment.

      **DLQ Subscription:** `${var.dlq_subscription_id}`

      ### Investigation Steps:
      1. Check the DLQ subscription in Cloud Console
      2. Review message contents to identify the failure pattern
      3. Check Vision service logs for processing errors
      4. After fixing, either replay messages or acknowledge them

      ### Useful Commands:
      ```bash
      # Pull messages from DLQ to inspect
      gcloud pubsub subscriptions pull ${var.dlq_subscription_id} --limit=10 --auto-ack=false

      # Check service logs
      kubectl logs -l app.kubernetes.io/name=vision-service -n ${var.namespace} --tail=100
      ```
    EOT
    mime_type = "text/markdown"
  }

  conditions {
    display_name = "DLQ message count > 0"

    condition_threshold {
      filter = <<-EOT
        resource.type = "pubsub_subscription"
        AND resource.labels.subscription_id = "${var.dlq_subscription_id}"
        AND metric.type = "pubsub.googleapis.com/subscription/num_undelivered_messages"
      EOT

      duration        = "60s"
      comparison      = "COMPARISON_GT"
      threshold_value = 0

      aggregations {
        alignment_period   = "60s"
        per_series_aligner = "ALIGN_MEAN"
      }

      trigger {
        count = 1
      }
    }
  }

  alert_strategy {
    auto_close = "604800s" # 7 days
  }

  notification_channels = [data.google_monitoring_notification_channel.slack.name]

  user_labels = merge(var.labels, {
    alert_type  = "dlq"
    environment = var.environment
    service     = "vision-service"
  })
}

################################################################################
# Alert 2: GKE Node CPU >= 90% for 5 minutes
################################################################################

resource "google_monitoring_alert_policy" "gke_node_cpu_high" {
  project      = var.project_id
  display_name = "[${var.environment}] GKE Node CPU >= 90%"
  combiner     = "OR"

  documentation {
    content   = <<-EOT
      ## GKE Node High CPU Alert

      A GKE node in cluster **${var.cluster_name}** has sustained CPU utilization >= 90% for 5+ minutes.

      ### Investigation Steps:
      1. Identify which pods are consuming high CPU
      2. Check for runaway processes or stuck jobs
      3. Consider scaling the node pool or optimizing workloads
      4. Review HPA settings if autoscaling isn't responding

      ### Useful Commands:
      ```bash
      # Get node resource usage
      kubectl top nodes

      # Get pod resource usage across namespaces
      kubectl top pods -A --sort-by=cpu

      # Check node conditions
      kubectl describe nodes | grep -A5 "Conditions:"

      # Check HPA status
      kubectl get hpa -n ${var.namespace}
      ```
    EOT
    mime_type = "text/markdown"
  }

  conditions {
    display_name = "GKE node CPU utilization >= 90%"

    condition_threshold {
      filter = <<-EOT
        resource.type = "k8s_node"
        AND resource.labels.cluster_name = "${var.cluster_name}"
        AND metric.type = "kubernetes.io/node/cpu/allocatable_utilization"
      EOT

      duration        = "300s" # 5 minutes
      comparison      = "COMPARISON_GT"
      threshold_value = 0.89 # >89% effectively means >=90%

      aggregations {
        alignment_period   = "60s"
        per_series_aligner = "ALIGN_MEAN"
      }

      trigger {
        count = 1
      }
    }
  }

  alert_strategy {
    auto_close = "1800s" # 30 minutes after condition clears
  }

  notification_channels = [data.google_monitoring_notification_channel.slack.name]

  user_labels = merge(var.labels, {
    alert_type  = "cpu"
    environment = var.environment
    resource    = "gke-node"
  })
}

################################################################################
# Alert 3: GKE Node Memory >= 90% for 5 minutes
################################################################################

resource "google_monitoring_alert_policy" "gke_node_memory_high" {
  project      = var.project_id
  display_name = "[${var.environment}] GKE Node Memory >= 90%"
  combiner     = "OR"

  documentation {
    content   = <<-EOT
      ## GKE Node High Memory Alert

      A GKE node in cluster **${var.cluster_name}** has sustained memory utilization >= 90% for 5+ minutes.

      ### Investigation Steps:
      1. Identify which pods are consuming high memory
      2. Check for memory leaks in applications
      3. Review pod memory limits and requests
      4. Consider scaling the node pool or evicting non-critical workloads

      ### Useful Commands:
      ```bash
      # Get node resource usage
      kubectl top nodes

      # Get pod memory usage
      kubectl top pods -A --sort-by=memory

      # Check for OOMKilled pods
      kubectl get pods -A -o json | jq '.items[] | select(.status.containerStatuses[]?.lastState.terminated.reason == "OOMKilled") | .metadata.name'

      # Check node memory pressure
      kubectl describe nodes | grep -A5 "Conditions:"
      ```
    EOT
    mime_type = "text/markdown"
  }

  conditions {
    display_name = "GKE node memory utilization >= 90%"

    condition_threshold {
      filter = <<-EOT
        resource.type = "k8s_node"
        AND resource.labels.cluster_name = "${var.cluster_name}"
        AND metric.type = "kubernetes.io/node/memory/allocatable_utilization"
      EOT

      duration        = "300s" # 5 minutes
      comparison      = "COMPARISON_GT"
      threshold_value = 0.89 # >89% effectively means >=90%

      aggregations {
        alignment_period   = "60s"
        per_series_aligner = "ALIGN_MEAN"
      }

      trigger {
        count = 1
      }
    }
  }

  alert_strategy {
    auto_close = "1800s" # 30 minutes after condition clears
  }

  notification_channels = [data.google_monitoring_notification_channel.slack.name]

  user_labels = merge(var.labels, {
    alert_type  = "memory"
    environment = var.environment
    resource    = "gke-node"
  })
}

################################################################################
# Alert 4: CronJob Failures (Log-based)
# Note: Metric-based k8s_job alerts not supported, using log-based approach
################################################################################

resource "google_logging_metric" "cronjob_failure_events" {
  project     = var.project_id
  name        = "vision-cronjob-failures-${var.environment}"
  description = "Count of vision-service CronJob failure events in ${var.environment}"

  filter = <<-EOT
    resource.type="k8s_cluster"
    resource.labels.cluster_name="${var.cluster_name}"
    jsonPayload.kind="Event"
    jsonPayload.reason=("BackoffLimitExceeded" OR "Failed" OR "FailedCreate")
    jsonPayload.involvedObject.name=~"vision-service-video-check.*"
    jsonPayload.involvedObject.namespace="${var.namespace}"
  EOT

  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "INT64"
    unit        = "1"

    labels {
      key         = "reason"
      value_type  = "STRING"
      description = "Failure reason"
    }
  }

  label_extractors = {
    "reason" = "EXTRACT(jsonPayload.reason)"
  }
}

resource "google_monitoring_alert_policy" "cronjob_failure_logs" {
  project      = var.project_id
  display_name = "[${var.environment}] Vision CronJob Failed (Log-based)"
  combiner     = "OR"

  documentation {
    content   = <<-EOT
      ## Vision Service CronJob Failure Alert (Log-based)

      Detected a CronJob failure event in Kubernetes logs for the **${var.environment}** environment.

      This alert triggers on Kubernetes events like:
      - BackoffLimitExceeded
      - Failed
      - FailedCreate

      ### Investigation Steps:
      1. Check recent Kubernetes events
      2. Review CronJob pod logs
      3. Verify vision-service is healthy

      ### Useful Commands:
      ```bash
      # Check events
      kubectl get events -n ${var.namespace} --sort-by='.lastTimestamp' | grep vision-service-video-check

      # Check CronJob status
      kubectl get cronjob,jobs -n ${var.namespace} -l app.kubernetes.io/name=vision-service
      ```
    EOT
    mime_type = "text/markdown"
  }

  conditions {
    display_name = "CronJob failure event logged"

    condition_threshold {
      filter = <<-EOT
        resource.type = "k8s_cluster"
        AND metric.type = "logging.googleapis.com/user/${google_logging_metric.cronjob_failure_events.name}"
      EOT

      duration        = "0s"
      comparison      = "COMPARISON_GT"
      threshold_value = 0

      aggregations {
        alignment_period   = "60s"
        per_series_aligner = "ALIGN_SUM"
      }

      trigger {
        count = 1
      }
    }
  }

  alert_strategy {
    auto_close = "86400s" # 24 hours
  }

  notification_channels = [data.google_monitoring_notification_channel.slack.name]

  user_labels = merge(var.labels, {
    alert_type  = "cronjob-logs"
    environment = var.environment
    service     = "vision-service"
  })

  depends_on = [google_logging_metric.cronjob_failure_events]
}
