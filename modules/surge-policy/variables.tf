# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
#
# The submodule re-validates the safety invariants rather than trusting the
# caller, so that it is safe to consume directly from another root module.

variable "name_prefix" {
  description = "Lowercase prefix applied to resource names, normally passed through from the root module."
  type        = string

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,23}$", var.name_prefix))
    error_message = "name_prefix must be 2-24 characters, start with a lowercase letter and contain only lowercase letters, digits and hyphens."
  }
}

variable "environment" {
  description = "Deployment environment short name."
  type        = string

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,11}$", var.environment))
    error_message = "environment must be 2-12 characters, start with a lowercase letter and contain only lowercase letters, digits and hyphens."
  }
}

variable "policy_name" {
  description = "Short identifier for this policy binding. Distinct policies may share one poller role."
  type        = string
  default     = "default"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,23}$", var.policy_name))
    error_message = "policy_name must be 2-24 characters, start with a lowercase letter and contain only lowercase letters, digits and hyphens."
  }
}

variable "vertical" {
  description = "Business vertical recorded on audit records produced under this policy."
  type        = string
  default     = "custom"

  validation {
    condition     = contains(["insurtech", "fintech", "custom"], var.vertical)
    error_message = "vertical must be one of: insurtech, fintech, custom."
  }
}

variable "watchlist" {
  description = "Signal watchlist bound to this policy. See the root module variable of the same name."
  type = list(object({
    name              = string
    keywords          = list(string)
    geo               = string
    window            = optional(string, "now_7d")
    baseline_index    = number
    spike_threshold   = number
    surge_delta_ratio = optional(number)
  }))

  validation {
    condition     = length(var.watchlist) > 0
    error_message = "watchlist must contain at least one entry."
  }

  validation {
    condition     = alltrue([for w in var.watchlist : w.spike_threshold > w.baseline_index])
    error_message = "each watchlist spike_threshold must be greater than its baseline_index."
  }
}

variable "min_capacity" {
  description = "Baseline floor capacity for the readiness setpoint."
  type        = number

  validation {
    condition     = var.min_capacity >= 0 && floor(var.min_capacity) == var.min_capacity
    error_message = "min_capacity must be a non-negative whole number."
  }
}

variable "max_capacity_ceiling" {
  description = "Hard upper bound for the readiness setpoint. Never exceeded, whatever the signal says."
  type        = number

  validation {
    condition     = var.max_capacity_ceiling >= 1 && floor(var.max_capacity_ceiling) == var.max_capacity_ceiling
    error_message = "max_capacity_ceiling must be a whole number of at least 1."
  }

  validation {
    condition     = var.max_capacity_ceiling >= var.min_capacity
    error_message = "max_capacity_ceiling must be greater than or equal to min_capacity."
  }
}

variable "cooldown_minutes" {
  description = "Minimum dwell time between upward readiness actions for the same watchlist entry."
  type        = number
  default     = 30

  validation {
    condition     = var.cooldown_minutes >= 0 && var.cooldown_minutes <= 1440 && floor(var.cooldown_minutes) == var.cooldown_minutes
    error_message = "cooldown_minutes must be a whole number between 0 and 1440."
  }
}

variable "surge_delta_ratio" {
  description = "Default minimum current/baseline ratio required to declare a surge."
  type        = number
  default     = 1.5

  validation {
    condition     = var.surge_delta_ratio > 1 && var.surge_delta_ratio <= 100
    error_message = "surge_delta_ratio must be greater than 1 and at most 100."
  }
}

variable "hysteresis_release_ratio" {
  description = "Fraction of spike_threshold the signal must fall below before an active surge is released."
  type        = number
  default     = 0.8

  validation {
    condition     = var.hysteresis_release_ratio > 0 && var.hysteresis_release_ratio <= 1
    error_message = "hysteresis_release_ratio must be greater than 0 and at most 1."
  }
}

variable "require_manual_approval" {
  description = "When true, decisions that would raise capacity are published for approval instead of applied."
  type        = bool
  default     = true
}

variable "max_retries" {
  description = "Retry attempts for transient failures."
  type        = number
  default     = 3

  validation {
    condition     = var.max_retries >= 0 && var.max_retries <= 10 && floor(var.max_retries) == var.max_retries
    error_message = "max_retries must be a whole number between 0 and 10."
  }
}

variable "circuit_breaker_threshold" {
  description = "Consecutive adapter failures after which readiness mutations halt."
  type        = number
  default     = 5

  validation {
    condition     = var.circuit_breaker_threshold >= 1 && var.circuit_breaker_threshold <= 100 && floor(var.circuit_breaker_threshold) == var.circuit_breaker_threshold
    error_message = "circuit_breaker_threshold must be a whole number between 1 and 100."
  }
}

variable "readiness_target" {
  description = <<-EOT
    Optional Application Auto Scaling target whose minimum capacity the poller
    may raise, bounded by max_capacity_ceiling. The target must already be
    registered with Application Auto Scaling; this module grants no permission
    on the underlying service. Leave null for setpoint-only operation.
  EOT
  type = object({
    service_namespace  = string
    resource_id        = string
    scalable_dimension = string
  })
  default = null
}

variable "guard_enabled" {
  description = "Turn on guard mode. In guard mode the module re-asserts max_capacity_ceiling on the readiness_target every evaluation, so capacity cannot exceed the ceiling between decisions, and it refuses to arm if anything else is scaling that target. Off by default, in which case the module proposes a bound and applies it once, rather than holding it."
  type        = bool
  default     = false
}

variable "poller_role_name" {
  description = "Name of the poller execution role that the scoped readiness policy is attached to."
  type        = string
}

variable "tags" {
  description = "Tags applied to resources created by this module."
  type        = map(string)
  default     = {}
}
