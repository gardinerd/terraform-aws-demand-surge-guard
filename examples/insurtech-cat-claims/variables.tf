# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0

variable "aws_region" {
  description = "Region the readiness control plane is deployed into. Keep it close to the claims platform it stages."
  type        = string
  default     = "ca-central-1"
}

variable "name_prefix" {
  description = "Resource name prefix."
  type        = string
  default     = "cat-claims"
}

variable "environment" {
  description = "Deployment environment. Start in staging with the approval gate on."
  type        = string
  default     = "staging"
}

variable "primary_geo" {
  description = "ISO 3166 region whose search momentum is watched, for example CA-ON or US-FL."
  type        = string
  default     = "CA-ON"
}

variable "adapter_mode" {
  description = "Signal source. FIXTURE_REPLAY keeps this example free of external API quota and cost."
  type        = string
  default     = "FIXTURE_REPLAY"
}

variable "owner" {
  description = "Owning team, recorded as a governance tag."
  type        = string
  default     = "claims-platform"
}

variable "cost_center" {
  description = "Cost centre, recorded as a cost-allocation tag."
  type        = string
  default     = "cc-insurtech-01"
}

variable "alert_email_subscriptions" {
  description = "Addresses that receive approval requests and operational alerts. Each must confirm its subscription."
  type        = list(string)
  default     = []
}

variable "monthly_budget_limit_usd" {
  description = "Optional monthly budget for the readiness control plane, scoped to its cost-allocation tag."
  type        = number
  default     = null
}
