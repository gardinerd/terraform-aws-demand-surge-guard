# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
#
# Operational references for runbooks, downstream modules and compliance
# review. See docs/operations.md and docs/security.md.

output "poller_role_arn" {
  description = "ARN of the least-privilege execution role used by the poller worker."
  value       = aws_iam_role.poller.arn
}

output "poller_role_name" {
  description = "Name of the poller execution role, for attaching additional scoped policies."
  value       = aws_iam_role.poller.name
}

output "kms_key_arn" {
  description = "ARN of the customer managed key protecting audit objects, the queue, the topic, logs and the resolved configuration."
  value       = local.kms_key_arn
}

output "kms_key_is_module_managed" {
  description = "True when the module created and owns the CMK; false when a key was supplied through kms_key_arn."
  value       = local.create_kms_key
}

output "audit_bucket_name" {
  description = "Name of the Object Lock protected audit bucket."
  value       = aws_s3_bucket.audit.id
}

output "audit_bucket_arn" {
  description = "ARN of the Object Lock protected audit bucket."
  value       = aws_s3_bucket.audit.arn
}

output "audit_object_lock_posture" {
  description = "Effective Object Lock retention posture of the audit trail."
  value = {
    mode           = var.audit_object_lock_mode
    retention_days = var.audit_retention_days
    audit_prefix   = local.audit_prefix
    state_prefix   = local.state_prefix
  }
}

output "dlq_url" {
  description = "URL of the KMS-encrypted dead-letter queue that receives failed evaluations."
  value       = aws_sqs_queue.dlq.id
}

output "dlq_arn" {
  description = "ARN of the KMS-encrypted dead-letter queue."
  value       = aws_sqs_queue.dlq.arn
}

output "alert_topic_arn" {
  description = "ARN of the SNS topic carrying approval requests, state-change notifications and operational alerts."
  value       = aws_sns_topic.alerts.arn
}

output "alarm_arns" {
  description = "ARNs of every CloudWatch alarm created by the module."
  value = [
    aws_cloudwatch_metric_alarm.poller_errors.arn,
    aws_cloudwatch_metric_alarm.poller_throttles.arn,
    aws_cloudwatch_metric_alarm.dlq_not_empty.arn,
    aws_cloudwatch_metric_alarm.decision_errors.arn,
    aws_cloudwatch_metric_alarm.circuit_breaker_open.arn,
    aws_cloudwatch_metric_alarm.ceiling_clamped.arn,
    aws_cloudwatch_metric_alarm.approvals_outstanding.arn,
    aws_cloudwatch_metric_alarm.guard_conflict.arn,
  ]
}

output "poller_function_name" {
  description = "Name of the poller worker function, for manual fixture invocation during smoke tests."
  value       = aws_lambda_function.poller.function_name
}

output "poller_function_arn" {
  description = "ARN of the poller worker function."
  value       = aws_lambda_function.poller.arn
}

output "poller_log_group_name" {
  description = "CloudWatch log group holding the structured decision records."
  value       = aws_cloudwatch_log_group.poller.name
}

output "schedule_rule_arn" {
  description = "ARN of the EventBridge rule driving evaluations."
  value       = aws_cloudwatch_event_rule.schedule.arn
}

output "config_parameter_name" {
  description = "SSM parameter holding the resolved runtime configuration consumed by the worker."
  value       = aws_ssm_parameter.config.name
}

output "readiness_parameter_name" {
  description = "SSM parameter holding the bounded readiness setpoint that downstream systems consume."
  value       = module.surge_policy.readiness_parameter_name
}

output "readiness_parameter_arn" {
  description = "ARN of the bounded readiness setpoint parameter."
  value       = module.surge_policy.readiness_parameter_arn
}

output "surge_policy" {
  description = "Resolved decision policy handed to the execution plane: thresholds, bounds, cooldown and approval mode."
  value       = module.surge_policy.policy
}

output "guardrail_defaults" {
  description = "Effective guardrail settings, for inclusion in change records and security reviews."
  value = {
    min_capacity              = var.min_capacity
    max_capacity_ceiling      = var.max_capacity_ceiling
    cooldown_minutes          = var.cooldown_minutes
    surge_delta_ratio         = var.surge_delta_ratio
    hysteresis_release_ratio  = var.hysteresis_release_ratio
    require_manual_approval   = var.require_manual_approval
    max_retries               = var.max_retries
    circuit_breaker_threshold = var.circuit_breaker_threshold
    adapter_mode              = var.adapter_mode
    schedule_expression       = var.schedule_expression
  }
}

output "poller_iam_policy_actions" {
  description = "Every IAM action granted to the poller role, exported so that policy hygiene can be reviewed and asserted automatically (TC-03)."
  value       = local.poller_policy_actions
}

output "poller_iam_account_scoped_statements" {
  description = "Statement ids in the poller policy that cannot be scoped to a resource ARN because the AWS API does not accept one. Empty unless X-Ray tracing is enabled (TC-03)."
  value       = local.poller_account_scoped_sids
}

output "surge_policy_iam_policy_actions" {
  description = "Every IAM action granted by the surge-policy submodule for readiness mutations."
  value       = module.surge_policy.iam_policy_actions
}

output "metric_namespace" {
  description = "CloudWatch namespace holding the decision metrics derived from structured logs."
  value       = local.metric_namespace
}

output "pqc_tls_layer_arn" {
  description = "ARN of the Lambda layer version carrying the hybrid post-quantum TLS configuration, or null when post-quantum TLS is disabled."
  value       = local.pqc_tls_layer_arn
}

output "pqc_tls_layer_version" {
  description = "Version of the post-quantum TLS layer published by the module, or null when the module did not publish one."
  value       = one(aws_lambda_layer_version.pqc_tls[*].version)
}

output "pqc_tls_openssl_conf_path" {
  description = "Path of the OpenSSL configuration file inside the attached layer, as set in the worker's OPENSSL_CONF environment variable."
  value       = var.pqc_tls_enabled ? var.pqc_tls_openssl_conf_path : null
}
