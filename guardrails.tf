# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
#
# Operational and cost guardrails. Decisions are emitted as single-line JSON,
# so the invariants that matter (errors, an open circuit breaker, a readiness
# request clamped to the ceiling) become metrics without any PutMetricData
# permission on the worker role. See docs/operations.md.

# ---------------------------------------------------------------------------
# Decision metrics derived from structured logs
# ---------------------------------------------------------------------------

locals {
  metric_names = {
    decision_errors       = "DecisionErrors"
    circuit_breaker_open  = "CircuitBreakerOpen"
    ceiling_clamped       = "CapacityCeilingClamped"
    readiness_setpoint    = "ReadinessSetpoint"
    approval_requests     = "ApprovalRequests"
    approvals_applied     = "ApprovalsApplied"
    approvals_refused     = "ApprovalsRefused"
    approvals_outstanding = "ApprovalsOutstanding"
    guard_corrections     = "GuardCorrections"
    guard_armed           = "GuardArmed"
    guard_conflicts       = "GuardConflicts"
  }
}

resource "aws_cloudwatch_log_metric_filter" "decision_error" {
  name           = "${local.name_base}-decision-error"
  log_group_name = aws_cloudwatch_log_group.poller.name
  pattern        = "{ $.log_type = \"surge_decision\" && $.decision = \"ERROR\" }"

  metric_transformation {
    name          = local.metric_names.decision_errors
    namespace     = local.metric_namespace
    value         = "1"
    default_value = 0
    unit          = "Count"
  }
}

resource "aws_cloudwatch_log_metric_filter" "circuit_breaker_open" {
  name           = "${local.name_base}-circuit-breaker-open"
  log_group_name = aws_cloudwatch_log_group.poller.name
  pattern        = "{ $.log_type = \"surge_decision\" && $.reason = \"circuit_breaker_open\" }"

  metric_transformation {
    name          = local.metric_names.circuit_breaker_open
    namespace     = local.metric_namespace
    value         = "1"
    default_value = 0
    unit          = "Count"
  }
}

resource "aws_cloudwatch_log_metric_filter" "ceiling_clamped" {
  name           = "${local.name_base}-ceiling-clamped"
  log_group_name = aws_cloudwatch_log_group.poller.name
  pattern        = "{ $.log_type = \"surge_decision\" && $.clamped IS TRUE }"

  metric_transformation {
    name          = local.metric_names.ceiling_clamped
    namespace     = local.metric_namespace
    value         = "1"
    default_value = 0
    unit          = "Count"
  }
}

# The readiness setpoint is published once per evaluation cycle, so the
# metric is a gauge of where readiness currently sits rather than a count of
# decisions.
resource "aws_cloudwatch_log_metric_filter" "readiness_setpoint" {
  name           = "${local.name_base}-readiness-setpoint"
  log_group_name = aws_cloudwatch_log_group.poller.name
  pattern        = "{ $.log_type = \"surge_runtime\" && $.setpoint IS NOT NULL }"

  metric_transformation {
    name          = local.metric_names.readiness_setpoint
    namespace     = local.metric_namespace
    value         = "$.setpoint"
    default_value = 0
    unit          = "Count"
  }
}

resource "aws_cloudwatch_log_metric_filter" "approvals_outstanding" {
  name           = "${local.name_base}-approvals-outstanding"
  log_group_name = aws_cloudwatch_log_group.poller.name
  pattern        = "{ $.log_type = \"surge_runtime\" && $.approvals_outstanding IS NOT NULL }"

  metric_transformation {
    name          = local.metric_names.approvals_outstanding
    namespace     = local.metric_namespace
    value         = "$.approvals_outstanding"
    default_value = 0
    unit          = "Count"
  }
}

resource "aws_cloudwatch_log_metric_filter" "approval_requests" {
  name           = "${local.name_base}-approval-requests"
  log_group_name = aws_cloudwatch_log_group.poller.name
  pattern        = "{ $.log_type = \"surge_decision\" && $.decision = \"APPROVAL_REQUIRED\" }"

  metric_transformation {
    name          = local.metric_names.approval_requests
    namespace     = local.metric_namespace
    value         = "1"
    default_value = 0
    unit          = "Count"
  }
}

resource "aws_cloudwatch_log_metric_filter" "approvals_applied" {
  name           = "${local.name_base}-approvals-applied"
  log_group_name = aws_cloudwatch_log_group.poller.name
  pattern        = "{ $.log_type = \"surge_approval\" && $.applied IS TRUE }"

  metric_transformation {
    name          = local.metric_names.approvals_applied
    namespace     = local.metric_namespace
    value         = "1"
    default_value = 0
    unit          = "Count"
  }
}

resource "aws_cloudwatch_log_metric_filter" "approvals_refused" {
  name           = "${local.name_base}-approvals-refused"
  log_group_name = aws_cloudwatch_log_group.poller.name
  pattern        = "{ $.log_type = \"surge_approval\" && $.applied IS FALSE }"

  metric_transformation {
    name          = local.metric_names.approvals_refused
    namespace     = local.metric_namespace
    value         = "1"
    default_value = 0
    unit          = "Count"
  }
}

# The guard's own numbers. A correction is the guard doing its job, and a
# conflict is the guard unable to do it.
resource "aws_cloudwatch_log_metric_filter" "guard_corrections" {
  name           = "${local.name_base}-guard-corrections"
  log_group_name = aws_cloudwatch_log_group.poller.name
  pattern        = "{ $.log_type = \"surge_decision\" && $.guard_corrected IS TRUE }"

  metric_transformation {
    name          = local.metric_names.guard_corrections
    namespace     = local.metric_namespace
    value         = "1"
    default_value = 0
    unit          = "Count"
  }
}

resource "aws_cloudwatch_log_metric_filter" "guard_armed" {
  name           = "${local.name_base}-guard-armed"
  log_group_name = aws_cloudwatch_log_group.poller.name
  pattern        = "{ $.log_type = \"surge_runtime\" && $.guard_armed IS TRUE }"

  metric_transformation {
    name          = local.metric_names.guard_armed
    namespace     = local.metric_namespace
    value         = "1"
    default_value = 0
    unit          = "Count"
  }
}

resource "aws_cloudwatch_log_metric_filter" "guard_conflicts" {
  name           = "${local.name_base}-guard-conflicts"
  log_group_name = aws_cloudwatch_log_group.poller.name
  pattern        = "{ $.log_type = \"surge_runtime\" && $.guard_reason = \"guard_conflicting_scaler\" }"

  metric_transformation {
    name          = local.metric_names.guard_conflicts
    namespace     = local.metric_namespace
    value         = "1"
    default_value = 0
    unit          = "Count"
  }
}

# ---------------------------------------------------------------------------
# Alarms
# ---------------------------------------------------------------------------

resource "aws_cloudwatch_metric_alarm" "poller_errors" {
  alarm_name          = "${local.name_base}-poller-invocation-errors"
  alarm_description   = "The surge readiness poller failed to complete an invocation."
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  dimensions          = { FunctionName = aws_lambda_function.poller.function_name }
  statistic           = "Sum"
  period              = var.alarm_period_seconds
  evaluation_periods  = var.alarm_evaluation_periods
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]

  tags = merge(local.common_tags, { Name = "${local.name_base}-poller-invocation-errors" })
}

resource "aws_cloudwatch_metric_alarm" "poller_throttles" {
  alarm_name          = "${local.name_base}-poller-throttles"
  alarm_description   = "The surge readiness poller was throttled; evaluations are being skipped."
  namespace           = "AWS/Lambda"
  metric_name         = "Throttles"
  dimensions          = { FunctionName = aws_lambda_function.poller.function_name }
  statistic           = "Sum"
  period              = var.alarm_period_seconds
  evaluation_periods  = var.alarm_evaluation_periods
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]

  tags = merge(local.common_tags, { Name = "${local.name_base}-poller-throttles" })
}

resource "aws_cloudwatch_metric_alarm" "dlq_not_empty" {
  alarm_name          = "${local.name_base}-poller-dlq-not-empty"
  alarm_description   = "Failed surge evaluations are sitting in the dead-letter queue and need triage."
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateNumberOfMessagesVisible"
  dimensions          = { QueueName = aws_sqs_queue.dlq.name }
  statistic           = "Maximum"
  period              = var.alarm_period_seconds
  evaluation_periods  = var.alarm_evaluation_periods
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]

  tags = merge(local.common_tags, { Name = "${local.name_base}-poller-dlq-not-empty" })
}

resource "aws_cloudwatch_metric_alarm" "decision_errors" {
  alarm_name          = "${local.name_base}-surge-decision-errors"
  alarm_description   = "One or more surge evaluations recorded an ERROR decision."
  namespace           = local.metric_namespace
  metric_name         = local.metric_names.decision_errors
  statistic           = "Sum"
  period              = var.alarm_period_seconds
  evaluation_periods  = var.alarm_evaluation_periods
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]

  depends_on = [aws_cloudwatch_log_metric_filter.decision_error]

  tags = merge(local.common_tags, { Name = "${local.name_base}-surge-decision-errors" })
}

resource "aws_cloudwatch_metric_alarm" "circuit_breaker_open" {
  alarm_name          = "${local.name_base}-surge-circuit-breaker-open"
  alarm_description   = "High severity: consecutive adapter failures opened the circuit breaker and readiness mutations are halted."
  namespace           = local.metric_namespace
  metric_name         = local.metric_names.circuit_breaker_open
  statistic           = "Sum"
  period              = var.alarm_period_seconds
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]

  depends_on = [aws_cloudwatch_log_metric_filter.circuit_breaker_open]

  tags = merge(local.common_tags, { Name = "${local.name_base}-surge-circuit-breaker-open" })
}

# Requests that were raised and have not been answered. The worker publishes
# the backlog itself, because the CloudWatch provider allows only one metric
# per query and a difference of two counters would not go negative when a
# request expires.
resource "aws_cloudwatch_metric_alarm" "approvals_outstanding" {
  alarm_name          = "${local.name_base}-surge-approvals-outstanding"
  alarm_description   = "Readiness approvals were raised and have not been answered."
  namespace           = local.metric_namespace
  metric_name         = local.metric_names.approvals_outstanding
  statistic           = "Maximum"
  period              = 3600
  comparison_operator = "GreaterThanThreshold"
  threshold           = 0
  evaluation_periods  = 1
  treat_missing_data  = "notBreaching"

  alarm_actions = [aws_sns_topic.alerts.arn]
  ok_actions    = [aws_sns_topic.alerts.arn]
}

# A guard that cannot arm is an operational failure. Something else is
# scaling the target, and the ceiling is not being held.
resource "aws_cloudwatch_metric_alarm" "guard_conflict" {
  alarm_name          = "${local.name_base}-surge-guard-conflict"
  alarm_description   = "The surge guard could not arm because another scaling policy owns the target."
  namespace           = local.metric_namespace
  metric_name         = local.metric_names.guard_conflicts
  statistic           = "Sum"
  period              = 3600
  comparison_operator = "GreaterThanThreshold"
  threshold           = 0
  evaluation_periods  = 1
  treat_missing_data  = "notBreaching"

  alarm_actions = [aws_sns_topic.alerts.arn]
  ok_actions    = [aws_sns_topic.alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "ceiling_clamped" {
  alarm_name          = "${local.name_base}-surge-ceiling-clamped"
  alarm_description   = "Readiness requests are being clamped to max_capacity_ceiling; review whether the ceiling still matches demand."
  namespace           = local.metric_namespace
  metric_name         = local.metric_names.ceiling_clamped
  statistic           = "Sum"
  period              = var.alarm_period_seconds
  evaluation_periods  = var.alarm_evaluation_periods
  threshold           = 3
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]

  depends_on = [aws_cloudwatch_log_metric_filter.ceiling_clamped]

  tags = merge(local.common_tags, { Name = "${local.name_base}-surge-ceiling-clamped" })
}

# ---------------------------------------------------------------------------
# Optional cost guardrail
# ---------------------------------------------------------------------------

resource "aws_budgets_budget" "surge_guard" {
  count = var.monthly_budget_limit_usd == null ? 0 : 1

  name         = "${local.name_base}-surge-guard-monthly"
  budget_type  = "COST"
  limit_amount = tostring(var.monthly_budget_limit_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  cost_filter {
    name   = "TagKeyValue"
    values = [format("user:%s$%s", var.budget_cost_allocation_tag, local.common_tags[var.budget_cost_allocation_tag])]
  }

  notification {
    comparison_operator       = "GREATER_THAN"
    threshold                 = 80
    threshold_type            = "PERCENTAGE"
    notification_type         = "ACTUAL"
    subscriber_sns_topic_arns = [aws_sns_topic.alerts.arn]
  }

  notification {
    comparison_operator       = "GREATER_THAN"
    threshold                 = 100
    threshold_type            = "PERCENTAGE"
    notification_type         = "FORECASTED"
    subscriber_sns_topic_arns = [aws_sns_topic.alerts.arn]
  }
}

# ---------------------------------------------------------------------------
# Posture checks. These raise plan-time warnings rather than hard failures, so
# that a non-production account can run relaxed settings deliberately while a
# production account still gets told when it drifts off the intended posture.
# ---------------------------------------------------------------------------

check "production_guardrail_posture" {
  assert {
    condition     = var.environment != "prod" || var.cooldown_minutes >= 10
    error_message = "In prod a cooldown of at least 10 minutes is recommended; shorter windows allow readiness flapping on noisy signals."
  }

  assert {
    condition     = var.environment != "prod" || var.audit_object_lock_mode == "COMPLIANCE"
    error_message = "In prod, audit_object_lock_mode = COMPLIANCE is recommended so retention cannot be bypassed, including by the account root."
  }

  assert {
    condition     = var.environment != "prod" || !var.audit_bucket_force_destroy
    error_message = "audit_bucket_force_destroy should be false in prod so a destroy cannot discard retained audit evidence."
  }

  assert {
    condition     = var.environment != "prod" || var.adapter_mode != "FIXTURE_REPLAY"
    error_message = "adapter_mode = FIXTURE_REPLAY replays bundled fixtures and is intended for local, CI and drill use, not prod."
  }
}

check "blast_radius_posture" {
  assert {
    condition     = var.max_capacity_ceiling <= var.min_capacity * 10 || var.min_capacity == 0
    error_message = "max_capacity_ceiling is more than 10x min_capacity; confirm that this blast radius and its cost are intended."
  }

  assert {
    condition     = var.require_manual_approval || var.cooldown_minutes > 0
    error_message = "Automated readiness mode with cooldown_minutes = 0 removes the only anti-flapping control; set a cooldown or require approval."
  }
}

check "guard_mode_posture" {
  assert {
    condition     = !var.guard_enabled || var.readiness_target != null
    error_message = "guard_enabled without a readiness_target can only correct a setpoint that was written out of band; there is no target to hold the ceiling on. Set readiness_target, or leave guard mode off."
  }

  assert {
    condition     = !var.guard_enabled || !var.require_manual_approval
    error_message = "guard_enabled with require_manual_approval pulls the target back to the ceiling on a floor an operator approved by hand. Confirm that is what you want."
  }
}

check "post_quantum_tls_posture" {
  assert {
    condition = (
      !var.pqc_tls_enabled
      || var.pqc_tls_layer_arn != null
      || can(regex("^python3\\.(1[3-9]|[2-9][0-9])$", var.lambda_runtime))
    )
    error_message = "pqc_tls_enabled with a module-built layer needs a python3.13+ runtime. Earlier runtimes bundle OpenSSL 1.1.1, which does not know the X25519MLKEM768 group, so the configuration would be ignored and the connection would stay classical. Supply pqc_tls_layer_arn, or set pqc_tls_enabled = false."
  }
}
