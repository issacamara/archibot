terraform {
  required_version = ">= 1.6"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 6.0"
    }
  }
}

# Bootstrap is applied by the owner with their own credentials (ADR-005). No backend block is committed:
# state is local for the first bootstrap, then moved to <project>-tfstate (prefix bootstrap). README explains both.
provider "google" {
  project = var.project_id
  region  = var.region

  # The billing budget API bills quota to this project.
  user_project_override = true
  billing_project       = var.project_id
}
