variable "project_id" {
  description = "GCP project ID of this environment (dev-archivist or prod-archivist)."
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

variable "github_repository" {
  description = "GitHub repository (owner/name) allowed to use Workload Identity Federation."
  type        = string
  default     = "issacamara/archivist"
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
