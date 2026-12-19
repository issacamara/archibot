terraform {
  required_version = ">= 1.6"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 7.30"
    }
    # google_project_service_identity (IAP service agent) exists only in the beta provider.
    google-beta = {
      source  = "hashicorp/google-beta"
      version = "~> 7.30"
    }
  }

  # Bucket and prefix come from env/<env>.backend.hcl (-backend-config).
  backend "gcs" {}
}

provider "google" {
  project = var.project_id
  region  = var.region
}

provider "google-beta" {
  project = var.project_id
  region  = var.region
}
