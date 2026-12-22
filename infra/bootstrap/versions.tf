terraform {
  required_version = ">= 1.6"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 6.0"
    }
  }
}

# Bootstrap is applied by the owner with their own credentials (ADR-005); for the dev
# identity cutover it may instead be applied by the approval-gated workflow
# .github/workflows/bootstrap-apply.yml (ADR-012 (bootstrap)). No backend block is committed.
# State is local for the first bootstrap. For the dev cutover the owner uploads that
# state once to <project>-tfstate (prefix bootstrap), the workflow writes a backend
# override at run time, and the owner runs the cutover. README explains both paths.
provider "google" {
  project = var.project_id
  region  = var.region

  # The billing budget API bills quota to this project.
  user_project_override = true
  billing_project       = var.project_id
}
