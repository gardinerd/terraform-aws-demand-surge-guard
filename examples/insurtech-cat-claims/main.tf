# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
#
# Insurtech catastrophe claims readiness.
#
# Severe hail or flooding shows up as a regional search surge hours before the
# claims queue saturates. This preset stages readiness early but keeps a human
# in the loop: the poller publishes an approval request and writes a pending
# audit record, it never moves capacity on its own.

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

module "cat_claims_surge_guard" {
  source = "../../"

  name_prefix = var.name_prefix
  environment = var.environment
  vertical    = "insurtech"

  # Catastrophe interest builds over days, so a 15 minute cadence against a
  # 7 day window is plenty, and a 45 minute cooldown stops the claims platform
  # from being re-staged on every aftershock in the signal.
  schedule_expression = "rate(15 minutes)"
  cooldown_minutes    = 45

  # Fixtures by default: this example plans, applies and can be smoke tested
  # with no external API quota. Switch to OFFICIAL_API or WEBHOOK_RELAY and
  # supply signal_endpoint/signal_secret_arn when you wire a real feed.
  adapter_mode = var.adapter_mode
  fixture_file = "fixtures/insurtech_cat_hail_spike.json"

  watchlist = [
    {
      name            = "cat_hail_flood"
      keywords        = ["hail damage claim", "flood damage claim", "roof damage insurance"]
      geo             = var.primary_geo
      window          = "now_7d"
      baseline_index  = 34
      spike_threshold = 70
    },
    {
      name            = "claim_filing_intent"
      keywords        = ["how to file a claim", "insurance adjuster wait"]
      geo             = var.primary_geo
      window          = "now_7d"
      baseline_index  = 28
      spike_threshold = 65
    },
  ]

  # Bounded readiness: three units of standing capacity, never more than
  # eighteen, and a surge must be both absolutely high and 1.6x its own
  # baseline before it counts.
  min_capacity             = 3
  max_capacity_ceiling     = 18
  surge_delta_ratio        = 1.6
  hysteresis_release_ratio = 0.75

  # Approval gated. Flip to false only once the audit receipts from staging
  # have been reviewed and the ceiling is signed off.
  require_manual_approval = true

  # Retention is environment-sensitive on purpose. In prod: seven years in
  # COMPLIANCE mode, which nobody -- including the account root -- can shorten
  # once an object is written. Everywhere else: GOVERNANCE mode with a short
  # window, so a test deployment can actually be torn down. Setting COMPLIANCE
  # in a sandbox is the most common way to end up with a bucket you cannot
  # delete for seven years.
  audit_retention_days       = var.environment == "prod" ? 2557 : 7
  audit_object_lock_mode     = var.environment == "prod" ? "COMPLIANCE" : "GOVERNANCE"
  audit_bucket_force_destroy = var.environment != "prod"

  alert_email_subscriptions = var.alert_email_subscriptions
  monthly_budget_limit_usd  = var.monthly_budget_limit_usd

  tags = {
    Owner              = var.owner
    CostCenter         = var.cost_center
    DataClassification = "internal"
    Workload           = "cat-claims-surge-readiness"
  }
}

output "audit_bucket_name" {
  description = "Where catastrophe readiness decisions are recorded."
  value       = module.cat_claims_surge_guard.audit_bucket_name
}

output "alert_topic_arn" {
  description = "Subscribe the claims on-call rotation here to receive approval requests."
  value       = module.cat_claims_surge_guard.alert_topic_arn
}

output "poller_function_name" {
  description = "Invoke this with a fixture event during the TC-09 smoke test."
  value       = module.cat_claims_surge_guard.poller_function_name
}

output "readiness_parameter_name" {
  description = "The bounded setpoint the claims platform should read."
  value       = module.cat_claims_surge_guard.readiness_parameter_name
}

output "guardrail_defaults" {
  description = "Effective guardrails, for the change record."
  value       = module.cat_claims_surge_guard.guardrail_defaults
}
