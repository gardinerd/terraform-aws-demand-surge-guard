# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
#
# Input contract for the control plane. Every guardrail that must not be
# weakened by accident is enforced here with a `validation` block so that the
# failure surfaces during `terraform plan` / `terraform test` instead of at
# runtime. See docs/decisions.md for the rules these inputs bound, and
# TC-02 in CONTRIBUTING.md for the test that asserts them.

# ---------------------------------------------------------------------------
# Naming, environment and governance tags
# ---------------------------------------------------------------------------

variable "name_prefix" {
  description = "Lowercase prefix applied to every resource name. Keep it short; it is combined with `environment` and the account id to build globally unique names."
  type        = string

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,23}$", var.name_prefix))
    error_message = "name_prefix must be 2-24 characters, start with a lowercase letter and contain only lowercase letters, digits and hyphens."
  }

  validation {
    condition     = !can(regex("--$|-$", var.name_prefix))
    error_message = "name_prefix must not end with a hyphen."
  }
}

variable "environment" {
  description = "Deployment environment short name, for example dev, staging or prod. Used in resource names and audit records."
  type        = string

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,11}$", var.environment))
    error_message = "environment must be 2-12 characters, start with a lowercase letter and contain only lowercase letters, digits and hyphens."
  }
}

variable "vertical" {
  description = "Business vertical recorded on every audit record. One of insurtech, fintech or custom."
  type        = string
  default     = "custom"

  validation {
    condition     = contains(["insurtech", "fintech", "custom"], var.vertical)
    error_message = "vertical must be one of: insurtech, fintech, custom."
  }
}

variable "tags" {
  description = "Mandatory governance and cost-allocation tags applied to every taggable resource. Must contain every key listed in `required_tag_keys` (docs/security.md)."
  type        = map(string)

  validation {
    condition     = alltrue([for k, v in var.tags : length(trimspace(v)) > 0])
    error_message = "tags must not contain empty or whitespace-only values."
  }

  validation {
    condition     = length(setsubtract(var.required_tag_keys, keys(var.tags))) == 0
    error_message = "tags is missing one or more keys listed in required_tag_keys."
  }
}

variable "required_tag_keys" {
  description = "Tag keys that callers must supply in `tags`. Narrow or widen this to match your organisation's tagging standard."
  type        = list(string)
  default     = ["Owner", "CostCenter", "DataClassification"]

  validation {
    condition     = length(var.required_tag_keys) == length(toset(var.required_tag_keys))
    error_message = "required_tag_keys must not contain duplicates."
  }
}

# ---------------------------------------------------------------------------
# Scheduling and signal ingestion
# ---------------------------------------------------------------------------

variable "schedule_expression" {
  description = "EventBridge schedule expression that drives the poller, for example rate(15 minutes) or cron(0/15 * * * ? *)."
  type        = string
  default     = "rate(15 minutes)"

  validation {
    condition     = can(regex("^(rate\\([1-9][0-9]*\\s(minute|minutes|hour|hours|day|days)\\)|cron\\(.+\\))$", var.schedule_expression))
    error_message = "schedule_expression must be a valid EventBridge rate(...) or cron(...) expression."
  }
}

variable "schedule_enabled" {
  description = "Whether the EventBridge schedule is enabled. Set to false to provision the control plane without running evaluations."
  type        = bool
  default     = true
}

variable "adapter_mode" {
  description = "Signal adapter the poller uses. OFFICIAL_API calls a configured trend endpoint, WEBHOOK_RELAY reads an internal relay, FIXTURE_REPLAY replays bundled JSON fixtures with no outbound calls (docs/adapters.md)."
  type        = string
  default     = "FIXTURE_REPLAY"

  validation {
    condition     = contains(["OFFICIAL_API", "WEBHOOK_RELAY", "FIXTURE_REPLAY"], var.adapter_mode)
    error_message = "adapter_mode must be one of: OFFICIAL_API, WEBHOOK_RELAY, FIXTURE_REPLAY."
  }
}

variable "signal_endpoint" {
  description = "HTTPS endpoint for OFFICIAL_API or WEBHOOK_RELAY adapters. Required unless adapter_mode is FIXTURE_REPLAY."
  type        = string
  default     = null

  validation {
    condition     = var.signal_endpoint == null || can(regex("^https://", var.signal_endpoint))
    error_message = "signal_endpoint must be an https:// URL; plaintext HTTP is rejected (TLS 1.2+ in transit)."
  }

  validation {
    condition     = var.adapter_mode == "FIXTURE_REPLAY" || var.signal_endpoint != null
    error_message = "signal_endpoint is required when adapter_mode is OFFICIAL_API or WEBHOOK_RELAY."
  }
}

variable "signal_secret_arn" {
  description = "Optional Secrets Manager secret ARN holding the signal credential (bearer token or relay HMAC secret). The poller reads it at runtime; no secret material is stored in Terraform state."
  type        = string
  default     = null

  validation {
    condition     = var.signal_secret_arn == null || can(regex("^arn:aws[a-z-]*:secretsmanager:[a-z0-9-]+:[0-9]{12}:secret:.+$", var.signal_secret_arn))
    error_message = "signal_secret_arn must be a Secrets Manager secret ARN."
  }
}

variable "guard_enabled" {
  description = "Turn on guard mode. In guard mode the module re-asserts max_capacity_ceiling on the readiness_target every evaluation, so capacity cannot exceed the ceiling between decisions, and it refuses to arm if anything else is scaling that target. Off by default, in which case the module proposes a bound and applies it once, rather than holding it."
  type        = bool
  default     = false
}

variable "approval_secret_arn" {
  description = "Optional Secrets Manager secret ARN holding the shared secret an approver signs a readiness approval with. When null, the approval path is disabled and an approver applies the setpoint by hand. The secret value never enters Terraform state, an environment variable or a log line."
  type        = string
  default     = null

  validation {
    condition     = var.approval_secret_arn == null || can(regex("^arn:aws[a-z-]*:secretsmanager:[a-z0-9-]+:[0-9]{12}:secret:.+$", var.approval_secret_arn))
    error_message = "approval_secret_arn must be a Secrets Manager secret ARN."
  }
}

variable "fixture_file" {
  description = "Path of the fixture bundle inside the deployment package, used when adapter_mode is FIXTURE_REPLAY."
  type        = string
  default     = "fixtures/normal_baseline.json"

  validation {
    condition     = can(regex("^fixtures/[A-Za-z0-9._-]+\\.json$", var.fixture_file))
    error_message = "fixture_file must point at a .json file under the bundled fixtures/ directory."
  }
}

variable "config_parameter_tier" {
  description = "SSM Parameter Store tier for the resolved runtime configuration. Standard is free and caps the document at 4 KB; switch to Advanced for very large watchlists."
  type        = string
  default     = "Standard"

  validation {
    condition     = contains(["Standard", "Advanced", "Intelligent-Tiering"], var.config_parameter_tier)
    error_message = "config_parameter_tier must be one of: Standard, Advanced, Intelligent-Tiering."
  }
}

variable "watchlist" {
  description = <<-EOT
    Signal watchlist. Each entry binds a keyword group and region to a spike
    threshold. `baseline_index` is the expected steady-state search index and
    `spike_threshold` the index at or above which a surge is declared.
    `surge_delta_ratio` overrides the module-wide ratio for that entry.
  EOT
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
    condition     = length(var.watchlist) == length(toset([for w in var.watchlist : w.name]))
    error_message = "watchlist entry names must be unique."
  }

  validation {
    condition     = alltrue([for w in var.watchlist : can(regex("^[a-z][a-z0-9_]{1,39}$", w.name))])
    error_message = "each watchlist name must be 2-40 characters of lowercase letters, digits and underscores."
  }

  validation {
    condition     = alltrue([for w in var.watchlist : length(w.keywords) > 0])
    error_message = "each watchlist entry must declare at least one keyword."
  }

  validation {
    condition     = alltrue([for w in var.watchlist : can(regex("^[A-Z]{2}(-[A-Z0-9]{1,3})?$", w.geo))])
    error_message = "each watchlist geo must be an ISO 3166 country or subdivision code, for example US or CA-ON."
  }

  validation {
    condition     = alltrue([for w in var.watchlist : contains(["now_1d", "now_7d", "today_1m", "today_3m"], w.window)])
    error_message = "each watchlist window must be one of: now_1d, now_7d, today_1m, today_3m."
  }

  validation {
    condition     = alltrue([for w in var.watchlist : w.baseline_index > 0 && w.baseline_index <= 100])
    error_message = "each watchlist baseline_index must be greater than 0 and at most 100 (search indices are relative, 0-100)."
  }

  validation {
    condition     = alltrue([for w in var.watchlist : w.spike_threshold > w.baseline_index && w.spike_threshold <= 100])
    error_message = "each watchlist spike_threshold must be greater than its baseline_index and at most 100."
  }

  validation {
    condition     = alltrue([for w in var.watchlist : w.surge_delta_ratio == null || w.surge_delta_ratio > 1])
    error_message = "when set, each watchlist surge_delta_ratio must be greater than 1."
  }
}

# ---------------------------------------------------------------------------
# Capacity, cooldown and approval guardrails
# ---------------------------------------------------------------------------

variable "min_capacity" {
  description = "Baseline floor capacity the readiness setpoint never drops below."
  type        = number
  default     = 2

  validation {
    condition     = var.min_capacity >= 0 && floor(var.min_capacity) == var.min_capacity
    error_message = "min_capacity must be a non-negative whole number."
  }
}

variable "max_capacity_ceiling" {
  description = "Hard upper bound on the readiness setpoint. The decision engine clamps every request to this value; it is the module's primary blast-radius and cost control."
  type        = number
  default     = 10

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
  description = "Minimum dwell time between upward readiness actions for the same watchlist entry. Prevents flapping on noisy signals."
  type        = number
  default     = 30

  validation {
    condition     = var.cooldown_minutes >= 0 && var.cooldown_minutes <= 1440 && floor(var.cooldown_minutes) == var.cooldown_minutes
    error_message = "cooldown_minutes must be a whole number between 0 and 1440."
  }
}

variable "surge_delta_ratio" {
  description = "Module-wide minimum current/baseline index ratio required to declare a surge, in addition to crossing spike_threshold."
  type        = number
  default     = 1.5

  validation {
    condition     = var.surge_delta_ratio > 1 && var.surge_delta_ratio <= 100
    error_message = "surge_delta_ratio must be greater than 1 and at most 100."
  }
}

variable "hysteresis_release_ratio" {
  description = "Fraction of spike_threshold the signal must fall below before an active surge is released. Values below 1 create hysteresis and suppress oscillation."
  type        = number
  default     = 0.8

  validation {
    condition     = var.hysteresis_release_ratio > 0 && var.hysteresis_release_ratio <= 1
    error_message = "hysteresis_release_ratio must be greater than 0 and at most 1."
  }
}

variable "require_manual_approval" {
  description = "When true the poller never mutates the readiness setpoint; it publishes an approval request to SNS and writes a pending audit record. When false it applies bounded adjustments up to max_capacity_ceiling."
  type        = bool
  default     = true
}

variable "max_retries" {
  description = "Retry attempts for transient adapter or target failures (HTTP 429 / 5xx), using exponential backoff with jitter."
  type        = number
  default     = 3

  validation {
    condition     = var.max_retries >= 0 && var.max_retries <= 10 && floor(var.max_retries) == var.max_retries
    error_message = "max_retries must be a whole number between 0 and 10."
  }
}

variable "circuit_breaker_threshold" {
  description = "Consecutive adapter failures after which the poller stops attempting readiness mutations and raises a high-severity alert (docs/decisions.md)."
  type        = number
  default     = 5

  validation {
    condition     = var.circuit_breaker_threshold >= 1 && var.circuit_breaker_threshold <= 100 && floor(var.circuit_breaker_threshold) == var.circuit_breaker_threshold
    error_message = "circuit_breaker_threshold must be a whole number between 1 and 100."
  }
}

variable "readiness_target" {
  description = <<-EOT
    Optional Application Auto Scaling target the poller may raise the minimum
    capacity of, bounded by max_capacity_ceiling. Leave null to operate in
    setpoint-only mode, where the module publishes the bounded capacity to an
    SSM parameter and downstream systems consume it.
  EOT
  type = object({
    service_namespace  = string
    resource_id        = string
    scalable_dimension = string
  })
  default = null

  validation {
    condition     = var.readiness_target == null || contains(["ecs", "ec2", "appstream", "dynamodb", "rds", "elasticmapreduce", "sagemaker", "lambda", "comprehend", "cassandra", "kafka", "neptune", "custom-resource"], try(var.readiness_target.service_namespace, ""))
    error_message = "readiness_target.service_namespace must be a valid Application Auto Scaling service namespace."
  }

  validation {
    condition     = var.readiness_target == null || can(regex("^[a-z0-9:/_-]+$", try(var.readiness_target.resource_id, "")))
    error_message = "readiness_target.resource_id must be a valid Application Auto Scaling resource id."
  }
}

# ---------------------------------------------------------------------------
# Audit trail, encryption and IAM
# ---------------------------------------------------------------------------

variable "audit_retention_days" {
  description = "S3 Object Lock default retention, in days, applied to every audit object. Objects cannot be deleted or overwritten in place before this period elapses."
  type        = number
  default     = 365

  validation {
    condition     = var.audit_retention_days >= 1 && var.audit_retention_days <= 36500 && floor(var.audit_retention_days) == var.audit_retention_days
    error_message = "audit_retention_days must be a whole number between 1 and 36500."
  }
}

variable "audit_object_lock_mode" {
  description = "Object Lock retention mode. GOVERNANCE allows privileged bypass for cleanup; COMPLIANCE cannot be bypassed by anyone, including the account root, until retention expires."
  type        = string
  default     = "GOVERNANCE"

  validation {
    condition     = contains(["GOVERNANCE", "COMPLIANCE"], var.audit_object_lock_mode)
    error_message = "audit_object_lock_mode must be GOVERNANCE or COMPLIANCE."
  }
}

variable "audit_bucket_name_override" {
  description = "Explicit audit bucket name. Leave null to derive a deterministic name from name_prefix, environment and the account id."
  type        = string
  default     = null

  validation {
    condition     = var.audit_bucket_name_override == null || can(regex("^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$", var.audit_bucket_name_override))
    error_message = "audit_bucket_name_override must be a valid S3 bucket name of 3-63 characters."
  }
}

variable "audit_bucket_force_destroy" {
  description = "Allow `terraform destroy` to delete a non-empty audit bucket. Only effective for objects whose Object Lock retention has expired, or in GOVERNANCE mode with bypass permission. Keep false in production."
  type        = bool
  default     = false
}

variable "enforce_put_encryption_headers" {
  description = "Attach bucket policy statements that reject PutObject requests which do not explicitly request aws:kms encryption with the module CMK. The bundled poller always sends those headers."
  type        = bool
  default     = true
}

variable "enable_object_lock_tamper_protection" {
  description = <<-EOT
    Deny Object Lock and versioning configuration changes, and governance
    bypass, to every principal except `audit_admin_principal_arns`. Enable in
    production only after adding the identity that runs Terraform to that list,
    otherwise later applies that change retention settings will be denied.
  EOT
  type        = bool
  default     = false

  validation {
    condition     = !var.enable_object_lock_tamper_protection || length(var.audit_admin_principal_arns) > 0
    error_message = "audit_admin_principal_arns must list at least one principal when enable_object_lock_tamper_protection is true."
  }
}

variable "audit_admin_principal_arns" {
  description = "Principal ARNs exempt from the Object Lock tamper-protection deny statements. Supports wildcards, for example arn:aws:iam::123456789012:role/platform-*."
  type        = list(string)
  default     = []
}

variable "audit_access_log_bucket" {
  description = "Optional existing bucket that receives S3 server access logs for the audit bucket. Leave null to skip access logging."
  type        = string
  default     = null
}

variable "audit_access_log_prefix" {
  description = "Key prefix for S3 server access logs, used only when audit_access_log_bucket is set."
  type        = string
  default     = "surge-guard-audit-access/"
}

variable "kms_key_arn" {
  description = "Bring-your-own customer managed KMS key ARN used for every encrypted resource. Leave null to let the module create and own a dedicated CMK with rotation enabled."
  type        = string
  default     = null

  validation {
    condition     = var.kms_key_arn == null || can(regex("^arn:aws[a-z-]*:kms:[a-z0-9-]+:[0-9]{12}:key/.+$", var.kms_key_arn))
    error_message = "kms_key_arn must be a KMS key ARN, not an alias or key id."
  }
}

variable "kms_deletion_window_days" {
  description = "Waiting period before a module-created CMK is deleted."
  type        = number
  default     = 30

  validation {
    condition     = var.kms_deletion_window_days >= 7 && var.kms_deletion_window_days <= 30
    error_message = "kms_deletion_window_days must be between 7 and 30."
  }
}

variable "permission_boundary_arn" {
  description = "Optional IAM permission boundary attached to the poller execution role, for accounts that mandate enterprise boundaries."
  type        = string
  default     = null

  validation {
    condition     = var.permission_boundary_arn == null || can(regex("^arn:aws[a-z-]*:iam::(aws|[0-9]{12}):policy/.+$", var.permission_boundary_arn))
    error_message = "permission_boundary_arn must be an IAM policy ARN."
  }
}

variable "log_retention_days" {
  description = "CloudWatch Logs retention for the poller log group."
  type        = number
  default     = 90

  validation {
    condition     = contains([1, 3, 5, 7, 14, 30, 60, 90, 120, 150, 180, 365, 400, 545, 731, 1096, 1827, 2192, 2557, 2922, 3288, 3653], var.log_retention_days)
    error_message = "log_retention_days must be a retention value supported by CloudWatch Logs."
  }
}

# ---------------------------------------------------------------------------
# Worker runtime
# ---------------------------------------------------------------------------

variable "lambda_runtime" {
  description = "Lambda runtime identifier for the poller worker."
  type        = string
  default     = "python3.13"

  validation {
    condition     = can(regex("^python3\\.(1[1-9]|[2-9][0-9])$", var.lambda_runtime))
    error_message = "lambda_runtime must be a supported python3.11+ Lambda runtime."
  }
}

variable "lambda_architecture" {
  description = "Instruction set architecture for the poller worker."
  type        = string
  default     = "arm64"

  validation {
    condition     = contains(["arm64", "x86_64"], var.lambda_architecture)
    error_message = "lambda_architecture must be arm64 or x86_64."
  }
}

variable "lambda_memory_mb" {
  description = "Memory allocated to the poller worker."
  type        = number
  default     = 256

  validation {
    condition     = var.lambda_memory_mb >= 128 && var.lambda_memory_mb <= 10240
    error_message = "lambda_memory_mb must be between 128 and 10240."
  }
}

variable "lambda_timeout_seconds" {
  description = "Poller worker timeout. Keep it well below the schedule interval."
  type        = number
  default     = 60

  validation {
    condition     = var.lambda_timeout_seconds >= 3 && var.lambda_timeout_seconds <= 900
    error_message = "lambda_timeout_seconds must be between 3 and 900."
  }
}

# ---------------------------------------------------------------------------
# Hybrid post-quantum TLS
# ---------------------------------------------------------------------------

variable "pqc_tls_enabled" {
  description = "Attach the hybrid post-quantum TLS layer to the poller worker. The layer widens the TLS group list to include X25519MLKEM768 while keeping the AL2023 cipher policy, TLS version bounds and signature algorithms unchanged. The classical groups stay in the list, so a peer without hybrid support still negotiates normally."
  type        = bool
  default     = true
}

variable "pqc_tls_layer_arn" {
  description = "Bring your own Lambda layer version carrying the post-quantum TLS configuration. When null, the module builds and publishes its own layer from layers/pqc-tls. A layer published in another account needs lambda:GetLayerVersion on the execution role."
  type        = string
  default     = null
  nullable    = true

  validation {
    condition     = var.pqc_tls_layer_arn == null || can(regex("^arn:aws[a-z-]*:lambda:[a-z0-9-]+:[0-9]{12}:layer:[^:]+:[0-9]+$", var.pqc_tls_layer_arn))
    error_message = "pqc_tls_layer_arn must be a Lambda layer version ARN, or null to let the module build the layer."
  }
}

variable "pqc_tls_openssl_conf_path" {
  description = "Absolute path of the OpenSSL configuration file inside the attached layer. The module's own layer puts it at /opt/openssl.cnf; change this when supplying a layer of your own."
  type        = string
  default     = "/opt/openssl.cnf"

  validation {
    condition     = startswith(var.pqc_tls_openssl_conf_path, "/")
    error_message = "pqc_tls_openssl_conf_path must be an absolute path."
  }
}

variable "lambda_reserved_concurrency" {
  description = "Reserved concurrency for the poller. The default of 1 serialises evaluations so two schedules can never race on the same readiness setpoint. Use -1 for no reservation."
  type        = number
  default     = 1

  validation {
    condition     = var.lambda_reserved_concurrency == -1 || var.lambda_reserved_concurrency >= 1
    error_message = "lambda_reserved_concurrency must be -1 (unreserved) or at least 1."
  }
}

variable "lambda_package_path" {
  description = "Path to a pre-built deployment zip. Leave null to let Terraform build the package from src/poller with the archive provider."
  type        = string
  default     = null
}

variable "enable_xray_tracing" {
  description = "Enable AWS X-Ray active tracing for the poller. Adds an xray:Put* statement whose resource must be * per the X-Ray API."
  type        = bool
  default     = false
}

variable "raise_on_persistent_error" {
  description = "When true the worker raises after routing a persistent failure to the DLQ, which surfaces as a Lambda Errors datapoint. When false it returns a structured error summary and relies on the audit/log metric alarms."
  type        = bool
  default     = false
}

variable "log_level" {
  description = "Structured log verbosity for the poller worker."
  type        = string
  default     = "INFO"

  validation {
    condition     = contains(["DEBUG", "INFO", "WARN", "ERROR"], var.log_level)
    error_message = "log_level must be one of: DEBUG, INFO, WARN, ERROR."
  }
}

# ---------------------------------------------------------------------------
# Alerting and cost guardrails
# ---------------------------------------------------------------------------

variable "alert_email_subscriptions" {
  description = "Email addresses subscribed to the approval/alert SNS topic. Each subscription must be confirmed out of band by the recipient."
  type        = list(string)
  default     = []

  validation {
    condition     = alltrue([for e in var.alert_email_subscriptions : can(regex("^[^@\\s]+@[^@\\s]+\\.[A-Za-z]{2,}$", e))])
    error_message = "alert_email_subscriptions must contain valid email addresses."
  }
}

variable "dlq_message_retention_seconds" {
  description = "How long failed evaluation payloads are retained in the DLQ for triage."
  type        = number
  default     = 1209600

  validation {
    condition     = var.dlq_message_retention_seconds >= 60 && var.dlq_message_retention_seconds <= 1209600
    error_message = "dlq_message_retention_seconds must be between 60 and 1209600 (14 days)."
  }
}

variable "alarm_evaluation_periods" {
  description = "Evaluation periods for the operational CloudWatch alarms."
  type        = number
  default     = 1

  validation {
    condition     = var.alarm_evaluation_periods >= 1 && var.alarm_evaluation_periods <= 10
    error_message = "alarm_evaluation_periods must be between 1 and 10."
  }
}

variable "alarm_period_seconds" {
  description = "Period, in seconds, for the operational CloudWatch alarms."
  type        = number
  default     = 300

  validation {
    condition     = contains([60, 120, 300, 600, 900, 3600], var.alarm_period_seconds)
    error_message = "alarm_period_seconds must be one of: 60, 120, 300, 600, 900, 3600."
  }
}

variable "monthly_budget_limit_usd" {
  description = "Optional monthly AWS Budgets limit, in USD, scoped to the module's cost-allocation tag. Leave null to skip budget creation."
  type        = number
  default     = null

  validation {
    condition     = var.monthly_budget_limit_usd == null || var.monthly_budget_limit_usd > 0
    error_message = "monthly_budget_limit_usd must be greater than 0 when set."
  }
}

variable "budget_cost_allocation_tag" {
  description = "Tag key used to scope the optional AWS Budgets filter. Must be present in `tags` and activated as a cost allocation tag in the payer account."
  type        = string
  default     = "CostCenter"

  validation {
    condition     = var.monthly_budget_limit_usd == null || contains(keys(var.tags), var.budget_cost_allocation_tag)
    error_message = "budget_cost_allocation_tag must be one of the keys supplied in tags when monthly_budget_limit_usd is set."
  }
}
