# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
#
# Fintech payment and rate-volatility readiness.
#
# A rate announcement or a payment-rail incident drives support and
# payment-status traffic within minutes, which is too fast for an approval
# round trip. This preset therefore runs in bounded automated mode: the poller
# may raise readiness on its own, but only up to max_capacity_ceiling, only
# once per cooldown window, and every decision is recorded immutably.
#
# Note what automated mode does NOT mean here: the module never touches the
# ledger, the payment rails or any customer data. It writes one bounded
# integer to an SSM parameter and, optionally, raises the minimum capacity of
# an Application Auto Scaling target that is already registered.

terraform {
  required_version = ">= 1.16.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}

provider "aws" {
  region = var.aws_region
}

module "payment_surge_guard" {
  source = "../../"

  name_prefix = var.name_prefix
  environment = var.environment
  vertical    = "fintech"

  # Payment anxiety spikes fast and decays fast: a short cadence against a one
  # day window, with a 20 minute cooldown as the anti-flapping control.
  schedule_expression = "rate(5 minutes)"
  cooldown_minutes    = 20

  adapter_mode      = var.adapter_mode
  signal_endpoint   = var.signal_endpoint
  signal_secret_arn = var.signal_secret_arn
  fixture_file      = "fixtures/fintech_rate_spike.json"

  watchlist = [
    {
      name            = "payment_delay_intent"
      keywords        = ["transfer not arrived", "payment pending", "wire delayed"]
      geo             = var.primary_geo
      window          = "now_1d"
      baseline_index  = 40
      spike_threshold = 75
    },
    {
      # Rate chatter is noisier than payment-failure chatter, so this entry
      # demands a steeper rise before it counts as a surge.
      name              = "rate_volatility_intent"
      keywords          = ["interest rate change", "mortgage rate today"]
      geo               = var.primary_geo
      window            = "now_1d"
      baseline_index    = 45
      spike_threshold   = 80
      surge_delta_ratio = 1.8
    },
  ]

  min_capacity         = 4
  max_capacity_ceiling = 24
  surge_delta_ratio    = 1.5

  # Bounded automated readiness. The ceiling is the cost and blast-radius
  # control that makes this safe to leave unattended.
  require_manual_approval = false

  readiness_target = var.readiness_target

  # Seven years in COMPLIANCE mode for prod; a short GOVERNANCE window
  # elsewhere so non-prod deployments remain disposable. See the teardown notes
  # in the repository README before changing this.
  audit_retention_days       = var.environment == "prod" ? 2557 : 7
  audit_object_lock_mode     = var.environment == "prod" ? "COMPLIANCE" : "GOVERNANCE"
  audit_bucket_force_destroy = var.environment != "prod"

  alert_email_subscriptions = var.alert_email_subscriptions
  monthly_budget_limit_usd  = var.monthly_budget_limit_usd

  tags = {
    Owner              = var.owner
    CostCenter         = var.cost_center
    DataClassification = "confidential"
    Workload           = "payment-surge-readiness"
  }
}

output "audit_bucket_name" {
  description = "Where payment readiness decisions are recorded."
  value       = module.payment_surge_guard.audit_bucket_name
}

output "alert_topic_arn" {
  description = "Subscribe the payments on-call rotation here for state-change and alarm notifications."
  value       = module.payment_surge_guard.alert_topic_arn
}

output "readiness_parameter_name" {
  description = "The bounded setpoint the support and payment-status services should read."
  value       = module.payment_surge_guard.readiness_parameter_name
}

output "dlq_url" {
  description = "Failed evaluations land here for triage."
  value       = module.payment_surge_guard.dlq_url
}

output "guardrail_defaults" {
  description = "Effective guardrails, for the change record."
  value       = module.payment_surge_guard.guardrail_defaults
}
