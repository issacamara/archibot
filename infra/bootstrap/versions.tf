terraform {
  required_version = ">= 1.6"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 6.0"
    }
  }
}

# Bootstrap is applied once per project by the owner with their own credentials.
# State is local for the first apply; README explains the move to the state bucket.
provider "google" {
  project = var.project_id
  region  = var.region

  # The billing budget API bills quota to this project.
  user_project_override = true
  billing_project       = var.project_id
}
