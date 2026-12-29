variable "project_id" {
  description = "GCP project ID of this environment (dev-archibot or prod-archibot)."
  type        = string
}

variable "environment" {
  description = "Environment name. Selects the branch the deployer is bound to (dev: development, prod: main)."
  type        = string

  validation {
    condition     = contains(["dev", "prod"], var.environment)
    error_message = "environment must be dev or prod."
  }
}

variable "region" {
  description = "Default region."
  type        = string
  default     = "europe-west1"
}

variable "github_repository_id" {
  description = "Immutable numeric ID of the GitHub repository."
  type        = string

  validation {
    condition     = can(regex("^[1-9][0-9]*$", var.github_repository_id))
    error_message = "github_repository_id must be a positive numeric GitHub ID."
  }
}

variable "github_repository_owner_id" {
  description = "Immutable numeric ID of the GitHub repository owner."
  type        = string

  validation {
    condition     = can(regex("^[1-9][0-9]*$", var.github_repository_owner_id))
    error_message = "github_repository_owner_id must be a positive numeric GitHub ID."
  }
}

variable "github_repository" {
  description = "Original owner/name for retaining the legacy IAM members during cutover."
  type        = string
  default     = "issacamara/archivist"
}

variable "retain_legacy_github_bindings" {
  description = "Keep the original slug-based mappings and IAM members during the first cutover apply."
  type        = bool
  default     = false
}

variable "billing_account_id" {
  description = "Billing account ID linked to the project (format XXXXXX-XXXXXX-XXXXXX)."
  type        = string
}

variable "budget_amount" {
  description = "Monthly budget amount."
  type        = number
  default     = 5
}

variable "budget_currency" {
  description = "Budget currency. Must equal the billing account currency or the budget is refused."
  type        = string
  default     = "EUR"
}
