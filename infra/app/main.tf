data "google_project" "this" {
  project_id = var.project_id
}

locals {
  apis = [
    "artifactregistry.googleapis.com",
    "cloudresourcemanager.googleapis.com",
    "cloudtasks.googleapis.com",
    "firestore.googleapis.com",
    "iam.googleapis.com",
    "iap.googleapis.com",
    "logging.googleapis.com",
    "monitoring.googleapis.com",
    "run.googleapis.com",
    "secretmanager.googleapis.com",
    "serviceusage.googleapis.com",
    "storage.googleapis.com",
  ]

  service_name = "archibot"
  job_name     = "archivist-ingest"
  repo_id      = "archivist"

  # Created by infra/bootstrap in this project (fixed account_id "deployer").
  deployer_email = "deployer@${var.project_id}.iam.gserviceaccount.com"
  iap_agent      = "service-${data.google_project.this.number}@gcp-sa-iap.iam.gserviceaccount.com"

  # The app compares the IAP identity header with these principals (SAD, Identity and access).
  allowed_principals = "${var.owner_email},${local.deployer_email}"

  common_env = {
    CORPUS_BUCKET      = google_storage_bucket.corpus.name
    PRIMARY_MODEL_ID   = var.primary_model_id
    FALLBACK_MODEL_ID  = var.fallback_model_id
    EMBEDDING_MODEL_ID = var.embedding_model_id
    MODEL_BACKEND      = var.model_backend
  }

  # Service container env (ADR-009): created from these values, then rolled by the deploy workflow from
  # output.service_runtime. The ingest job keeps common_env and its own wiring below.
  service_env = merge(local.common_env, {
    ALLOWED_PRINCIPALS = local.allowed_principals
    ASK_DAILY_LIMIT    = tostring(var.ask_daily_limit)
    ASK_MIN_SCORE      = tostring(var.ask_min_score)
    ASK_TOP_K          = tostring(var.ask_top_k)
    # Shared with the worker (150 of the 200 calls a UTC day by default); the API reads it for the evaluation counters.
    EVALUATION_DAILY_LIMIT = tostring(var.evaluation_daily_limit)
    # The entries store reads it; set explicitly instead of relying on the metadata server.
    GOOGLE_CLOUD_PROJECT = var.project_id
  }, local.worker_wiring)

  # ADR-008: with model_backend = "openrouter" the key comes from its own secret and env name.
  model_key_env = var.model_backend == "openrouter" ? "OPENROUTER_API_KEY" : "GEMINI_API_KEY"
  model_key_secret = (
    var.model_backend == "openrouter"
    ? google_secret_manager_secret.openrouter_api_key.secret_id
    : google_secret_manager_secret.gemini_api_key.secret_id
  )
  # Env name -> Secret Manager secret (version latest); empty until the owner added the versions.
  service_secrets = var.secrets_ready ? { (local.model_key_env) = local.model_key_secret } : {}
}

resource "google_project_service" "apis" {
  for_each = toset(local.apis)

  project            = var.project_id
  service            = each.value
  disable_on_destroy = false
}

# IAP service agent (google_project_service_identity is beta-only): created on demand, needed before it can be bound as invoker.
resource "google_project_service_identity" "iap" {
  provider = google-beta
  project  = var.project_id
  service  = "iap.googleapis.com"

  depends_on = [google_project_service.apis]
}

resource "google_artifact_registry_repository" "images" {
  project       = var.project_id
  location      = var.region
  repository_id = local.repo_id
  format        = "DOCKER"
  description   = "Archivist container images"

  cleanup_policy_dry_run = false
  cleanup_policies {
    id     = "keep-recent-2"
    action = "KEEP"
    most_recent_versions {
      keep_count = 2
    }
  }
  cleanup_policies {
    id     = "delete-others"
    action = "DELETE"
    condition {
      tag_state = "ANY"
    }
  }

  depends_on = [google_project_service.apis]
}

# Digest promotion: the dev apply lets the prod deployer read the dev repository (ADR-006).
resource "google_artifact_registry_repository_iam_member" "prod_reader" {
  count = var.environment == "dev" && var.prod_deployer_email != "" ? 1 : 0

  project    = var.project_id
  location   = google_artifact_registry_repository.images.location
  repository = google_artifact_registry_repository.images.name
  role       = "roles/artifactregistry.reader"
  member     = "serviceAccount:${var.prod_deployer_email}"
}

# Google-managed encryption is accepted: no key management burden for a 1-owner project (ADR-005).
#trivy:ignore:AVD-GCP-0066
resource "google_storage_bucket" "corpus" {
  name                        = "${var.project_id}-corpus"
  project                     = var.project_id
  location                    = var.region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = false

  versioning {
    enabled = true
  }

  # Overwritten objects (index/current, source PDF) keep the 3 newest noncurrent copies and
  # none older than 30 days. Pruning whole index/<sha>-<utc>/ versions beyond 3 is the ingest job's task.
  lifecycle_rule {
    condition {
      days_since_noncurrent_time = 30
    }
    action {
      type = "Delete"
    }
  }
  lifecycle_rule {
    condition {
      num_newer_versions = 3
      with_state         = "ARCHIVED"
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

resource "google_firestore_database" "default" {
  project                           = var.project_id
  name                              = "(default)"
  location_id                       = var.region
  type                              = "FIRESTORE_NATIVE"
  delete_protection_state           = "DELETE_PROTECTION_ENABLED"
  point_in_time_recovery_enablement = "POINT_IN_TIME_RECOVERY_DISABLED"

  lifecycle {
    prevent_destroy = true
  }

  depends_on = [google_project_service.apis]
}

# Containers only; the owner adds versions so no secret value reaches state (T12).
resource "google_secret_manager_secret" "gemini_api_key" {
  project   = var.project_id
  secret_id = "gemini-api-key"

  replication {
    auto {}
  }

  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret" "openrouter_api_key" {
  project   = var.project_id
  secret_id = "openrouter-api-key"

  replication {
    auto {}
  }

  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret" "iap_oauth_client_secret" {
  project   = var.project_id
  secret_id = "iap-oauth-client-secret"

  replication {
    auto {}
  }

  depends_on = [google_project_service.apis]
}

resource "google_service_account" "runtime" {
  project      = var.project_id
  account_id   = "archivist-runtime"
  display_name = "Archivist Cloud Run service"

  depends_on = [google_project_service.apis]
}

resource "google_service_account" "ingest" {
  project      = var.project_id
  account_id   = "archivist-ingest"
  display_name = "Archivist ingest job"

  depends_on = [google_project_service.apis]
}

# Carry-over from #8 QA: the deployer acts as these accounts when it sets them on the service
# and job. Resource-level only; bootstrap grants no project-wide serviceAccountUser.
resource "google_service_account_iam_member" "deployer_acts_as_runtime" {
  service_account_id = google_service_account.runtime.name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${local.deployer_email}"
}

resource "google_service_account_iam_member" "deployer_acts_as_ingest" {
  service_account_id = google_service_account.ingest.name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${local.deployer_email}"
}

# Firestore has no database-level IAM resource; the condition limits the role to this database.
resource "google_project_iam_member" "runtime_firestore" {
  project = var.project_id
  role    = "roles/datastore.user"
  member  = "serviceAccount:${google_service_account.runtime.email}"

  condition {
    title      = "archivist-default-database"
    expression = "resource.name == \"projects/${var.project_id}/databases/(default)\""
  }

  depends_on = [google_firestore_database.default]
}

resource "google_storage_bucket_iam_member" "runtime_corpus_read" {
  bucket = google_storage_bucket.corpus.name
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${google_service_account.runtime.email}"
}

resource "google_storage_bucket_iam_member" "ingest_corpus_write" {
  bucket = google_storage_bucket.corpus.name
  role   = "roles/storage.objectUser"
  member = "serviceAccount:${google_service_account.ingest.email}"
}

resource "google_secret_manager_secret_iam_member" "runtime_gemini" {
  secret_id = google_secret_manager_secret.gemini_api_key.secret_id
  project   = var.project_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.runtime.email}"
}

resource "google_secret_manager_secret_iam_member" "ingest_gemini" {
  secret_id = google_secret_manager_secret.gemini_api_key.secret_id
  project   = var.project_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.ingest.email}"
}

resource "google_secret_manager_secret_iam_member" "runtime_openrouter" {
  secret_id = google_secret_manager_secret.openrouter_api_key.secret_id
  project   = var.project_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.runtime.email}"
}

resource "google_secret_manager_secret_iam_member" "ingest_openrouter" {
  secret_id = google_secret_manager_secret.openrouter_api_key.secret_id
  project   = var.project_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.ingest.email}"
}

# ADR-014: the old `archivist` service and its access are dropped from state but not destroyed, so it keeps
# serving until the owner deletes it after verifying `archibot` (runbook). Remove these blocks afterwards.
removed {
  from = google_cloud_run_v2_service.app
  lifecycle {
    destroy = false
  }
}

removed {
  from = google_cloud_run_v2_service_iam_member.iap_invoker
  lifecycle {
    destroy = false
  }
}

removed {
  from = google_iap_web_cloud_run_service_iam_member.owner
  lifecycle {
    destroy = false
  }
}

removed {
  from = google_iap_web_cloud_run_service_iam_member.deployer
  lifecycle {
    destroy = false
  }
}

removed {
  from = google_iap_settings.app
  lifecycle {
    destroy = false
  }
}

resource "google_cloud_run_v2_service" "web" {
  project             = var.project_id
  name                = local.service_name
  location            = var.region
  launch_stage        = "BETA" # native IAP on Cloud Run
  iap_enabled         = true
  deletion_protection = true
  ingress             = "INGRESS_TRAFFIC_ALL"

  template {
    service_account                  = google_service_account.runtime.email
    max_instance_request_concurrency = 8

    scaling {
      min_instance_count = 0
      # Must stay 1: the daily ask cap counter is in memory per instance (#11 QA F7).
      max_instance_count = 1
    }

    containers {
      image = var.image

      resources {
        limits = {
          cpu    = "1"
          memory = "1Gi"
        }
      }

      # Initial values only: after creation the deploy workflow rolls the env from output.service_runtime (ADR-009).
      dynamic "env" {
        for_each = local.service_env
        content {
          name  = env.key
          value = env.value
        }
      }

      # Secret versions do not exist until the owner adds them after the first apply (secrets_ready).
      dynamic "env" {
        for_each = local.service_secrets
        content {
          name = env.key
          value_source {
            secret_key_ref {
              secret  = env.value
              version = "latest"
            }
          }
        }
      }

      # TCP, not /health: /health returns 503 until an index exists (SAD first-deploy exception),
      # so an HTTP probe would fail the first revisions. No liveness probe for the same reason.
      startup_probe {
        tcp_socket {
          port = 8080
        }
        period_seconds    = 5
        timeout_seconds   = 3
        failure_threshold = 24
      }
    }
  }

  # The deploy workflow rolls images and moves traffic (ADR-006); Terraform must not undo it.
  # GCP reports GA once IAP is on; the BETA config is only needed at creation (native IAP, #51).
  lifecycle {
    ignore_changes = [
      template[0].containers[0].image,
      # ADR-009: env (plain and secret references are one attribute) is rolled by the deploy workflow; ignoring
      # it keeps apply from sending a stale revision name with new content (Cloud Run 409, #58).
      template[0].containers[0].env,
      template[0].revision,
      template[0].labels,
      client,
      client_version,
      traffic,
      launch_stage,
    ]
  }

  depends_on = [
    google_project_service.apis,
    google_secret_manager_secret_iam_member.runtime_gemini,
    google_service_account_iam_member.deployer_acts_as_runtime,
  ]
}

# Only the IAP service agent may invoke the service (T1). No public principal.
resource "google_cloud_run_v2_service_iam_member" "web_iap_invoker" {
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.web.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${local.iap_agent}"

  depends_on = [google_project_service_identity.iap]
}

resource "google_iap_web_cloud_run_service_iam_member" "web_owner" {
  project                = var.project_id
  location               = var.region
  cloud_run_service_name = google_cloud_run_v2_service.web.name
  role                   = "roles/iap.httpsResourceAccessor"
  member                 = "user:${var.owner_email}"
}

# The deployer needs access for the candidate smoke test through IAP.
resource "google_iap_web_cloud_run_service_iam_member" "web_deployer" {
  project                = var.project_id
  location               = var.region
  cloud_run_service_name = google_cloud_run_v2_service.web.name
  role                   = "roles/iap.httpsResourceAccessor"
  member                 = "serviceAccount:${local.deployer_email}"
}

# Needs the owner-created OAuth client and its secret version (secrets_ready, iap_oauth_client_id). Provider 7.30+ has no write-only argument
# for client_secret (finding recorded in the PR, T12), so the value read here is stored in state.
data "google_secret_manager_secret_version" "iap_oauth_client_secret" {
  count = var.secrets_ready && var.iap_oauth_client_id != "" ? 1 : 0

  project = var.project_id
  secret  = google_secret_manager_secret.iap_oauth_client_secret.secret_id
}

resource "google_iap_settings" "web" {
  count = var.secrets_ready && var.iap_oauth_client_id != "" ? 1 : 0

  name = "projects/${data.google_project.this.number}/iap_web/cloud_run-${var.region}/services/${google_cloud_run_v2_service.web.name}"

  access_settings {
    oauth_settings {
      client_id     = var.iap_oauth_client_id
      client_secret = data.google_secret_manager_secret_version.iap_oauth_client_secret[0].secret_data
    }
  }
}

resource "google_cloud_run_v2_job" "ingest" {
  project             = var.project_id
  name                = local.job_name
  location            = var.region
  deletion_protection = true

  template {
    template {
      service_account = google_service_account.ingest.email
      max_retries     = 0
      timeout         = "3600s"

      containers {
        image   = var.image
        command = ["python", "-m", "archibot.ingest"]

        resources {
          limits = {
            cpu    = "1"
            memory = "1Gi"
          }
        }

        dynamic "env" {
          for_each = local.common_env
          content {
            name  = env.key
            value = env.value
          }
        }

        # Secret versions do not exist until the owner adds them after the first apply (secrets_ready).
        dynamic "env" {
          for_each = var.secrets_ready ? [1] : []
          content {
            name = local.model_key_env
            value_source {
              secret_key_ref {
                secret  = local.model_key_secret
                version = "latest"
              }
            }
          }
        }
      }
    }
  }

  lifecycle {
    ignore_changes = [
      template[0].template[0].containers[0].image,
      client,
      client_version,
    ]
  }

  depends_on = [
    google_project_service.apis,
    google_secret_manager_secret_iam_member.ingest_gemini,
    google_service_account_iam_member.deployer_acts_as_ingest,
  ]
}

# ADR-009: single source of the service env for the deploy workflow (scripts/deploy_dev.py render-env, env-matches).
output "service_runtime" {
  description = "Service container env: plain values and env name -> Secret Manager secret (version latest)."
  value = {
    env     = local.service_env
    secrets = local.service_secrets
  }
}
