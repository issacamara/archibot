# Offline plan tests for the evaluation worker, queue and safeguards (#101). Same setup as variables.tftest.hcl.
# Run: terraform init -backend=false && terraform test

mock_provider "google" {
  mock_data "google_project" {
    defaults = {
      number = "123456789012"
    }
  }
  mock_data "google_secret_manager_secret_version" {
    defaults = {
      secret_data = "x"
    }
  }
}
mock_provider "google-beta" {}

variables {
  project_id  = "dev-archivist"
  environment = "dev"
  owner_email = "owner@example.com"
  image       = "europe-west1-docker.pkg.dev/dev-archivist/archivist/app:x"
}

run "worker_is_private_scale_to_zero_with_oidc_only_invoker" {
  command = plan

  assert {
    condition = alltrue([
      google_cloud_run_v2_service.worker.ingress == "INGRESS_TRAFFIC_INTERNAL_ONLY",
      google_cloud_run_v2_service.worker.iap_enabled == null || google_cloud_run_v2_service.worker.iap_enabled == false,
      google_cloud_run_v2_service.worker.template[0].scaling[0].min_instance_count == 0,
      google_cloud_run_v2_service.worker.template[0].scaling[0].max_instance_count == 1,
      google_cloud_run_v2_service.worker.deletion_protection == true,
    ])
    error_message = "the worker must be internal-only, scale to zero and deletion protected."
  }

  assert {
    condition = alltrue([
      google_cloud_run_v2_service_iam_member.worker_invoker.role == "roles/run.invoker",
      startswith(google_cloud_run_v2_service_iam_member.worker_invoker.member, "serviceAccount:"),
    ])
    error_message = "the worker must have one service account invoker (the queue account; tests/test_infra_worker_contract.py pins which)."
  }
}

run "worker_env_carries_the_contract" {
  command = plan

  assert {
    condition = alltrue([
      anytrue([for e in google_cloud_run_v2_service.worker.template[0].containers[0].env : e.name == "WORKER_URL" && e.value == "https://archivist-worker-123456789012.europe-west1.run.app"]),
      anytrue([for e in google_cloud_run_v2_service.worker.template[0].containers[0].env : e.name == "TASKS_QUEUE" && e.value == "archivist-evaluation"]),
      anytrue([for e in google_cloud_run_v2_service.worker.template[0].containers[0].env : e.name == "TASKS_LOCATION" && e.value == "europe-west1"]),
      anytrue([for e in google_cloud_run_v2_service.worker.template[0].containers[0].env : e.name == "GOOGLE_CLOUD_PROJECT" && e.value == "dev-archivist"]),
      anytrue([for e in google_cloud_run_v2_service.worker.template[0].containers[0].env : e.name == "EVALUATION_DAILY_LIMIT" && e.value == "150"]),
      anytrue([for e in google_cloud_run_v2_service.worker.template[0].containers[0].env : e.name == "ALLOWED_PRINCIPALS" && startswith(e.value, "owner@example.com,")]),
      anytrue([for e in google_cloud_run_v2_service.worker.template[0].containers[0].env : e.name == "CORPUS_BUCKET"]),
      anytrue([for e in google_cloud_run_v2_service.worker.template[0].containers[0].env : e.name == "TASKS_SERVICE_ACCOUNT"]),
    ])
    error_message = "the worker env must carry WORKER_URL, TASKS_*, GOOGLE_CLOUD_PROJECT, CORPUS_BUCKET, ALLOWED_PRINCIPALS and EVALUATION_DAILY_LIMIT."
  }
}

run "api_env_dispatches_to_the_same_queue" {
  command = plan

  assert {
    condition = alltrue([
      output.service_runtime.env["WORKER_URL"] == "https://archivist-worker-123456789012.europe-west1.run.app",
      output.service_runtime.env["TASKS_QUEUE"] == "archivist-evaluation",
      output.service_runtime.env["EVALUATION_DAILY_LIMIT"] == "150",
    ])
    error_message = "the API service env must carry the queue wiring and the evaluation limit."
  }
}

run "timing_defaults_fit_the_lease" {
  command = plan

  assert {
    condition = alltrue([
      google_cloud_run_v2_service.worker.template[0].timeout == "540s",
      google_cloud_tasks_queue.evaluation.retry_config[0].min_backoff == "660s",
      google_cloud_tasks_queue.evaluation.rate_limits[0].max_concurrent_dispatches == 1,
    ])
    error_message = "request timeout 540 s must be below the 600 s lease and the retry spacing 660 s above it."
  }
}

run "request_timeout_at_the_lease_is_rejected" {
  command = plan
  variables {
    worker_request_timeout_seconds = 600
  }
  expect_failures = [terraform_data.worker_timing]
}

run "request_timeout_above_the_lease_is_rejected" {
  command = plan
  variables {
    worker_request_timeout_seconds = 900
  }
  expect_failures = [terraform_data.worker_timing]
}

run "retry_spacing_at_the_lease_is_rejected" {
  command = plan
  variables {
    tasks_retry_min_backoff_seconds = 600
  }
  expect_failures = [terraform_data.worker_timing]
}

run "retry_max_below_min_is_rejected" {
  command = plan
  variables {
    tasks_retry_max_backoff_seconds = 100
  }
  expect_failures = [terraform_data.worker_timing]
}

run "evaluation_limit_above_the_total_is_rejected" {
  command = plan
  variables {
    ask_daily_limit        = 100
    evaluation_daily_limit = 150
  }
  expect_failures = [terraform_data.worker_timing]
}

run "heartbeat_alert_threshold_bounds" {
  command = plan
  variables {
    heartbeat_stale_minutes = 10
  }
  expect_failures = [var.heartbeat_stale_minutes]
}

run "ingest_job_can_use_the_pin_registry" {
  command = plan

  assert {
    condition = alltrue([
      google_project_iam_member.ingest_firestore.role == "roles/datastore.user",
      strcontains(google_project_iam_member.ingest_firestore.condition[0].expression, "databases/(default)"),
    ])
    error_message = "the ingest account needs datastore.user on the default database only."
  }
}

run "heartbeat_alert_is_an_absence_alert_on_the_log_metric" {
  command = plan

  assert {
    condition = alltrue([
      google_monitoring_alert_policy.worker_heartbeat_stale.conditions[0].condition_absent[0].duration == "1200s",
      strcontains(google_monitoring_alert_policy.worker_heartbeat_stale.conditions[0].condition_absent[0].filter, "evaluation_worker_heartbeat"),
      strcontains(google_logging_metric.worker_heartbeat.filter, "/internal/evaluation-reconcile"),
    ])
    error_message = "the stale heartbeat alert must watch successful reconciliations for 20 minutes."
  }
}
