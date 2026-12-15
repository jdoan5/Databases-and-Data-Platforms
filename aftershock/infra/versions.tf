terraform {
  required_version = ">= 1.10"

  # Exact versions, with hashes for macOS arm64 and Linux amd64 (CI), are in .terraform.lock.hcl.
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.75"
    }
    archive = {
      source  = "hashicorp/archive"
      version = "~> 2.8"
    }
  }

  # State is local (infra/terraform.tfstate, gitignored): one person, one laptop. A team would keep it in an S3
  # backend with use_lockfile = true, so two applies can't interleave and the state isn't on one machine.
}

provider "aws" {
  region = "us-east-1"

  # A plan against the wrong credentials fails here, before it can create anything in another account.
  allowed_account_ids = [var.aws_account_id]

  default_tags {
    tags = {
      project = "aftershock"
    }
  }
}

data "aws_caller_identity" "current" {}
