# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
#
# TC-02 and the rest of the input contract: every guardrail that must not be
# weakened by accident is rejected here at plan time, with no AWS credentials
# and no API calls.
#
#   terraform init -backend=false
#   terraform test
#
# Each `expect_failures` entry names the variable whose `validation` block is
# expected to fail. A run that fails for any other reason is a test failure,
# which is what keeps these assertions honest.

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

# --- Positive control --------------------------------------------------------

run "accepts_a_valid_bounded_configuration" {
  command = plan

  assert {
    condition     = output.guardrail_defaults.max_capacity_ceiling == 18
    error_message = "The ceiling reported in guardrail_defaults must match the input."
  }

  assert {
    condition     = output.guardrail_defaults.require_manual_approval == true
    error_message = "require_manual_approval must default to true: the safe default is to ask a human."
  }

  assert {
    condition     = output.surge_policy.watchlist[0].release_threshold == 56
    error_message = "The hysteresis release threshold must be spike_threshold * hysteresis_release_ratio (70 * 0.8)."
  }

  assert {
    condition     = output.surge_policy.watchlist[0].surge_delta_ratio == 1.5
    error_message = "A watchlist entry without its own ratio must inherit the module default."
  }
}

# --- TC-02: capacity ceiling and cooldown ------------------------------------

run "rejects_a_ceiling_below_the_floor" {
  command = plan

  variables {
    min_capacity         = 10
    max_capacity_ceiling = 4
  }

  expect_failures = [var.max_capacity_ceiling]
}

run "rejects_a_zero_ceiling" {
  command = plan

  variables {
    min_capacity         = 0
    max_capacity_ceiling = 0
  }

  expect_failures = [var.max_capacity_ceiling]
}

run "rejects_a_negative_cooldown" {
  command = plan

  variables {
    cooldown_minutes = -5
  }

  expect_failures = [var.cooldown_minutes]
}

run "rejects_a_cooldown_beyond_a_day" {
  command = plan

  variables {
    cooldown_minutes = 2000
  }

  expect_failures = [var.cooldown_minutes]
}

run "rejects_a_fractional_capacity" {
  command = plan

  variables {
    min_capacity = 2.5
  }

  expect_failures = [var.min_capacity]
}

run "rejects_a_negative_capacity_floor" {
  command = plan

  variables {
    min_capacity = -1
  }

  expect_failures = [var.min_capacity]
}

run "rejects_a_flat_surge_ratio" {
  command = plan

  variables {
    surge_delta_ratio = 1.0
  }

  expect_failures = [var.surge_delta_ratio]
}

run "rejects_a_hysteresis_ratio_above_one" {
  command = plan

  variables {
    hysteresis_release_ratio = 1.2
  }

  expect_failures = [var.hysteresis_release_ratio]
}

run "rejects_an_excessive_retry_budget" {
  command = plan

  variables {
    max_retries = 25
  }

  expect_failures = [var.max_retries]
}

run "rejects_a_zero_circuit_breaker_threshold" {
  command = plan

  variables {
    circuit_breaker_threshold = 0
  }

  expect_failures = [var.circuit_breaker_threshold]
}

# --- TC-02: adapter contract -------------------------------------------------

run "rejects_an_unknown_adapter_mode" {
  command = plan

  variables {
    adapter_mode    = "CARRIER_PIGEON"
    signal_endpoint = "https://trends.example.com/v1/index"
  }

  expect_failures = [var.adapter_mode]
}

run "rejects_a_network_adapter_without_an_endpoint" {
  command = plan

  variables {
    adapter_mode    = "OFFICIAL_API"
    signal_endpoint = null
  }

  expect_failures = [var.signal_endpoint]
}

run "rejects_a_plaintext_signal_endpoint" {
  command = plan

  variables {
    adapter_mode    = "WEBHOOK_RELAY"
    signal_endpoint = "http://relay.internal.example.com/trends"
  }

  expect_failures = [var.signal_endpoint]
}

run "rejects_a_secret_reference_that_is_not_a_secret" {
  command = plan

  variables {
    signal_secret_arn = "arn:aws:ssm:ca-central-1:123456789012:parameter/trends/token"
  }

  expect_failures = [var.signal_secret_arn]
}

run "rejects_a_fixture_path_outside_the_bundle" {
  command = plan

  variables {
    fixture_file = "../../etc/passwd"
  }

  expect_failures = [var.fixture_file]
}

run "rejects_an_invalid_schedule_expression" {
  command = plan

  variables {
    schedule_expression = "every 15 minutes"
  }

  expect_failures = [var.schedule_expression]
}

# --- TC-02: watchlist contract -----------------------------------------------

run "rejects_an_empty_watchlist" {
  command = plan

  variables {
    watchlist = []
  }

  expect_failures = [var.watchlist]
}

run "rejects_a_spike_threshold_at_or_below_its_baseline" {
  command = plan

  variables {
    watchlist = [
      {
        name            = "cat_hail_flood"
        keywords        = ["hail damage claim"]
        geo             = "CA-ON"
        baseline_index  = 60
        spike_threshold = 40
      }
    ]
  }

  expect_failures = [var.watchlist]
}

run "rejects_a_watchlist_entry_without_keywords" {
  command = plan

  variables {
    watchlist = [
      {
        name            = "cat_hail_flood"
        keywords        = []
        geo             = "CA-ON"
        baseline_index  = 34
        spike_threshold = 70
      }
    ]
  }

  expect_failures = [var.watchlist]
}

run "rejects_a_malformed_geo_code" {
  command = plan

  variables {
    watchlist = [
      {
        name            = "cat_hail_flood"
        keywords        = ["hail damage claim"]
        geo             = "ontario"
        baseline_index  = 34
        spike_threshold = 70
      }
    ]
  }

  expect_failures = [var.watchlist]
}

run "rejects_an_unsupported_trend_window" {
  command = plan

  variables {
    watchlist = [
      {
        name            = "cat_hail_flood"
        keywords        = ["hail damage claim"]
        geo             = "CA-ON"
        window          = "now_9y"
        baseline_index  = 34
        spike_threshold = 70
      }
    ]
  }

  expect_failures = [var.watchlist]
}

run "rejects_duplicate_watchlist_names" {
  command = plan

  variables {
    watchlist = [
      {
        name            = "cat_hail_flood"
        keywords        = ["hail damage claim"]
        geo             = "CA-ON"
        baseline_index  = 34
        spike_threshold = 70
      },
      {
        name            = "cat_hail_flood"
        keywords        = ["flood damage claim"]
        geo             = "CA-QC"
        baseline_index  = 30
        spike_threshold = 65
      }
    ]
  }

  expect_failures = [var.watchlist]
}

# --- TC-02: naming, tagging and security inputs ------------------------------

run "rejects_a_malformed_name_prefix" {
  command = plan

  variables {
    name_prefix = "Surge_Guard"
  }

  expect_failures = [var.name_prefix]
}

run "rejects_a_name_prefix_with_a_trailing_hyphen" {
  command = plan

  variables {
    name_prefix = "surge-guard-"
  }

  expect_failures = [var.name_prefix]
}

run "rejects_missing_governance_tags" {
  command = plan

  variables {
    tags = {
      Owner = "platform-engineering"
    }
  }

  expect_failures = [var.tags]
}

run "rejects_blank_tag_values" {
  command = plan

  variables {
    tags = {
      Owner              = "platform-engineering"
      CostCenter         = "   "
      DataClassification = "internal"
    }
  }

  expect_failures = [var.tags]
}

run "rejects_an_unknown_object_lock_mode" {
  command = plan

  variables {
    audit_object_lock_mode = "ADVISORY"
  }

  expect_failures = [var.audit_object_lock_mode]
}

run "rejects_a_zero_day_retention" {
  command = plan

  variables {
    audit_retention_days = 0
  }

  expect_failures = [var.audit_retention_days]
}

run "rejects_tamper_protection_without_an_exempt_admin" {
  command = plan

  variables {
    enable_object_lock_tamper_protection = true
    audit_admin_principal_arns           = []
  }

  expect_failures = [var.enable_object_lock_tamper_protection]
}

run "rejects_a_kms_alias_in_place_of_a_key_arn" {
  command = plan

  variables {
    kms_key_arn = "alias/my-key"
  }

  expect_failures = [var.kms_key_arn]
}

run "rejects_a_permission_boundary_that_is_not_a_policy" {
  command = plan

  variables {
    permission_boundary_arn = "arn:aws:iam::123456789012:role/boundary"
  }

  expect_failures = [var.permission_boundary_arn]
}

run "rejects_an_unsupported_log_retention" {
  command = plan

  variables {
    log_retention_days = 45
  }

  expect_failures = [var.log_retention_days]
}

run "rejects_an_unsupported_lambda_runtime" {
  command = plan

  variables {
    lambda_runtime = "python2.7"
  }

  expect_failures = [var.lambda_runtime]
}

run "rejects_a_malformed_alert_email" {
  command = plan

  variables {
    alert_email_subscriptions = ["platform-oncall"]
  }

  expect_failures = [var.alert_email_subscriptions]
}

run "rejects_a_budget_tag_that_is_not_supplied" {
  command = plan

  variables {
    monthly_budget_limit_usd   = 50
    budget_cost_allocation_tag = "BusinessUnit"
  }

  expect_failures = [var.budget_cost_allocation_tag]
}

run "rejects_an_invalid_application_autoscaling_namespace" {
  command = plan

  variables {
    readiness_target = {
      service_namespace  = "mainframe"
      resource_id        = "service/claims/intake"
      scalable_dimension = "ecs:service:DesiredCount"
    }
  }

  expect_failures = [var.readiness_target]
}
