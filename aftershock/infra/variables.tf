# All three are set in terraform.tfvars, which is gitignored: copy terraform.tfvars.example.

variable "aws_account_id" {
  description = "The 12-digit AWS account to deploy into. The provider refuses any other."
  type        = string

  validation {
    condition     = can(regex("^[0-9]{12}$", var.aws_account_id))
    error_message = "aws_account_id must be 12 digits."
  }
}

variable "bucket_name" {
  description = "The raw bucket: aftershock-raw- plus 6 random hex characters (openssl rand -hex 3), since bucket names are global."
  type        = string

  validation {
    condition     = can(regex("^aftershock-raw-[0-9a-f]{6}$", var.bucket_name))
    error_message = "bucket_name must look like aftershock-raw-1a2b3c."
  }
}

variable "budget_email" {
  description = "Where the budget alerts go."
  type        = string
  sensitive   = true

  validation {
    condition     = can(regex("^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$", var.budget_email))
    error_message = "budget_email must be an email address."
  }
}
