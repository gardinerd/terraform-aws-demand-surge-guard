# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
#
# surge-policy binds a signal watchlist to one bounded readiness action.
#
# The readiness action is intentionally indirect: the module publishes a
# bounded capacity setpoint to an SSM parameter that downstream systems read,
# and only optionally grants the poller permission to raise the minimum
# capacity of an already-registered Application Auto Scaling target. That keeps
# the blast radius of a bad signal to one parameter value unless an operator
# explicitly opts in to live scaling.

terraform {
  required_version = ">= 1.16.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}

data "aws_caller_identity" "current" {}

data "aws_partition" "current" {}

data "aws_region" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  partition  = data.aws_partition.current.partition
  region     = data.aws_region.current.region

  name_base              = "${var.name_prefix}-${var.environment}-${var.policy_name}"
  readiness_display_name = "/${var.name_prefix}/${var.environment}/surge-guard/${var.policy_name}/readiness-setpoint"

  resolved_watchlist = [
    for w in var.watchlist : {
      name              = w.name
      keywords          = w.keywords
      geo               = w.geo
      window            = w.window
      baseline_index    = w.baseline_index
      spike_threshold   = w.spike_threshold
      surge_delta_ratio = coalesce(w.surge_delta_ratio, var.surge_delta_ratio)
      release_threshold = w.spike_threshold * var.hysteresis_release_ratio
    }
  ]

  policy = {
    schema_version            = "1.0"
    name                      = var.policy_name
    vertical                  = var.vertical
    min_capacity              = var.min_capacity
    max_capacity_ceiling      = var.max_capacity_ceiling
    cooldown_minutes          = var.cooldown_minutes
    surge_delta_ratio         = var.surge_delta_ratio
    hysteresis_release_ratio  = var.hysteresis_release_ratio
    require_manual_approval   = var.require_manual_approval
    guard_enabled             = var.guard_enabled
    max_retries               = var.max_retries
    circuit_breaker_threshold = var.circuit_breaker_threshold
    readiness_parameter       = local.readiness_display_name
    readiness_target          = var.readiness_target
    watchlist                 = local.resolved_watchlist
  }

  app_autoscaling_target_arn = "arn:${local.partition}:application-autoscaling:${local.region}:${local.account_id}:scalable-target/*"

  iam_policy_statements = concat(
    [
      {
        Sid      = "ManageBoundedReadinessSetpoint"
        Effect   = "Allow"
        Action   = ["ssm:GetParameter", "ssm:PutParameter"]
        Resource = [aws_ssm_parameter.readiness.arn]
      }
    ],
    # Each optional statement is its own conditional rather than one
    # conditional holding both of them. A tuple whose elements have different
    # attribute sets cannot be unified with an empty tuple, so the two
    # statements in one branch made the configuration fail to validate.
    var.readiness_target == null ? [] : [
      {
        Sid       = "RaiseRegisteredScalableTargetMinimum"
        Effect    = "Allow"
        Action    = ["application-autoscaling:RegisterScalableTarget"]
        Resource  = [local.app_autoscaling_target_arn]
        Condition = { StringEquals = { "application-autoscaling:service-namespace" = var.readiness_target.service_namespace } }
      }
    ],
    var.readiness_target == null ? [] : [
      {
        # The Application Auto Scaling Describe APIs are account-scoped and do
        # not accept a resource ARN; this is read-only and cannot mutate state.
        Sid      = "ReadRegisteredScalableTargets"
        Effect   = "Allow"
        Action   = ["application-autoscaling:DescribeScalableTargets"]
        Resource = ["*"]
      }
    ]
  )

  iam_policy_actions = distinct(flatten([for s in local.iam_policy_statements : s.Action]))
}

# Bounded readiness setpoint. Terraform owns the parameter and its initial
# value; the poller owns subsequent values, so changes made at runtime are not
# reverted on the next apply.
resource "aws_ssm_parameter" "readiness" {
  name        = local.readiness_display_name
  description = "Bounded readiness capacity setpoint for ${local.name_base}, clamped to max_capacity_ceiling"
  type        = "String"
  data_type   = "text"
  tier        = "Standard"
  value       = tostring(var.min_capacity)

  tags = merge(var.tags, { Name = "${local.name_base}-readiness-setpoint" })

  lifecycle {
    ignore_changes = [value]
  }
}

resource "aws_iam_policy" "readiness" {
  name        = "${local.name_base}-readiness"
  description = "Scoped permissions allowing the surge poller to apply bounded readiness changes for ${local.name_base}"

  policy = jsonencode({
    Version   = "2012-10-17"
    Statement = local.iam_policy_statements
  })

  tags = merge(var.tags, { Name = "${local.name_base}-readiness" })
}

resource "aws_iam_role_policy_attachment" "readiness" {
  role       = var.poller_role_name
  policy_arn = aws_iam_policy.readiness.arn
}
