# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0

variable "aws_region" {
  description = "Region the readiness control plane is deployed into."
  type        = string
  default     = "us-east-1"
}

variable "name_prefix" {
  description = "Resource name prefix."
  type        = string
  default     = "pay-surge"
}

variable "environment" {
  description = "Deployment environment."
  type        = string
  default     = "staging"
}

variable "primary_geo" {
  description = "ISO 3166 region whose search momentum is watched."
  type        = string
  default     = "US"
}

variable "adapter_mode" {
  description = <<-EOT
    Signal source. FIXTURE_REPLAY keeps this example free of external quota and
    cost. Set WEBHOOK_RELAY (or OFFICIAL_API) together with signal_endpoint and
    signal_secret_arn to consume a real feed through an internal relay that
    owns the upstream credential.
  EOT
  type        = string
  default     = "FIXTURE_REPLAY"
}

variable "signal_endpoint" {
  description = "HTTPS endpoint of the internal relay or trend API. Required unless adapter_mode is FIXTURE_REPLAY."
  type        = string
  default     = null
}

variable "signal_secret_arn" {
  description = "Secrets Manager ARN holding the relay HMAC secret or API bearer token. Read at runtime; never stored in state."
  type        = string
  default     = null
}

variable "readiness_target" {
  description = <<-EOT
    Optional Application Auto Scaling target whose minimum capacity the poller
    may raise, bounded by max_capacity_ceiling. The target must already be
    registered. Leave null to run setpoint-only, where the module publishes the
    bounded capacity and your own deployment pipeline consumes it.
  EOT
  type = object({
    service_namespace  = string
    resource_id        = string
    scalable_dimension = string
  })
  default = null
}

variable "owner" {
  description = "Owning team, recorded as a governance tag."
  type        = string
  default     = "payments-platform"
}

variable "cost_center" {
  description = "Cost centre, recorded as a cost-allocation tag."
  type        = string
  default     = "cc-fintech-07"
}

variable "alert_email_subscriptions" {
  description = "Addresses that receive state-change notifications and operational alerts."
  type        = list(string)
  default     = []
}

variable "monthly_budget_limit_usd" {
  description = "Optional monthly budget for the readiness control plane."
  type        = number
  default     = null
}
