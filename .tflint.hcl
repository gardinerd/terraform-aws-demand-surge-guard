# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
#
# Layer 1 of the verification strategy documented in CONTRIBUTING.md.
#
# Only the bundled Terraform ruleset is enabled by default, so `tflint --init`
# needs no network access and CI cannot break because a plugin release moved.
# Enable the AWS ruleset locally or in your own fork for provider-specific
# checks; pin a version you have tested:
#
#   plugin "aws" {
#     enabled = true
#     version = "0.42.0" # pin a release you have tested
#     source  = "github.com/terraform-linters/tflint-ruleset-aws"
#   }

config {
  call_module_type = "all"
}

plugin "terraform" {
  enabled = true
  preset  = "recommended"
}

# Deprecated interpolation and unused declarations are useful signals, but the
# repository's own tests are the gate on behaviour. CI runs tflint with
# --minimum-failure-severity=error so style notices inform without blocking.
rule "terraform_required_version" {
  enabled = true
}

rule "terraform_required_providers" {
  enabled = true
}

rule "terraform_documented_variables" {
  enabled = true
}

rule "terraform_documented_outputs" {
  enabled = true
}

rule "terraform_typed_variables" {
  enabled = true
}
