# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0

output "policy" {
  description = "Resolved decision policy consumed by the poller worker: bounds, thresholds, cooldown, approval mode and the normalised watchlist."
  value       = local.policy
}

output "policy_json" {
  description = "The resolved decision policy as a JSON document, for inspection or for feeding a worker deployed outside this module."
  value       = jsonencode(local.policy)
}

output "readiness_parameter_name" {
  description = "Name of the SSM parameter holding the bounded readiness setpoint."
  value       = aws_ssm_parameter.readiness.name
}

output "readiness_parameter_arn" {
  description = "ARN of the SSM parameter holding the bounded readiness setpoint."
  value       = aws_ssm_parameter.readiness.arn
}

output "iam_policy_arn" {
  description = "ARN of the scoped readiness policy attached to the poller role."
  value       = aws_iam_policy.readiness.arn
}

output "iam_policy_actions" {
  description = "Every IAM action this module grants, exported for policy hygiene review and automated assertions."
  value       = local.iam_policy_actions
}

output "iam_policy" {
  description = "The rendered readiness IAM policy, so a reviewer can read the statements and their resources rather than the action list alone."
  value       = jsondecode(aws_iam_policy.readiness.policy)
}

output "resolved_watchlist" {
  description = "Watchlist with per-entry surge ratios and hysteresis release thresholds resolved."
  value       = local.resolved_watchlist
}
