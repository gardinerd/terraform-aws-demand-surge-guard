# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
#
# TC-03, TC-04 and TC-05: planned resource attributes under a mocked AWS
# provider. No credentials, no API calls, no spend.
#
#   terraform init -backend=false
#   terraform test
#
# Assertions deliberately target configured attributes and variable-derived
# outputs. Attributes the provider computes (ARNs, ids) are unknown during a
# mocked plan, so asserting on them would prove nothing about the
# configuration.

mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = {
      account_id = "123456789012"
    }
  }

  mock_data "aws_partition" {
    defaults = {
      partition = "aws"
    }
  }

  mock_data "aws_region" {
    defaults = {
      region = "ca-central-1"
    }
  }

  # A known ARN for the module-managed CMK, so that assertions can compare a
  # resource's key against it during the plan rather than only after apply.
  override_resource {
    target          = aws_kms_key.this
    override_during = plan
    values = {
      arn = "arn:aws:kms:ca-central-1:123456789012:key/11111111-2222-3333-4444-555555555555"
    }
  }

  # Likewise for the post-quantum TLS layer, so the worker's layer list can be
  # asserted during the plan.
  override_resource {
    target          = aws_lambda_layer_version.pqc_tls
    override_during = plan
    values = {
      arn = "arn:aws:lambda:ca-central-1:123456789012:layer:surge-guard-test-pqc-tls:1"
    }
  }

  # The ARNs that appear inside the rendered IAM policies. Without known ARNs
  # the policy document is unknown during the plan, and the assertions on it
  # could not run at all.
  override_resource {
    target          = aws_s3_bucket.audit
    override_during = plan
    values = {
      arn = "arn:aws:s3:::surge-guard-test-audit-123456789012"
    }
  }

  override_resource {
    target          = aws_cloudwatch_log_group.poller
    override_during = plan
    values = {
      arn = "arn:aws:logs:ca-central-1:123456789012:log-group:/aws/lambda/surge-guard-test-poller"
    }
  }

  override_resource {
    target          = aws_sqs_queue.dlq
    override_during = plan
    values = {
      arn = "arn:aws:sqs:ca-central-1:123456789012:surge-guard-test-poller-dlq"
    }
  }

  override_resource {
    target          = aws_sns_topic.alerts
    override_during = plan
    values = {
      arn = "arn:aws:sns:ca-central-1:123456789012:surge-guard-test-alerts"
    }
  }

  override_resource {
    target          = aws_ssm_parameter.config
    override_during = plan
    values = {
      arn = "arn:aws:ssm:ca-central-1:123456789012:parameter/surge-guard/test/surge-guard/config"
    }
  }

  override_resource {
    target          = module.surge_policy.aws_ssm_parameter.readiness
    override_during = plan
    values = {
      arn = "arn:aws:ssm:ca-central-1:123456789012:parameter/surge-guard/test/surge-guard/default/readiness-setpoint"
    }
  }
}

mock_provider "archive" {}

variables {
  name_prefix          = "surge-guard"
  environment          = "test"
  vertical             = "insurtech"
  adapter_mode         = "FIXTURE_REPLAY"
  min_capacity         = 3
  max_capacity_ceiling = 18
  cooldown_minutes     = 30
  audit_retention_days = 400

  tags = {
    Owner              = "platform-engineering"
    CostCenter         = "cc-4821"
    DataClassification = "internal"
  }

  watchlist = [
    {
      name            = "cat_hail_flood"
      keywords        = ["hail damage claim", "flood damage claim"]
      geo             = "CA-ON"
      window          = "now_7d"
      baseline_index  = 34
      spike_threshold = 70
    }
  ]
}

# --- TC-03: audit trail immutability and encryption --------------------------

run "audit_bucket_is_versioned_locked_and_encrypted" {
  command = plan

  assert {
    condition     = aws_s3_bucket.audit.bucket == "surge-guard-test-audit-123456789012"
    error_message = "The audit bucket name must be derived deterministically from the prefix, environment and account id."
  }

  assert {
    condition     = aws_s3_bucket.audit.object_lock_enabled == true
    error_message = "Object Lock must be enabled at bucket creation; it cannot be turned on afterwards."
  }

  assert {
    condition     = tolist(aws_s3_bucket_versioning.audit.versioning_configuration)[0].status == "Enabled"
    error_message = "Versioning must be enabled: Object Lock depends on it."
  }

  assert {
    condition     = tolist(tolist(aws_s3_bucket_object_lock_configuration.audit.rule)[0].default_retention)[0].days == 400
    error_message = "The default Object Lock retention must match audit_retention_days."
  }

  assert {
    condition     = tolist(tolist(aws_s3_bucket_object_lock_configuration.audit.rule)[0].default_retention)[0].mode == "GOVERNANCE"
    error_message = "The default Object Lock mode must match audit_object_lock_mode."
  }

  assert {
    condition     = tolist(tolist(aws_s3_bucket_server_side_encryption_configuration.audit.rule)[0].apply_server_side_encryption_by_default)[0].sse_algorithm == "aws:kms"
    error_message = "Audit objects must be encrypted with a KMS key, not SSE-S3."
  }

  assert {
    condition = alltrue([
      aws_s3_bucket_public_access_block.audit.block_public_acls,
      aws_s3_bucket_public_access_block.audit.block_public_policy,
      aws_s3_bucket_public_access_block.audit.ignore_public_acls,
      aws_s3_bucket_public_access_block.audit.restrict_public_buckets,
    ])
    error_message = "All four S3 Block Public Access controls must be enabled on the audit bucket."
  }

  assert {
    condition     = tolist(aws_s3_bucket_ownership_controls.audit.rule)[0].object_ownership == "BucketOwnerEnforced"
    error_message = "ACLs must be disabled on the audit bucket."
  }

  assert {
    condition     = aws_s3_bucket.audit.force_destroy == false
    error_message = "force_destroy must default to false so a destroy cannot discard retained audit evidence."
  }

  assert {
    condition     = tolist(tolist(aws_s3_bucket_lifecycle_configuration.audit.rule)[0].noncurrent_version_expiration)[0].noncurrent_days == 401
    error_message = "Non-current versions must only be reaped after their Object Lock retention has elapsed."
  }

  assert {
    condition     = length(aws_s3_bucket_logging.audit) == 0
    error_message = "Server access logging must stay off until a target bucket is supplied."
  }

  assert {
    condition     = output.audit_object_lock_posture.retention_days == 400 && output.audit_object_lock_posture.mode == "GOVERNANCE"
    error_message = "The exported Object Lock posture must reflect the effective configuration."
  }
}

run "compliance_mode_retention_is_honoured" {
  command = plan

  variables {
    audit_object_lock_mode               = "COMPLIANCE"
    audit_retention_days                 = 2557
    enable_object_lock_tamper_protection = true
    audit_admin_principal_arns           = ["arn:aws:iam::123456789012:role/platform-break-glass"]
  }

  assert {
    condition     = tolist(tolist(aws_s3_bucket_object_lock_configuration.audit.rule)[0].default_retention)[0].mode == "COMPLIANCE"
    error_message = "COMPLIANCE mode must be passed through to the bucket configuration."
  }

  assert {
    condition     = tolist(tolist(aws_s3_bucket_object_lock_configuration.audit.rule)[0].default_retention)[0].days == 2557
    error_message = "A seven-year retention must be passed through unchanged."
  }
}

# --- TC-03: encryption keys and queues ---------------------------------------

run "module_managed_cmk_has_rotation_enabled" {
  command = plan

  assert {
    condition     = length(aws_kms_key.this) == 1
    error_message = "A CMK must be created when the caller does not bring one."
  }

  assert {
    condition     = aws_kms_key.this[0].enable_key_rotation == true
    error_message = "Automatic key rotation must be enabled on the module-managed CMK."
  }

  assert {
    condition     = aws_kms_key.this[0].deletion_window_in_days == 30
    error_message = "The default CMK deletion window must give operators time to recover."
  }

  assert {
    condition     = length(aws_kms_alias.this) == 1
    error_message = "A human-readable alias must accompany the module-managed CMK."
  }

  assert {
    condition     = output.kms_key_is_module_managed == true
    error_message = "The module must report that it owns the key."
  }

  assert {
    condition     = aws_sqs_queue.dlq.kms_master_key_id == output.kms_key_arn
    error_message = "The DLQ must use the customer managed key. A queue uses either a KMS key or SQS-managed encryption, never both."
  }

  assert {
    condition     = aws_sqs_queue.dlq.kms_data_key_reuse_period_seconds == 300
    error_message = "The DLQ must reuse data keys to bound the number of KMS calls it makes."
  }

  assert {
    condition     = aws_sqs_queue.dlq.message_retention_seconds == 1209600
    error_message = "Failed evaluations must be retained for 14 days by default so they can be triaged."
  }
}

run "bring_your_own_key_is_used_everywhere" {
  command = plan

  variables {
    kms_key_arn = "arn:aws:kms:ca-central-1:123456789012:key/11111111-2222-3333-4444-555555555555"
  }

  assert {
    condition     = length(aws_kms_key.this) == 0
    error_message = "No CMK may be created when the caller brings one."
  }

  assert {
    condition     = output.kms_key_arn == var.kms_key_arn
    error_message = "The supplied key must be the effective key."
  }

  assert {
    condition     = aws_sqs_queue.dlq.kms_master_key_id == var.kms_key_arn
    error_message = "The DLQ must be encrypted with the supplied key."
  }

  assert {
    condition     = aws_sns_topic.alerts.kms_master_key_id == var.kms_key_arn
    error_message = "The alert topic must be encrypted with the supplied key."
  }

  assert {
    condition     = aws_cloudwatch_log_group.poller.kms_key_id == var.kms_key_arn
    error_message = "The poller log group must be encrypted with the supplied key."
  }

  assert {
    condition     = aws_ssm_parameter.config.key_id == var.kms_key_arn
    error_message = "The resolved configuration parameter must be encrypted with the supplied key."
  }

  assert {
    condition     = output.kms_key_is_module_managed == false
    error_message = "The module must report that the key is caller-owned."
  }
}

# --- TC-03: IAM hygiene ------------------------------------------------------

run "poller_policy_avoids_wildcard_actions_and_account_wide_grants" {
  command = plan

  assert {
    condition     = length([for action in output.poller_iam_policy_actions : action if action == "*" || endswith(action, ":*")]) == 0
    error_message = "The poller policy must not grant wildcard actions."
  }

  assert {
    condition     = length(output.poller_iam_account_scoped_statements) == 0
    error_message = "By default every statement in the poller policy must be scoped to explicit resource ARNs."
  }

  # The assertions above read the author's own annotation. These read the
  # rendered policy, so a statement that acquires a wildcard resource without
  # being annotated as account-scoped is caught.
  assert {
    condition = length([
      for statement in jsondecode(aws_iam_policy.poller.policy).Statement : statement
      if contains(flatten(statement.Action), "*")
    ]) == 0
    error_message = "No statement in the rendered poller policy may grant a wildcard action."
  }

  assert {
    condition = length([
      for statement in jsondecode(aws_iam_policy.poller.policy).Statement : statement
      if contains(flatten(statement.Resource), "*") && !contains(output.poller_iam_account_scoped_statements, statement.Sid)
    ]) == 0
    error_message = "No statement in the rendered poller policy may name a wildcard resource unless it is a published account-scoped statement."
  }

  assert {
    condition = length([
      for statement in module.surge_policy.iam_policy.Statement : statement
      if contains(flatten(statement.Resource), "*") && statement.Sid != "ReadRegisteredScalableTargets"
    ]) == 0
    error_message = "The readiness policy may only name a wildcard resource for the account-scoped Auto Scaling describe call."
  }

  assert {
    condition     = length([for action in output.surge_policy_iam_policy_actions : action if action == "*" || endswith(action, ":*")]) == 0
    error_message = "The readiness policy must not grant wildcard actions."
  }

  assert {
    condition     = contains(output.poller_iam_policy_actions, "s3:PutObject") && !contains(output.poller_iam_policy_actions, "s3:DeleteObject")
    error_message = "The poller must be able to append audit records and must never be able to delete them."
  }

  assert {
    condition     = !contains(output.poller_iam_policy_actions, "s3:PutObjectRetention") && !contains(output.poller_iam_policy_actions, "s3:BypassGovernanceRetention")
    error_message = "The poller must not be able to alter or bypass Object Lock retention."
  }

  assert {
    condition     = !contains(output.poller_iam_policy_actions, "cloudwatch:PutMetricData")
    error_message = "Decision metrics come from log metric filters; the worker must not need PutMetricData."
  }

  assert {
    condition     = contains(output.surge_policy_iam_policy_actions, "ssm:PutParameter")
    error_message = "The readiness policy must allow the bounded setpoint to be written."
  }

  assert {
    condition     = aws_iam_role.poller.name == "surge-guard-test-poller"
    error_message = "The execution role name must be derived from the prefix and environment."
  }

  assert {
    condition     = aws_iam_role.poller.permissions_boundary == null
    error_message = "No permission boundary must be attached unless one is supplied."
  }
}

run "optional_grants_are_opt_in_only" {
  command = plan

  variables {
    enable_xray_tracing     = true
    signal_secret_arn       = "arn:aws:secretsmanager:ca-central-1:123456789012:secret:surge/trends-AbCdEf"
    permission_boundary_arn = "arn:aws:iam::123456789012:policy/enterprise-boundary"
    adapter_mode            = "OFFICIAL_API"
    signal_endpoint         = "https://trends.example.com/v1/index"
  }

  assert {
    condition     = contains(output.poller_iam_policy_actions, "secretsmanager:GetSecretValue")
    error_message = "The credential grant must appear only when a secret is configured."
  }

  assert {
    condition     = output.poller_iam_account_scoped_statements == ["PublishTraceSegments"]
    error_message = "X-Ray must be the only account-scoped statement, and only when tracing is enabled."
  }

  assert {
    condition     = aws_iam_role.poller.permissions_boundary == var.permission_boundary_arn
    error_message = "A supplied permission boundary must be attached to the execution role."
  }

  assert {
    condition     = tolist(aws_lambda_function.poller.tracing_config)[0].mode == "Active"
    error_message = "Active tracing must follow enable_xray_tracing."
  }

  assert {
    condition     = tolist(aws_lambda_function.poller.environment)[0].variables["SURGE_GUARD_ADAPTER_MODE"] == "OFFICIAL_API"
    error_message = "The adapter mode must be passed to the worker."
  }

  assert {
    condition     = tolist(aws_lambda_function.poller.environment)[0].variables["SURGE_GUARD_SIGNAL_ENDPOINT"] == "https://trends.example.com/v1/index"
    error_message = "The signal endpoint must be passed to the worker."
  }
}

# --- TC-04: approval gate toggle ---------------------------------------------

run "approval_gate_on_is_reflected_in_the_runtime_contract" {
  command = plan

  variables {
    require_manual_approval = true
  }

  assert {
    condition     = tolist(aws_lambda_function.poller.environment)[0].variables["SURGE_GUARD_REQUIRE_MANUAL_APPROVAL"] == "true"
    error_message = "The approval gate must be passed to the worker as true."
  }

  assert {
    condition     = output.surge_policy.require_manual_approval == true
    error_message = "The resolved policy must record that approval is required."
  }

  assert {
    condition     = output.guardrail_defaults.require_manual_approval == true
    error_message = "The exported guardrail summary must record that approval is required."
  }
}

run "approval_gate_off_changes_only_the_approval_mode" {
  command = plan

  variables {
    require_manual_approval = false
  }

  assert {
    condition     = tolist(aws_lambda_function.poller.environment)[0].variables["SURGE_GUARD_REQUIRE_MANUAL_APPROVAL"] == "false"
    error_message = "The approval gate must be passed to the worker as false."
  }

  assert {
    condition     = output.surge_policy.require_manual_approval == false
    error_message = "The resolved policy must record automated mode."
  }

  assert {
    condition     = tolist(aws_lambda_function.poller.environment)[0].variables["SURGE_GUARD_MAX_CAPACITY_CEILING"] == "18"
    error_message = "Turning the approval gate off must not change the capacity ceiling."
  }

  assert {
    condition     = output.surge_policy.max_capacity_ceiling == 18
    error_message = "Turning the approval gate off must not change the resolved ceiling."
  }

  assert {
    condition     = output.surge_policy.cooldown_minutes == 30
    error_message = "Turning the approval gate off must not change the cooldown."
  }
}

# --- Worker runtime and schedule ---------------------------------------------

run "worker_runtime_is_pinned_and_serialised" {
  command = plan

  assert {
    condition     = aws_lambda_function.poller.handler == "surge_guard.handler.lambda_handler"
    error_message = "The handler must point at the packaged worker entry point."
  }

  assert {
    condition     = aws_lambda_function.poller.reserved_concurrent_executions == 1
    error_message = "Evaluations must be serialised by default so two runs cannot race on one setpoint."
  }

  assert {
    condition     = one(aws_lambda_function.poller.architectures) == "arm64"
    error_message = "The worker must default to arm64."
  }

  assert {
    condition     = aws_lambda_function.poller.timeout == 60
    error_message = "The worker timeout must stay well below the schedule interval."
  }

  assert {
    condition     = tolist(aws_lambda_function.poller.logging_config)[0].log_group == "/aws/lambda/surge-guard-test-poller"
    error_message = "The worker must log to the module's encrypted log group."
  }

  assert {
    condition     = aws_lambda_function_event_invoke_config.poller.maximum_retry_attempts == 0
    error_message = "A failed scheduled evaluation must go to the DLQ rather than being retried blindly."
  }

  assert {
    condition     = aws_cloudwatch_event_rule.schedule.schedule_expression == "rate(15 minutes)"
    error_message = "The default schedule must be every 15 minutes."
  }

  assert {
    condition     = aws_cloudwatch_event_rule.schedule.state == "ENABLED"
    error_message = "The schedule must be enabled by default."
  }

  assert {
    condition     = aws_ssm_parameter.config.type == "SecureString"
    error_message = "The resolved configuration must be stored encrypted."
  }

  assert {
    condition     = aws_cloudwatch_log_group.poller.retention_in_days == 90
    error_message = "Log retention must be set explicitly rather than left to never expire."
  }

  assert {
    condition     = output.config_parameter_name == "/surge-guard/test/surge-guard/config"
    error_message = "The configuration parameter path must be namespaced by prefix and environment."
  }

  assert {
    condition     = output.readiness_parameter_name == "/surge-guard/test/surge-guard/default/readiness-setpoint"
    error_message = "The readiness setpoint path must be namespaced by prefix, environment and policy."
  }
}

run "post_quantum_tls_is_enabled_by_default" {
  command = plan

  assert {
    condition     = length(aws_lambda_layer_version.pqc_tls) == 1
    error_message = "The module must publish a post-quantum TLS layer by default."
  }

  assert {
    condition     = aws_lambda_layer_version.pqc_tls[0].layer_name == "surge-guard-test-pqc-tls"
    error_message = "The layer must be named after the module's name prefix and environment."
  }

  assert {
    condition     = tolist(aws_lambda_layer_version.pqc_tls[0].compatible_runtimes)[0] == "python3.13"
    error_message = "The layer must declare the runtime the worker actually uses."
  }

  assert {
    condition     = length(aws_lambda_function.poller.layers) == 1
    error_message = "The worker must carry the post-quantum TLS layer."
  }

  assert {
    condition     = tolist(aws_lambda_function.poller.environment)[0].variables["OPENSSL_CONF"] == "/opt/openssl.cnf"
    error_message = "The worker must point OpenSSL at the configuration inside the layer."
  }

  assert {
    condition     = output.pqc_tls_layer_arn != null
    error_message = "The layer ARN must be published for review and for cross-account wiring."
  }
}

run "post_quantum_tls_can_be_disabled" {
  command = plan

  variables {
    pqc_tls_enabled = false
  }

  assert {
    condition     = length(aws_lambda_layer_version.pqc_tls) == 0
    error_message = "Disabling post-quantum TLS must not publish a layer."
  }

  assert {
    condition     = length(aws_lambda_function.poller.layers) == 0
    error_message = "Disabling post-quantum TLS must leave the worker without a layer."
  }

  assert {
    condition     = !contains(keys(tolist(aws_lambda_function.poller.environment)[0].variables), "OPENSSL_CONF")
    error_message = "Disabling post-quantum TLS must not point OpenSSL at a configuration that is not there."
  }

  assert {
    condition     = output.pqc_tls_layer_arn == null
    error_message = "A disabled layer must not be published as an output."
  }
}

run "a_supplied_layer_replaces_the_managed_one" {
  command = plan

  variables {
    pqc_tls_layer_arn = "arn:aws:lambda:ca-central-1:999999999999:layer:org-pqc-tls:7"
  }

  assert {
    condition     = length(aws_lambda_layer_version.pqc_tls) == 0
    error_message = "A caller-supplied layer must replace the managed one rather than sit beside it."
  }

  assert {
    condition     = tolist(aws_lambda_function.poller.layers)[0] == "arn:aws:lambda:ca-central-1:999999999999:layer:org-pqc-tls:7"
    error_message = "The worker must carry the layer the caller supplied."
  }

  assert {
    condition     = contains(output.poller_iam_policy_actions, "lambda:GetLayerVersion")
    error_message = "A layer published in another account needs an explicit read grant on the execution role."
  }
}

run "the_approval_path_is_off_until_a_secret_is_supplied" {
  command = plan

  assert {
    condition     = !contains(output.poller_iam_policy_actions, "secretsmanager:GetSecretValue")
    error_message = "No secret may be readable until one is configured."
  }

  assert {
    condition     = tolist(aws_lambda_function.poller.environment)[0].variables["SURGE_GUARD_APPROVAL_SECRET_ARN"] == ""
    error_message = "The worker must not be pointed at an approval secret that does not exist."
  }
}

run "a_supplied_approval_secret_enables_the_approval_path" {
  command = plan

  variables {
    approval_secret_arn = "arn:aws:secretsmanager:ca-central-1:123456789012:secret:surge-guard-approval"
  }

  assert {
    condition     = contains(output.poller_iam_policy_actions, "secretsmanager:GetSecretValue")
    error_message = "The worker must be able to read the approval secret it was given."
  }

  assert {
    condition     = tolist(aws_lambda_function.poller.environment)[0].variables["SURGE_GUARD_APPROVAL_SECRET_ARN"] == "arn:aws:secretsmanager:ca-central-1:123456789012:secret:surge-guard-approval"
    error_message = "The worker must be pointed at the approval secret it was given."
  }

  assert {
    condition = length([
      for statement in jsondecode(aws_iam_policy.poller.policy).Statement : statement
      if statement.Sid == "ReadApprovalCredential"
    ]) == 1
    error_message = "The approval secret must be granted for exactly one secret, not for a wildcard."
  }

  assert {
    condition = length([
      for statement in jsondecode(aws_iam_policy.poller.policy).Statement : statement
      if statement.Sid == "ReadApprovalCredential"
      && length([for resource in statement.Resource : resource if resource != "arn:aws:secretsmanager:ca-central-1:123456789012:secret:surge-guard-approval"]) > 0
    ]) == 0
    error_message = "The approval secret grant must name that secret and nothing else."
  }

  assert {
    condition = length([
      for statement in jsondecode(aws_iam_policy.poller.policy).Statement : statement
      if statement.Sid == "ReadOwnAuditRecords"
    ]) == 1
    error_message = "The worker must be able to read back the sealed record behind a pending approval."
  }
}

run "no_rendered_statement_carries_a_null_resource" {
  command = plan

  variables {
    signal_secret_arn   = "arn:aws:secretsmanager:ca-central-1:123456789012:secret:surge-guard-signal"
    approval_secret_arn = "arn:aws:secretsmanager:ca-central-1:123456789012:secret:surge-guard-approval"
    enable_xray_tracing = true
  }

  assert {
    condition = length([
      for statement in jsondecode(aws_iam_policy.poller.policy).Statement : statement
      if length([for resource in statement.Resource : resource if resource == null]) > 0
    ]) == 0
    error_message = "A null resource renders as an invalid IAM policy. Every statement must name a resource."
  }
}

run "the_guard_toggle_reaches_the_contract" {
  command = plan

  variables {
    guard_enabled           = true
    require_manual_approval = false
    readiness_target = {
      service_namespace  = "ecs"
      resource_id        = "service/claims-cluster"
      scalable_dimension = "ecs:service:DesiredCount"
    }
  }

  assert {
    condition     = output.surge_policy.guard_enabled == true
    error_message = "The guard mode must reach the resolved policy document the worker reads."
  }

  assert {
    condition     = tolist(aws_lambda_function.poller.environment)[0].variables["SURGE_GUARD_GUARD_ENABLED"] == "true"
    error_message = "The guard mode must reach the worker's environment, where the consistency check compares it against the policy."
  }
}

run "guard_mode_is_off_by_default" {
  command = plan

  assert {
    condition     = output.surge_policy.guard_enabled == false
    error_message = "Guard mode must be off by default, so an existing deployment changes nothing."
  }

  assert {
    condition     = tolist(aws_lambda_function.poller.environment)[0].variables["SURGE_GUARD_GUARD_ENABLED"] == "false"
    error_message = "The worker must be told that guard mode is off."
  }
}

run "guard_mode_adds_no_wildcard_resources" {
  command = plan

  variables {
    guard_enabled           = true
    require_manual_approval = false
    readiness_target = {
      service_namespace  = "ecs"
      resource_id        = "service/claims-cluster"
      scalable_dimension = "ecs:service:DesiredCount"
    }
  }

  assert {
    condition = length([
      for statement in jsondecode(aws_iam_policy.poller.policy).Statement : statement
      if length([for resource in statement.Resource : resource if resource == "*"]) > 0
      && !contains(output.poller_iam_account_scoped_statements, statement.Sid)
    ]) == 0
    error_message = "Guard mode must not widen the account-scoped surface of the execution role."
  }
}

run "a_disabled_schedule_still_provisions_the_control_plane" {
  command = plan

  variables {
    schedule_enabled = false
  }

  assert {
    condition     = aws_cloudwatch_event_rule.schedule.state == "DISABLED"
    error_message = "schedule_enabled = false must disable the rule without removing it."
  }
}

# --- Guardrail alarms and budget ---------------------------------------------

run "operational_alarms_watch_the_invariants_that_matter" {
  command = plan

  assert {
    condition     = aws_cloudwatch_metric_alarm.dlq_not_empty.threshold == 1
    error_message = "A single dead-lettered evaluation must raise an alarm."
  }

  assert {
    condition     = aws_cloudwatch_metric_alarm.dlq_not_empty.treat_missing_data == "notBreaching"
    error_message = "Quiet periods must not be treated as alarm conditions."
  }

  assert {
    condition     = aws_cloudwatch_metric_alarm.circuit_breaker_open.evaluation_periods == 1
    error_message = "An open circuit breaker must alarm on the first datapoint."
  }

  assert {
    condition     = aws_cloudwatch_metric_alarm.decision_errors.namespace == output.metric_namespace
    error_message = "Decision alarms must read the module's own metric namespace."
  }

  assert {
    condition     = aws_cloudwatch_log_metric_filter.ceiling_clamped.pattern == "{ $.log_type = \"surge_decision\" && $.clamped IS TRUE }"
    error_message = "The clamp metric filter must match the field names the worker emits."
  }

  assert {
    condition     = aws_cloudwatch_log_metric_filter.decision_error.log_group_name == aws_cloudwatch_log_group.poller.name
    error_message = "Metric filters must be attached to the poller log group."
  }

  assert {
    condition     = length(aws_budgets_budget.surge_guard) == 0
    error_message = "No budget may be created unless a limit is supplied."
  }

  # The published alarm list has to keep up with the alarms the module
  # actually creates, or a subscriber is left with an incomplete picture.
  assert {
    condition     = length(output.alarm_arns) == 8
    error_message = "Every alarm the module creates must be published in output.alarm_arns."
  }
}

run "a_supplied_budget_limit_creates_a_tag_scoped_budget" {
  command = plan

  variables {
    monthly_budget_limit_usd = 25
  }

  assert {
    condition     = length(aws_budgets_budget.surge_guard) == 1
    error_message = "A budget must be created when a limit is supplied."
  }

  assert {
    condition     = aws_budgets_budget.surge_guard[0].limit_amount == "25"
    error_message = "The budget limit must be passed through unchanged."
  }

  assert {
    condition     = contains(tolist(tolist(aws_budgets_budget.surge_guard[0].cost_filter)[0].values), "user:CostCenter$cc-4821")
    error_message = "The budget must be scoped to the module's cost allocation tag."
  }
}

# --- TC-05: vertical reference presets ---------------------------------------

run "insurtech_cat_claims_preset_plans_cleanly" {
  command = plan

  variables {
    name_prefix              = "cat-claims"
    environment              = "staging"
    vertical                 = "insurtech"
    schedule_expression      = "rate(15 minutes)"
    min_capacity             = 3
    max_capacity_ceiling     = 18
    cooldown_minutes         = 45
    surge_delta_ratio        = 1.6
    hysteresis_release_ratio = 0.75
    require_manual_approval  = true
    audit_retention_days     = 2557
    audit_object_lock_mode   = "COMPLIANCE"
    fixture_file             = "fixtures/insurtech_cat_hail_spike.json"

    tags = {
      Owner              = "claims-platform"
      CostCenter         = "cc-insurtech-01"
      DataClassification = "internal"
      Workload           = "cat-claims-surge-readiness"
    }

    watchlist = [
      {
        name            = "cat_hail_flood"
        keywords        = ["hail damage claim", "flood damage claim", "roof damage insurance"]
        geo             = "CA-ON"
        window          = "now_7d"
        baseline_index  = 34
        spike_threshold = 70
      },
      {
        name            = "claim_filing_intent"
        keywords        = ["how to file a claim", "insurance adjuster wait"]
        geo             = "CA-ON"
        window          = "now_7d"
        baseline_index  = 28
        spike_threshold = 65
      }
    ]
  }

  assert {
    condition     = length(output.surge_policy.watchlist) == 2
    error_message = "The insurtech preset must bind both catastrophe watchlist entries."
  }

  assert {
    condition     = output.surge_policy.vertical == "insurtech"
    error_message = "The vertical must reach the resolved policy and therefore every audit record."
  }

  assert {
    condition     = output.surge_policy.require_manual_approval == true
    error_message = "The insurtech preset must keep a human in the loop."
  }

  assert {
    condition     = output.surge_policy.watchlist[0].release_threshold == 52.5
    error_message = "The insurtech preset must apply its own hysteresis ratio (70 * 0.75)."
  }

  assert {
    condition     = output.audit_object_lock_posture.mode == "COMPLIANCE" && output.audit_object_lock_posture.retention_days == 2557
    error_message = "The insurtech preset must retain audit evidence for seven years in COMPLIANCE mode."
  }

  assert {
    condition     = aws_s3_bucket.audit.bucket == "cat-claims-staging-audit-123456789012"
    error_message = "Resource names must follow the preset's prefix and environment."
  }
}

run "fintech_payment_surge_preset_plans_cleanly" {
  command = plan

  variables {
    name_prefix              = "pay-surge"
    environment              = "prod"
    vertical                 = "fintech"
    adapter_mode             = "WEBHOOK_RELAY"
    signal_endpoint          = "https://relay.internal.example.com/trends"
    signal_secret_arn        = "arn:aws:secretsmanager:us-east-1:123456789012:secret:surge/relay-hmac-AbCdEf"
    schedule_expression      = "rate(5 minutes)"
    min_capacity             = 4
    max_capacity_ceiling     = 24
    cooldown_minutes         = 20
    surge_delta_ratio        = 1.5
    require_manual_approval  = false
    audit_object_lock_mode   = "COMPLIANCE"
    audit_retention_days     = 2557
    monthly_budget_limit_usd = 75

    readiness_target = {
      service_namespace  = "ecs"
      resource_id        = "service/payments/support-api"
      scalable_dimension = "ecs:service:DesiredCount"
    }

    tags = {
      Owner              = "payments-platform"
      CostCenter         = "cc-fintech-07"
      DataClassification = "confidential"
      Workload           = "payment-surge-readiness"
    }

    watchlist = [
      {
        name            = "payment_delay_intent"
        keywords        = ["transfer not arrived", "payment pending", "wire delayed"]
        geo             = "US"
        window          = "now_1d"
        baseline_index  = 40
        spike_threshold = 75
      },
      {
        name              = "rate_volatility_intent"
        keywords          = ["interest rate change", "mortgage rate today"]
        geo               = "US"
        window            = "now_1d"
        baseline_index    = 45
        spike_threshold   = 80
        surge_delta_ratio = 1.8
      }
    ]
  }

  assert {
    condition     = output.surge_policy.require_manual_approval == false
    error_message = "The fintech preset runs in bounded automated mode."
  }

  assert {
    condition     = output.surge_policy.max_capacity_ceiling == 24
    error_message = "Automated mode must still be bounded by an explicit ceiling."
  }

  assert {
    condition     = output.surge_policy.watchlist[1].surge_delta_ratio == 1.8
    error_message = "A per-entry surge ratio must override the policy default."
  }

  assert {
    condition     = output.surge_policy.readiness_target.service_namespace == "ecs"
    error_message = "The readiness target must reach the resolved policy."
  }

  assert {
    condition     = contains(output.surge_policy_iam_policy_actions, "application-autoscaling:RegisterScalableTarget")
    error_message = "A configured readiness target must come with the scoped permission to raise its minimum."
  }

  assert {
    condition     = contains(output.poller_iam_policy_actions, "secretsmanager:GetSecretValue")
    error_message = "The relay HMAC secret must be readable at runtime, not baked into configuration."
  }

  assert {
    condition     = tolist(aws_lambda_function.poller.environment)[0].variables["SURGE_GUARD_ADAPTER_MODE"] == "WEBHOOK_RELAY"
    error_message = "The relay adapter mode must reach the worker."
  }

  assert {
    condition     = length(aws_budgets_budget.surge_guard) == 1
    error_message = "The fintech preset must create its cost guardrail."
  }
}
