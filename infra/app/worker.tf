# Private evaluation worker, Cloud Tasks queue, IAM and monitoring (issue #101, the evaluation ADR docs/architecture/evaluation/ADR-012-evaluation-runs.md, BR-019, BR-022).
# Worker contract: docs/architecture/evaluation/worker.md. Start command (set by the deploy workflow, see the
# lifecycle note below): uvicorn --factory archivist.worker_app:create_app.

locals {
  worker_name = "archivist-worker"
  queue_name  = "archivist-evaluation"

  # Deterministic Cloud Run URL (<service>-<project number>.<region>.run.app). The worker needs its own URL as the OIDC
  # audience and the API needs it to create tasks; reading google_cloud_run_v2_service.worker.uri here would be a cycle.
  worker_url = "https://${local.worker_name}-${data.google_project.this.number}.${var.region}.run.app"

  # Queue wiring read by the worker (WorkerSettings) and, for dispatching, by the API (#97).
  worker_wiring = {
    WORKER_URL            = local.worker_url
    TASKS_SERVICE_ACCOUNT = google_service_account.tasks.email
    TASKS_LOCATION        = var.region
    TASKS_QUEUE           = local.queue_name
  }

  worker_env = merge(local.common_env, local.worker_wiring, {
    ALLOWED_PRINCIPALS     = local.allowed_principals
    ASK_DAILY_LIMIT        = tostring(var.ask_daily_limit)
    EVALUATION_DAILY_LIMIT = tostring(var.evaluation_daily_limit)
    GOOGLE_CLOUD_PROJECT   = var.project_id
  })
}

# Timing relationship (finding of the #96 QA). The engine takes a 600 s lease per stage and does not renew it during a
# provider call. A request that outlives the lease can lose its result as uncertain_attempt, and a retry that arrives
# before the lease expires only gets a 503. So: request timeout < lease TTL < retry spacing. The Cloud Tasks
# per-task dispatch deadline is set by the sender (archivist/cloudtasks.py DISPATCH_DEADLINE = 570s, not the 10 minute
# default), not by the queue; it sits above the Cloud Run request timeout (540 s) and below the lease (600 s). The
# Cloud Run request timeout below is the bound that holds for every attempt.
resource "terraform_data" "worker_timing" {
  lifecycle {
    precondition {
      condition     = var.worker_request_timeout_seconds < var.evaluation_lease_ttl_seconds
      error_message = "worker_request_timeout_seconds must be below evaluation_lease_ttl_seconds, or a result can be lost as uncertain_attempt."
    }
    precondition {
      condition     = var.tasks_retry_min_backoff_seconds > var.evaluation_lease_ttl_seconds
      error_message = "tasks_retry_min_backoff_seconds must exceed evaluation_lease_ttl_seconds so a retry never meets a live lease."
    }
    precondition {
      condition     = var.tasks_retry_max_backoff_seconds >= var.tasks_retry_min_backoff_seconds
      error_message = "tasks_retry_max_backoff_seconds must be at least tasks_retry_min_backoff_seconds."
    }
    precondition {
      condition     = var.evaluation_daily_limit <= var.ask_daily_limit
      error_message = "evaluation_daily_limit is a share of ask_daily_limit and must not exceed it."
    }
  }
}

resource "google_service_account" "worker" {
  project      = var.project_id
  account_id   = "archivist-worker"
  display_name = "Archivist evaluation worker"

  depends_on = [google_project_service.apis]
}

# Identity of the queue: the only principal that may invoke the worker, and the OIDC identity on every task.
resource "google_service_account" "tasks" {
  project      = var.project_id
  account_id   = "archivist-tasks"
  display_name = "Archivist Cloud Tasks invoker"

  depends_on = [google_project_service.apis]
}

resource "google_service_account_iam_member" "deployer_acts_as_worker" {
  service_account_id = google_service_account.worker.name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${local.deployer_email}"
}

# Creating a task with an OIDC token for the tasks account needs actAs on it, for the API and the worker only.
resource "google_service_account_iam_member" "worker_acts_as_tasks" {
  service_account_id = google_service_account.tasks.name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${google_service_account.worker.email}"
}

resource "google_service_account_iam_member" "runtime_acts_as_tasks" {
  service_account_id = google_service_account.tasks.name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${google_service_account.runtime.email}"
}

resource "google_project_iam_member" "worker_firestore" {
  project = var.project_id
  role    = "roles/datastore.user"
  member  = "serviceAccount:${google_service_account.worker.email}"

  condition {
    title      = "archivist-default-database"
    expression = "resource.name == \"projects/${var.project_id}/databases/(default)\""
  }

  depends_on = [google_firestore_database.default]
}

# The pin registry (#93) lets the ingest job read and write run pins before it prunes index versions.
resource "google_project_iam_member" "ingest_firestore" {
  project = var.project_id
  role    = "roles/datastore.user"
  member  = "serviceAccount:${google_service_account.ingest.email}"

  condition {
    title      = "archivist-default-database"
    expression = "resource.name == \"projects/${var.project_id}/databases/(default)\""
  }

  depends_on = [google_firestore_database.default]
}

resource "google_storage_bucket_iam_member" "worker_corpus_read" {
  bucket = google_storage_bucket.corpus.name
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${google_service_account.worker.email}"
}

resource "google_secret_manager_secret_iam_member" "worker_gemini" {
  secret_id = google_secret_manager_secret.gemini_api_key.secret_id
  project   = var.project_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.worker.email}"
}

resource "google_secret_manager_secret_iam_member" "worker_openrouter" {
  secret_id = google_secret_manager_secret.openrouter_api_key.secret_id
  project   = var.project_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.worker.email}"
}

# One stage in flight (design v2): one dispatch at a time. Retries are spaced beyond the lease (see worker_timing);
# the engine also reconciles lost work every 5 minutes, so a finite attempt count is safe.
resource "google_cloud_tasks_queue" "evaluation" {
  project  = var.project_id
  name     = local.queue_name
  location = var.region

  rate_limits {
    max_concurrent_dispatches = 1
    max_dispatches_per_second = 1
  }

  retry_config {
    max_attempts       = 10
    max_retry_duration = "0s"
    min_backoff        = "${var.tasks_retry_min_backoff_seconds}s"
    max_backoff        = "${var.tasks_retry_max_backoff_seconds}s"
    max_doublings      = 3
  }

  stackdriver_logging_config {
    sampling_ratio = 1.0
  }

  depends_on = [google_project_service.apis, terraform_data.worker_timing]
}

resource "google_cloud_tasks_queue_iam_member" "worker_enqueuer" {
  project  = var.project_id
  location = var.region
  name     = google_cloud_tasks_queue.evaluation.name
  role     = "roles/cloudtasks.enqueuer"
  member   = "serviceAccount:${google_service_account.worker.email}"
}

resource "google_cloud_tasks_queue_iam_member" "runtime_enqueuer" {
  project  = var.project_id
  location = var.region
  name     = google_cloud_tasks_queue.evaluation.name
  role     = "roles/cloudtasks.enqueuer"
  member   = "serviceAccount:${google_service_account.runtime.email}"
}

# Private service: no IAP, no public ingress. Only Google-internal callers in this project (Cloud Tasks) reach it, and
# only the tasks account may invoke it. Scale to zero; one instance, because every stage is serialised by the lease anyway.
resource "google_cloud_run_v2_service" "worker" {
  project             = var.project_id
  name                = local.worker_name
  location            = var.region
  ingress             = "INGRESS_TRAFFIC_INTERNAL_ONLY"
  deletion_protection = true

  template {
    service_account                  = google_service_account.worker.email
    timeout                          = "${var.worker_request_timeout_seconds}s"
    max_instance_request_concurrency = 4

    scaling {
      min_instance_count = 0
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

      dynamic "env" {
        for_each = local.worker_env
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

      # TCP, as for the API: the first apply runs a placeholder image and a missing credential must not fail a revision.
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

  # The deploy workflow rolls the image together with the worker command (the placeholder image of the first apply
  # has no uvicorn) and moves traffic. Terraform owns the environment, the timeout, the account and the scaling.
  lifecycle {
    ignore_changes = [
      template[0].containers[0].image,
      template[0].containers[0].command,
      template[0].containers[0].args,
      template[0].revision,
      template[0].labels,
      client,
      client_version,
      traffic,
    ]
  }

  depends_on = [
    google_project_service.apis,
    google_service_account_iam_member.deployer_acts_as_worker,
    google_secret_manager_secret_iam_member.worker_gemini,
    google_secret_manager_secret_iam_member.worker_openrouter,
    terraform_data.worker_timing,
  ]
}

# OIDC only: the queue's account is the single invoker. No allUsers, no allAuthenticatedUsers, no deployer, no owner.
resource "google_cloud_run_v2_service_iam_member" "worker_invoker" {
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.worker.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.tasks.email}"
}

# Stale heartbeat alert. The worker writes evaluation_worker/heartbeat (Firestore, not a metric) on every reconciliation, and
# the reconciliation task answers 204 every 5 minutes once a run exists. The request log carries that response, so a
# log-based counter of successful reconciliations is the observable heartbeat. Four missed slots (20 minutes) alert.
resource "google_logging_metric" "worker_heartbeat" {
  project = var.project_id
  name    = "evaluation_worker_heartbeat"
  filter  = <<-EOT
    resource.type="cloud_run_revision"
    resource.labels.service_name="${local.worker_name}"
    log_id("run.googleapis.com/requests")
    httpRequest.requestUrl=~"/internal/evaluation-reconcile$"
    httpRequest.status=204
  EOT

  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "INT64"
    unit        = "1"
  }

  depends_on = [google_project_service.apis]
}

resource "google_monitoring_notification_channel" "owner" {
  project      = var.project_id
  display_name = "Archibot owner"
  type         = "email"

  labels = {
    email_address = var.owner_email
  }

  depends_on = [google_project_service.apis]
}

resource "google_monitoring_alert_policy" "worker_heartbeat_stale" {
  project      = var.project_id
  display_name = "Evaluation worker heartbeat stale"
  combiner     = "OR"

  conditions {
    display_name = "No successful reconciliation for ${var.heartbeat_stale_minutes} minutes"

    condition_absent {
      filter   = "metric.type=\"logging.googleapis.com/user/${google_logging_metric.worker_heartbeat.name}\" AND resource.type=\"cloud_run_revision\""
      duration = "${var.heartbeat_stale_minutes * 60}s"

      aggregations {
        alignment_period   = "300s"
        per_series_aligner = "ALIGN_SUM"
      }
    }
  }

  notification_channels = [google_monitoring_notification_channel.owner.id]

  documentation {
    mime_type = "text/markdown"
    content   = "The evaluation worker has not completed a reconciliation (POST /internal/evaluation-reconcile, 204) recently, so runs may be stalled. See runbook section 10.8 (evaluation worker): check the queue, the worker logs and the evaluation_worker/heartbeat document."
  }

  depends_on = [google_project_service.apis]
}

output "evaluation_worker" {
  description = "Worker wiring for the runbook and the deploy workflow checks."
  value = {
    service                = local.worker_name
    url                    = local.worker_url
    queue                  = local.queue_name
    tasks_service_account  = google_service_account.tasks.email
    worker_service_account = google_service_account.worker.email
  }
}
