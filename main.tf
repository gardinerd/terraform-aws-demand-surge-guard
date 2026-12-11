# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
#
# Control plane: identity, encryption, schedule, worker runtime, dead-letter
# queue, notification topic and the resolved runtime configuration consumed by
# the execution plane. See docs/architecture.md for the two-plane split.

data "aws_caller_identity" "current" {}

data "aws_partition" "current" {}

data "aws_region" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  partition  = data.aws_partition.current.partition

  # Provider v6 exposes `region` on this data source and deprecates `name`.
  # If you pin an older provider line, swap this to `.name`.
  region = data.aws_region.current.region

  name_base      = "${var.name_prefix}-${var.environment}"
  poller_name    = "${var.name_prefix}-${var.environment}-poller"
  role_name      = "${var.name_prefix}-${var.environment}-poller"
  log_group_name = "/aws/lambda/${var.name_prefix}-${var.environment}-poller"

  audit_bucket_name = coalesce(var.audit_bucket_name_override, "${var.name_prefix}-${var.environment}-audit-${local.account_id}")

  audit_prefix = "audit"
  state_prefix = "state"

  config_parameter_name = "/${var.name_prefix}/${var.environment}/surge-guard/config"
  metric_namespace      = "SurgeGuard/${var.name_prefix}-${var.environment}"

  create_kms_key = var.kms_key_arn == null
  kms_key_arn    = local.create_kms_key ? aws_kms_key.this[0].arn : var.kms_key_arn

  lambda_package      = var.lambda_package_path == null ? data.archive_file.poller[0].output_path : var.lambda_package_path
  lambda_package_hash = var.lambda_package_path == null ? data.archive_file.poller[0].output_base64sha256 : filebase64sha256(var.lambda_package_path)

  # The post-quantum TLS layer is either the one the module publishes or the
  # one the caller supplied. `one()` collapses the absent case to null so the
  # function can carry an empty layer list.
  pqc_tls_layer_arn = (
    !var.pqc_tls_enabled
    ? null
    : (
      var.pqc_tls_layer_arn != null
      ? var.pqc_tls_layer_arn
      : one(aws_lambda_layer_version.pqc_tls[*].arn)
    )
  )

  # A layer published in another account needs an explicit read grant on the
  # execution role. A layer in this account does not.
  pqc_tls_layer_is_cross_account = (
    var.pqc_tls_layer_arn != null
    ? !strcontains(var.pqc_tls_layer_arn, ":${local.account_id}:")
    : false
  )

  # Module values first so caller-supplied tags always win on conflict.
  common_tags = merge({
    Module      = "terraform-aws-demand-surge-guard"
    ManagedBy   = "terraform"
    Environment = var.environment
    Vertical    = var.vertical
  }, var.tags)

  # Service principals that need to use the CMK: CloudWatch alarms and
  # EventBridge publish through the encrypted topic and queue.
  kms_service_principals = concat(
    ["cloudwatch.amazonaws.com", "events.amazonaws.com"],
    var.monthly_budget_limit_usd == null ? [] : ["budgets.amazonaws.com"]
  )

  # Service principals allowed to publish to the alert topic.
  sns_publisher_services = concat(
    ["cloudwatch.amazonaws.com"],
    var.monthly_budget_limit_usd == null ? [] : ["budgets.amazonaws.com"]
  )

  # Resolved configuration handed to the execution plane. Kept out of Lambda
  # environment variables so large watchlists are not bound by the 4 KB limit.
  runtime_config = {
    schema_version = "1.0"
    generated_by   = "terraform-aws-demand-surge-guard"
    environment    = var.environment
    vertical       = var.vertical
    adapter_mode   = var.adapter_mode
    policy         = module.surge_policy.policy
  }
}

# ---------------------------------------------------------------------------
# Customer managed encryption key (created unless the caller brings one)
# ---------------------------------------------------------------------------

resource "aws_kms_key" "this" {
  count = local.create_kms_key ? 1 : 0

  description             = "CMK for ${local.name_base} surge readiness audit, queue, topic and log encryption"
  deletion_window_in_days = var.kms_deletion_window_days
  enable_key_rotation     = true
  multi_region            = false
  policy                  = local.kms_key_policy

  tags = merge(local.common_tags, { Name = "${local.name_base}-cmk" })
}

resource "aws_kms_alias" "this" {
  count = local.create_kms_key ? 1 : 0

  name          = "alias/${local.name_base}-surge-guard"
  target_key_id = aws_kms_key.this[0].key_id
}

locals {
  kms_key_policy = jsonencode({
    Version = "2012-10-17"
    Id      = "${local.name_base}-surge-guard-key-policy"
    Statement = concat([
      {
        Sid       = "EnableAccountRootDelegationToIam"
        Effect    = "Allow"
        Principal = { AWS = "arn:${local.partition}:iam::${local.account_id}:root" }
        Action    = ["kms:*"]
        Resource  = ["*"]
      },
      {
        Sid       = "AllowCloudWatchLogsEncryption"
        Effect    = "Allow"
        Principal = { Service = "logs.${local.region}.amazonaws.com" }
        Action    = ["kms:Encrypt*", "kms:Decrypt*", "kms:ReEncrypt*", "kms:GenerateDataKey*", "kms:Describe*"]
        Resource  = ["*"]
        Condition = { ArnLike = { "kms:EncryptionContext:aws:logs:arn" = "arn:${local.partition}:logs:${local.region}:${local.account_id}:log-group:*" } }
      },
      {
        Sid       = "AllowServiceIntegrationsToUseKey"
        Effect    = "Allow"
        Principal = { Service = local.kms_service_principals }
        Action    = ["kms:GenerateDataKey*", "kms:Decrypt"]
        Resource  = ["*"]
        Condition = { StringEquals = { "aws:SourceAccount" = local.account_id } }
      }
    ])
  })
}

# ---------------------------------------------------------------------------
# Dead-letter queue and notification topic
# ---------------------------------------------------------------------------

resource "aws_sqs_queue" "dlq" {
  name                      = "${local.name_base}-poller-dlq"
  message_retention_seconds = var.dlq_message_retention_seconds
  kms_master_key_id         = local.kms_key_arn

  # Only valid for a KMS-encrypted queue, and it is what bounds the number of
  # KMS calls the queue makes. The provider clears it for an SQS-managed queue.
  kms_data_key_reuse_period_seconds = 300

  # `sqs_managed_sse_enabled` is deliberately not set. From provider v6 the two
  # arguments are mutually exclusive at the configuration level, so naming the
  # CMK is what selects customer-managed encryption.

  tags = merge(local.common_tags, { Name = "${local.name_base}-poller-dlq" })
}

resource "aws_sqs_queue_policy" "dlq" {
  queue_url = aws_sqs_queue.dlq.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "AllowOwnerAccountAdministration"
        Effect    = "Allow"
        Principal = { AWS = "arn:${local.partition}:iam::${local.account_id}:root" }
        Action    = ["sqs:*"]
        Resource  = [aws_sqs_queue.dlq.arn]
      },
      {
        Sid       = "AllowEventBridgeTargetDeadLettering"
        Effect    = "Allow"
        Principal = { Service = "events.amazonaws.com" }
        Action    = ["sqs:SendMessage"]
        Resource  = [aws_sqs_queue.dlq.arn]
        Condition = { ArnEquals = { "aws:SourceArn" = aws_cloudwatch_event_rule.schedule.arn } }
      },
      {
        Sid       = "DenyInsecureTransport"
        Effect    = "Deny"
        Principal = "*"
        Action    = ["sqs:*"]
        Resource  = [aws_sqs_queue.dlq.arn]
        Condition = { Bool = { "aws:SecureTransport" = "false" } }
      }
    ]
  })
}

resource "aws_sns_topic" "alerts" {
  name              = "${local.name_base}-surge-alerts"
  kms_master_key_id = local.kms_key_arn

  tags = merge(local.common_tags, { Name = "${local.name_base}-surge-alerts" })
}

resource "aws_sns_topic_policy" "alerts" {
  arn = aws_sns_topic.alerts.arn

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "AllowOwnerAccountAdministration"
        Effect    = "Allow"
        Principal = { AWS = "arn:${local.partition}:iam::${local.account_id}:root" }
        Action    = ["sns:Publish", "sns:Subscribe", "sns:Unsubscribe", "sns:GetTopicAttributes", "sns:SetTopicAttributes", "sns:ListSubscriptionsByTopic", "sns:AddPermission", "sns:RemovePermission", "sns:DeleteTopic"]
        Resource  = [aws_sns_topic.alerts.arn]
      },
      {
        Sid       = "AllowAwsServiceAlarmsToPublish"
        Effect    = "Allow"
        Principal = { Service = local.sns_publisher_services }
        Action    = ["sns:Publish"]
        Resource  = [aws_sns_topic.alerts.arn]
        Condition = { StringEquals = { "aws:SourceAccount" = local.account_id } }
      },
      {
        Sid       = "DenyInsecureTransport"
        Effect    = "Deny"
        Principal = "*"
        Action    = ["sns:Publish"]
        Resource  = [aws_sns_topic.alerts.arn]
        Condition = { Bool = { "aws:SecureTransport" = "false" } }
      },
    ]
  })
}

resource "aws_sns_topic_subscription" "alert_emails" {
  for_each = toset(var.alert_email_subscriptions)

  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = each.value
}

# ---------------------------------------------------------------------------
# Execution role and least-privilege policy
# ---------------------------------------------------------------------------

resource "aws_iam_role" "poller" {
  name                 = local.role_name
  description          = "Execution role for the ${local.name_base} surge readiness poller"
  permissions_boundary = var.permission_boundary_arn
  max_session_duration = 3600

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "AllowLambdaServiceToAssume"
        Effect    = "Allow"
        Principal = { Service = "lambda.amazonaws.com" }
        Action    = ["sts:AssumeRole"]
        Condition = { StringEquals = { "aws:SourceAccount" = local.account_id } }
      },
    ]
  })

  tags = merge(local.common_tags, { Name = local.role_name })
}

# Statement specifications rather than finished statements. `scope` records the
# intent of each grant: "resource" means the statement names explicit ARNs,
# "account" means the AWS API itself refuses a resource ARN. Keeping that intent
# in the data lets outputs.tf publish it, and lets TC-03 assert that no
# statement has quietly grown an account-wide grant.
locals {
  poller_statement_specs = concat(
    [
      {
        sid       = "WriteOwnLogStreams"
        scope     = "resource"
        actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        resources = ["${aws_cloudwatch_log_group.poller.arn}:*"]
      },
      {
        sid       = "WriteImmutableAuditRecords"
        scope     = "resource"
        actions   = ["s3:PutObject"]
        resources = ["${aws_s3_bucket.audit.arn}/${local.audit_prefix}/*", "${aws_s3_bucket.audit.arn}/${local.state_prefix}/*"]
      },
      {
        sid       = "ReadDecisionState"
        scope     = "resource"
        actions   = ["s3:GetObject", "s3:GetObjectVersion"]
        resources = ["${aws_s3_bucket.audit.arn}/${local.state_prefix}/*"]
      },
      {
        # The approval path reads back the sealed record behind a pending
        # request, so that an approval can be checked against the record it
        # claims to answer. The audit trail holds aggregate index values and
        # operational metadata only, so reading it is not a disclosure.
        sid       = "ReadOwnAuditRecords"
        scope     = "resource"
        actions   = ["s3:GetObject"]
        resources = ["${aws_s3_bucket.audit.arn}/${local.audit_prefix}/*"]
      },
      {
        sid       = "UseModuleCmk"
        scope     = "resource"
        actions   = ["kms:Encrypt", "kms:Decrypt", "kms:GenerateDataKey", "kms:DescribeKey"]
        resources = [local.kms_key_arn]
      },
      {
        sid       = "RouteFailuresToDlq"
        scope     = "resource"
        actions   = ["sqs:SendMessage", "sqs:GetQueueAttributes"]
        resources = [aws_sqs_queue.dlq.arn]
      },
      {
        sid       = "PublishApprovalAndAlertEvents"
        scope     = "resource"
        actions   = ["sns:Publish"]
        resources = [aws_sns_topic.alerts.arn]
      },
      {
        sid       = "ReadResolvedConfiguration"
        scope     = "resource"
        actions   = ["ssm:GetParameter"]
        resources = [aws_ssm_parameter.config.arn]
      },
    ],
    var.signal_secret_arn == null ? [] : [
      {
        sid       = "ReadSignalCredential"
        scope     = "resource"
        actions   = ["secretsmanager:GetSecretValue"]
        resources = [var.signal_secret_arn]
      }
    ],
    var.approval_secret_arn == null ? [] : [
      {
        # The approval secret lets the worker verify that an instruction came
        # from someone holding it. Without it, the approval path is disabled.
        sid       = "ReadApprovalCredential"
        scope     = "resource"
        actions   = ["secretsmanager:GetSecretValue"]
        resources = [var.approval_secret_arn]
      }
    ],
    var.enable_xray_tracing ? [
      {
        # The X-Ray ingestion APIs do not accept a resource ARN. This is the
        # only account-scoped grant the module can produce, it is opt-in, and
        # it cannot mutate anything this module owns.
        sid       = "PublishTraceSegments"
        scope     = "account"
        actions   = ["xray:PutTraceSegments", "xray:PutTelemetryRecords"]
        resources = ["*"]
      }
    ] : [],
    # A post-quantum TLS layer published in another account is not readable by
    # the execution role without this grant. A layer in this account needs
    # nothing, so the statement only appears when the layer is foreign.
    local.pqc_tls_layer_is_cross_account ? [
      {
        sid       = "ReadForeignPostQuantumTlsLayer"
        scope     = "resource"
        actions   = ["lambda:GetLayerVersion"]
        resources = [var.pqc_tls_layer_arn]
      }
    ] : []
  )

  poller_policy_statements = [
    for spec in local.poller_statement_specs : {
      Sid      = spec.sid
      Effect   = "Allow"
      Action   = spec.actions
      Resource = spec.resources
    }
  ]

  # Exported for compliance review and asserted by TC-03.
  poller_policy_actions      = distinct(flatten([for spec in local.poller_statement_specs : spec.actions]))
  poller_account_scoped_sids = [for spec in local.poller_statement_specs : spec.sid if spec.scope == "account"]
}

resource "aws_iam_policy" "poller" {
  name        = "${local.name_base}-poller"
  description = "Least-privilege permissions for the ${local.name_base} surge readiness poller"

  policy = jsonencode({
    Version   = "2012-10-17"
    Statement = local.poller_policy_statements
  })

  tags = merge(local.common_tags, { Name = "${local.name_base}-poller" })
}

resource "aws_iam_role_policy_attachment" "poller" {
  role       = aws_iam_role.poller.name
  policy_arn = aws_iam_policy.poller.arn
}

# ---------------------------------------------------------------------------
# Resolved runtime configuration
# ---------------------------------------------------------------------------

resource "aws_ssm_parameter" "config" {
  name        = local.config_parameter_name
  description = "Resolved surge readiness policy for ${local.name_base}"
  type        = "SecureString"
  key_id      = local.kms_key_arn
  tier        = var.config_parameter_tier
  value       = jsonencode(local.runtime_config)

  tags = merge(local.common_tags, { Name = "${local.name_base}-config" })
}

# ---------------------------------------------------------------------------
# Reusable policy binding (signal set -> bounded readiness action)
# ---------------------------------------------------------------------------

module "surge_policy" {
  source = "./modules/surge-policy"

  name_prefix               = var.name_prefix
  environment               = var.environment
  policy_name               = "default"
  vertical                  = var.vertical
  watchlist                 = var.watchlist
  min_capacity              = var.min_capacity
  max_capacity_ceiling      = var.max_capacity_ceiling
  cooldown_minutes          = var.cooldown_minutes
  surge_delta_ratio         = var.surge_delta_ratio
  hysteresis_release_ratio  = var.hysteresis_release_ratio
  require_manual_approval   = var.require_manual_approval
  max_retries               = var.max_retries
  circuit_breaker_threshold = var.circuit_breaker_threshold
  readiness_target          = var.readiness_target
  poller_role_name          = aws_iam_role.poller.name
  guard_enabled             = var.guard_enabled
  tags                      = local.common_tags
}

# ---------------------------------------------------------------------------
# Worker runtime
# ---------------------------------------------------------------------------

data "archive_file" "poller" {
  count = var.lambda_package_path == null ? 1 : 0

  type        = "zip"
  source_dir  = "${path.module}/src/poller"
  output_path = "${path.module}/.build/dsg-worker.zip"

  excludes = [
    "tests",
    "pyproject.toml",
    "requirements-dev.txt",
    "README.md",
    "__pycache__",
    ".pytest_cache",
  ]
}

resource "aws_cloudwatch_log_group" "poller" {
  name              = local.log_group_name
  retention_in_days = var.log_retention_days
  kms_key_id        = local.kms_key_arn

  tags = merge(local.common_tags, { Name = local.log_group_name })
}

# ---------------------------------------------------------------------------
# Hybrid post-quantum TLS
#
# The AL2023 base image behind the Lambda Python runtimes ships an OpenSSL that
# understands the X25519MLKEM768 hybrid key exchange, but the system crypto
# policy restricts the offered groups to the classical ones. This layer ships
# an OpenSSL configuration that reuses that policy and widens only the group
# list, and the function is pointed at it through OPENSSL_CONF.
#
# This changes encryption in transit. It does not change encryption at rest:
# SSE-KMS only accepts symmetric keys, and the AES-256-GCM underneath is
# already quantum-resistant. See docs/security.md.
# ---------------------------------------------------------------------------

data "archive_file" "pqc_tls" {
  count = var.pqc_tls_enabled && var.pqc_tls_layer_arn == null ? 1 : 0

  type        = "zip"
  source_dir  = "${path.module}/layers/pqc-tls"
  output_path = "${path.module}/.build/pqc-tls-layer.zip"
}

resource "aws_lambda_layer_version" "pqc_tls" {
  count = var.pqc_tls_enabled && var.pqc_tls_layer_arn == null ? 1 : 0

  layer_name          = "${local.name_base}-pqc-tls"
  description         = "Hybrid post-quantum TLS (X25519MLKEM768) for the surge readiness worker"
  filename            = data.archive_file.pqc_tls[0].output_path
  source_code_hash    = data.archive_file.pqc_tls[0].output_base64sha256
  compatible_runtimes = [var.lambda_runtime]
  license_info        = "Apache-2.0"
}

resource "aws_lambda_function" "poller" {
  function_name = local.poller_name
  description   = "Evaluates regional demand signals and emits bounded, audited surge readiness decisions"
  role          = aws_iam_role.poller.arn
  handler       = "surge_guard.handler.lambda_handler"
  runtime       = var.lambda_runtime
  architectures = [var.lambda_architecture]
  memory_size   = var.lambda_memory_mb
  timeout       = var.lambda_timeout_seconds
  publish       = true

  filename                       = local.lambda_package
  source_code_hash               = local.lambda_package_hash
  reserved_concurrent_executions = var.lambda_reserved_concurrency
  layers                         = local.pqc_tls_layer_arn == null ? [] : [local.pqc_tls_layer_arn]

  dead_letter_config {
    target_arn = aws_sqs_queue.dlq.arn
  }

  logging_config {
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.poller.name
  }

  tracing_config {
    mode = var.enable_xray_tracing ? "Active" : "PassThrough"
  }

  environment {
    variables = merge(
      {
        SURGE_GUARD_ENVIRONMENT               = var.environment
        SURGE_GUARD_VERTICAL                  = var.vertical
        SURGE_GUARD_ADAPTER_MODE              = var.adapter_mode
        SURGE_GUARD_CONFIG_PARAMETER          = aws_ssm_parameter.config.name
        SURGE_GUARD_AUDIT_BUCKET              = aws_s3_bucket.audit.id
        SURGE_GUARD_AUDIT_PREFIX              = local.audit_prefix
        SURGE_GUARD_STATE_PREFIX              = local.state_prefix
        SURGE_GUARD_KMS_KEY_ARN               = local.kms_key_arn
        SURGE_GUARD_DLQ_URL                   = aws_sqs_queue.dlq.id
        SURGE_GUARD_ALERT_TOPIC_ARN           = aws_sns_topic.alerts.arn
        SURGE_GUARD_READINESS_PARAMETER       = module.surge_policy.readiness_parameter_name
        SURGE_GUARD_REQUIRE_MANUAL_APPROVAL   = tostring(var.require_manual_approval)
        SURGE_GUARD_GUARD_ENABLED             = tostring(var.guard_enabled)
        SURGE_GUARD_MIN_CAPACITY              = tostring(var.min_capacity)
        SURGE_GUARD_MAX_CAPACITY_CEILING      = tostring(var.max_capacity_ceiling)
        SURGE_GUARD_COOLDOWN_MINUTES          = tostring(var.cooldown_minutes)
        SURGE_GUARD_SURGE_DELTA_RATIO         = tostring(var.surge_delta_ratio)
        SURGE_GUARD_HYSTERESIS_RELEASE_RATIO  = tostring(var.hysteresis_release_ratio)
        SURGE_GUARD_MAX_RETRIES               = tostring(var.max_retries)
        SURGE_GUARD_CIRCUIT_BREAKER_THRESHOLD = tostring(var.circuit_breaker_threshold)
        SURGE_GUARD_SIGNAL_ENDPOINT           = var.signal_endpoint == null ? "" : var.signal_endpoint
        SURGE_GUARD_SIGNAL_SECRET_ARN         = var.signal_secret_arn == null ? "" : var.signal_secret_arn
        SURGE_GUARD_APPROVAL_SECRET_ARN       = var.approval_secret_arn == null ? "" : var.approval_secret_arn
        SURGE_GUARD_FIXTURE_FILE              = var.fixture_file
        SURGE_GUARD_RAISE_ON_PERSISTENT_ERROR = tostring(var.raise_on_persistent_error)
        SURGE_GUARD_LOG_LEVEL                 = var.log_level
      },
      var.pqc_tls_enabled ? { OPENSSL_CONF = var.pqc_tls_openssl_conf_path } : {},
    )
  }

  depends_on = [
    aws_cloudwatch_log_group.poller,
    aws_iam_role_policy_attachment.poller,
  ]

  tags = merge(local.common_tags, { Name = local.poller_name })
}

resource "aws_lambda_function_event_invoke_config" "poller" {
  function_name = aws_lambda_function.poller.function_name

  # Scheduled evaluations are idempotent per window but must never be retried
  # blindly: a duplicate run could re-trigger a readiness action. Failures go
  # to the DLQ immediately instead.
  maximum_retry_attempts       = 0
  maximum_event_age_in_seconds = 60
}

# ---------------------------------------------------------------------------
# Schedule
# ---------------------------------------------------------------------------

resource "aws_cloudwatch_event_rule" "schedule" {
  name                = "${local.name_base}-surge-schedule"
  description         = "Drives the ${local.name_base} surge readiness evaluation"
  schedule_expression = var.schedule_expression
  state               = var.schedule_enabled ? "ENABLED" : "DISABLED"

  tags = merge(local.common_tags, { Name = "${local.name_base}-surge-schedule" })
}

resource "aws_cloudwatch_event_target" "poller" {
  rule      = aws_cloudwatch_event_rule.schedule.name
  target_id = "surge-guard-poller"
  arn       = aws_lambda_function.poller.arn

  input = jsonencode({
    source      = "aws.events"
    trigger     = "schedule"
    policy_name = "default"
  })

  retry_policy {
    maximum_event_age_in_seconds = 60
    maximum_retry_attempts       = 0
  }

  dead_letter_config {
    arn = aws_sqs_queue.dlq.arn
  }
}

resource "aws_lambda_permission" "schedule" {
  statement_id   = "AllowExecutionFromEventBridgeSchedule"
  action         = "lambda:InvokeFunction"
  function_name  = aws_lambda_function.poller.function_name
  principal      = "events.amazonaws.com"
  source_arn     = aws_cloudwatch_event_rule.schedule.arn
  source_account = local.account_id
}
