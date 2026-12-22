locals {
  deploy_branch = { dev = "development", prod = "main" }[var.environment]
  deploy_ref    = "refs/heads/${local.deploy_branch}"

  apis = [
    "artifactregistry.googleapis.com",
    "billingbudgets.googleapis.com",
    "cloudbilling.googleapis.com",
    "cloudresourcemanager.googleapis.com",
    "firestore.googleapis.com",
    "iam.googleapis.com",
    "iamcredentials.googleapis.com",
    "iap.googleapis.com",
    "run.googleapis.com",
    "secretmanager.googleapis.com",
    "serviceusage.googleapis.com",
    "storage.googleapis.com",
    "sts.googleapis.com",
  ]

  # Rights the deployer needs to run infra/app in its own project (ADR-005).
  # roles/iam.serviceAccountUser is deliberately not granted project-wide; infra/app
  # grants it on the runtime and ingest service accounts it creates (resource level).
  deployer_roles = [
    "roles/artifactregistry.admin",
    "roles/cloudtasks.queueAdmin",
    "roles/datastore.owner",
    "roles/iap.admin",
    "roles/iam.serviceAccountAdmin",
    "roles/logging.configWriter",
    "roles/monitoring.alertPolicyEditor",
    "roles/monitoring.notificationChannelEditor",
    "roles/resourcemanager.projectIamAdmin",
    "roles/run.admin",
    "roles/secretmanager.admin",
    "roles/serviceusage.serviceUsageAdmin",
    "roles/storage.admin",
  ]
}

data "google_project" "this" {
  project_id = var.project_id
}

resource "google_project_service" "apis" {
  for_each = toset(local.apis)

  project            = var.project_id
  service            = each.value
  disable_on_destroy = false
}

# Google-managed encryption is accepted: no key management burden for a 1-owner project (ADR-005).
#trivy:ignore:AVD-GCP-0066
resource "google_storage_bucket" "state" {
  name                        = "${var.project_id}-tfstate"
  project                     = var.project_id
  location                    = var.region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = false

  versioning {
    enabled = true
  }

  lifecycle_rule {
    condition {
      days_since_noncurrent_time = 30
    }
    action {
      type = "Delete"
    }
  }

  # Backstop for stored bootstrap plans (ADR-012 (bootstrap)): lifecycle runs asynchronously, so the apply job
  # still enforces plan age itself. The 30 day rule above applies to the whole bucket (it has no prefix
  # match); `bootstrap-plans/` additionally has the 1 day rules below, which delete sooner.
  lifecycle_rule {
    condition {
      age            = 1
      matches_prefix = ["bootstrap-plans/"]
      with_state     = "LIVE"
    }
    action {
      type = "Delete"
    }
  }

  lifecycle_rule {
    condition {
      days_since_noncurrent_time = 1
      matches_prefix             = ["bootstrap-plans/"]
    }
    action {
      type = "Delete"
    }
  }

  lifecycle {
    prevent_destroy = true
  }

  depends_on = [google_project_service.apis]
}

resource "google_iam_workload_identity_pool" "github" {
  project                   = var.project_id
  workload_identity_pool_id = "github"
  display_name              = "GitHub Actions"

  depends_on = [google_project_service.apis]
}

resource "google_iam_workload_identity_pool_provider" "github" {
  project                            = var.project_id
  workload_identity_pool_id          = google_iam_workload_identity_pool.github.workload_identity_pool_id
  workload_identity_pool_provider_id = "github-oidc"
  display_name                       = "GitHub OIDC"

  attribute_mapping = merge(
    {
      "google.subject"              = "assertion.sub"
      "attribute.repository_id"     = "assertion.repository_id"
      "attribute.repository_id_ref" = "assertion.repository_id + \"/\" + assertion.ref"
    },
    var.retain_legacy_github_bindings ? {
      "attribute.repository"     = "assertion.repository"
      "attribute.repository_ref" = "assertion.repository + \"/\" + assertion.ref"
    } : {}
  )

  # Require both immutable IDs so a rename is safe and a transfer still revokes trust.
  attribute_condition = "assertion.repository_id == \"${var.github_repository_id}\" && assertion.repository_owner_id == \"${var.github_repository_owner_id}\""

  oidc {
    issuer_uri = "https://token.actions.githubusercontent.com"
  }
}

resource "google_service_account" "deployer" {
  project      = var.project_id
  account_id   = "deployer"
  display_name = "Terraform deployer (GitHub Actions)"

  depends_on = [google_project_service.apis]
}

resource "google_service_account" "planner" {
  project      = var.project_id
  account_id   = "planner"
  display_name = "Terraform planner, read-only (GitHub Actions)"

  depends_on = [google_project_service.apis]
}

# Keep the existing state addresses during the first cutover apply.
moved {
  from = google_service_account_iam_member.deployer_wif
  to   = google_service_account_iam_member.deployer_wif[0]
}

moved {
  from = google_service_account_iam_member.planner_wif
  to   = google_service_account_iam_member.planner_wif[0]
}

# Slug-based members are used only during the first cutover apply.
resource "google_service_account_iam_member" "deployer_wif" {
  count = var.retain_legacy_github_bindings ? 1 : 0

  service_account_id = google_service_account.deployer.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github.name}/attribute.repository_ref/${var.github_repository}/${local.deploy_ref}"
}

resource "google_service_account_iam_member" "planner_wif" {
  count = var.retain_legacy_github_bindings ? 1 : 0

  service_account_id = google_service_account.planner.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github.name}/attribute.repository/${var.github_repository}"
}

# Deployer: only workflows running on the environment branch.
resource "google_service_account_iam_member" "deployer_wif_by_id" {
  service_account_id = google_service_account.deployer.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github.name}/attribute.repository_id_ref/${var.github_repository_id}/${local.deploy_ref}"
}

# Planner: any ref of this repository (pull requests included).
resource "google_service_account_iam_member" "planner_wif_by_id" {
  service_account_id = google_service_account.planner.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github.name}/attribute.repository_id/${var.github_repository_id}"
}

resource "google_project_iam_member" "deployer" {
  for_each = toset(local.deployer_roles)

  project = var.project_id
  role    = each.value
  member  = "serviceAccount:${google_service_account.deployer.email}"
}

resource "google_project_iam_member" "planner_viewer" {
  project = var.project_id
  role    = "roles/viewer"
  member  = "serviceAccount:${google_service_account.planner.email}"
}

# roles/viewer lacks these read permissions, which `terraform plan` refresh needs in infra/app
# (corpus bucket, bucket IAM members, IAP web Cloud Run IAM members, the evaluation queue IAM members). Read-only metadata and IAM policy
# reads only: no object data, no secrets, no writes.
resource "google_project_iam_custom_role" "planner_extra" {
  project     = var.project_id
  role_id     = "archivistPlannerExtra"
  title       = "Archivist planner extra read"
  description = "Read-only permissions missing from roles/viewer for terraform plan of infra/app."
  permissions = [
    "storage.buckets.get",
    "storage.buckets.getIamPolicy",
    "iap.web.getIamPolicy",
    "iap.webServices.getIamPolicy",
    "cloudtasks.queues.getIamPolicy",
  ]
}

resource "google_project_iam_member" "planner_extra" {
  project = var.project_id
  role    = google_project_iam_custom_role.planner_extra.id
  member  = "serviceAccount:${google_service_account.planner.email}"
}

resource "google_storage_bucket_iam_member" "state_deployer" {
  bucket = google_storage_bucket.state.name
  role   = "roles/storage.objectAdmin"
  member = "serviceAccount:${google_service_account.deployer.email}"
}

resource "google_storage_bucket_iam_member" "state_planner" {
  bucket = google_storage_bucket.state.name
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${google_service_account.planner.email}"
}

resource "google_billing_budget" "monthly" {
  billing_account = var.billing_account_id
  display_name    = "${var.project_id} monthly budget"

  budget_filter {
    projects = ["projects/${data.google_project.this.number}"]
  }

  amount {
    specified_amount {
      currency_code = var.budget_currency
      units         = tostring(var.budget_amount)
    }
  }

  threshold_rules {
    threshold_percent = 0.5
  }
  threshold_rules {
    threshold_percent = 0.9
  }
  threshold_rules {
    threshold_percent = 1.0
  }
  threshold_rules {
    threshold_percent = 1.0
    spend_basis       = "FORECASTED_SPEND"
  }

  # Notifications go to billing admins (default recipients); no addresses in code.
  depends_on = [google_project_service.apis]
}
