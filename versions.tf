# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
#
# Toolchain contract. Pinned per docs/getting-started.md.
#
# NOTE: no `provider` block is declared here on purpose. This repository root is
# a reusable module; provider configuration (region, assume-role, default tags)
# is the responsibility of the calling root configuration. See examples/.

terraform {
  required_version = ">= 1.16.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
    archive = {
      source  = "hashicorp/archive"
      version = "~> 2.6"
    }
  }
}
