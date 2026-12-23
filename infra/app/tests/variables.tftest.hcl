# Offline boundary tests for the tuning variables and the service env (#47).
# Run: terraform init -backend=false && terraform test  (needs Terraform >= 1.7, mock providers).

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

run "defaults_wire_the_service_env" {
  command = plan

  assert {
    condition = alltrue([
      anytrue([for e in google_cloud_run_v2_service.web.template[0].containers[0].env : e.name == "ASK_MIN_SCORE" && e.value == "0.3"]),
      anytrue([for e in google_cloud_run_v2_service.web.template[0].containers[0].env : e.name == "ASK_TOP_K" && e.value == "8"]),
      anytrue([for e in google_cloud_run_v2_service.web.template[0].containers[0].env : e.name == "GOOGLE_CLOUD_PROJECT" && e.value == "dev-archivist"]),
    ])
    error_message = "service env must carry ASK_MIN_SCORE=0.3, ASK_TOP_K=8 and GOOGLE_CLOUD_PROJECT."
  }
}

run "overrides_reach_the_service_env" {
  command = plan
  variables {
    ask_min_score = 0.45
    ask_top_k     = 12
  }

  assert {
    condition = alltrue([
      anytrue([for e in google_cloud_run_v2_service.web.template[0].containers[0].env : e.name == "ASK_MIN_SCORE" && e.value == "0.45"]),
      anytrue([for e in google_cloud_run_v2_service.web.template[0].containers[0].env : e.name == "ASK_TOP_K" && e.value == "12"]),
    ])
    error_message = "overrides must be written to the service env."
  }
}

run "min_score_bounds_accepted" {
  command = plan
  variables {
    ask_min_score = 0
  }
}

run "min_score_upper_bound_accepted" {
  command = plan
  variables {
    ask_min_score = 1
  }
}

run "min_score_below_zero_rejected" {
  command = plan
  variables {
    ask_min_score = -0.01
  }
  expect_failures = [var.ask_min_score]
}

run "min_score_above_one_rejected" {
  command = plan
  variables {
    ask_min_score = 1.01
  }
  expect_failures = [var.ask_min_score]
}

run "top_k_bounds_accepted" {
  command = plan
  variables {
    ask_top_k = 1
  }
}

run "top_k_upper_bound_accepted" {
  command = plan
  variables {
    ask_top_k = 20
  }
}

run "top_k_zero_rejected" {
  command = plan
  variables {
    ask_top_k = 0
  }
  expect_failures = [var.ask_top_k]
}

run "top_k_above_twenty_rejected" {
  command = plan
  variables {
    ask_top_k = 21
  }
  expect_failures = [var.ask_top_k]
}

run "top_k_fraction_rejected" {
  command = plan
  variables {
    ask_top_k = 2.5
  }
  expect_failures = [var.ask_top_k]
}

# ADR-009 / #58: output.service_runtime is the single source the deploy workflow rolls onto the candidate.
run "service_runtime_without_secrets" {
  command = plan

  assert {
    condition = alltrue([
      output.service_runtime.env["ASK_TOP_K"] == "8",
      output.service_runtime.env["ALLOWED_PRINCIPALS"] == "owner@example.com,deployer@dev-archivist.iam.gserviceaccount.com",
      output.service_runtime.env["GOOGLE_CLOUD_PROJECT"] == "dev-archivist",
      length(output.service_runtime.secrets) == 0,
    ])
    error_message = "service_runtime must carry the env (with the comma-joined principals) and no secrets before secrets_ready."
  }
}

run "service_runtime_with_secrets_gemini" {
  command = plan
  variables {
    secrets_ready = true
  }

  assert {
    condition     = length(output.service_runtime.secrets) == 1 && output.service_runtime.secrets["GEMINI_API_KEY"] == "gemini-api-key"
    error_message = "secrets_ready must map GEMINI_API_KEY to the gemini secret id (not the openrouter one)."
  }
}

run "service_runtime_with_secrets_openrouter" {
  command = plan
  variables {
    secrets_ready = true
    model_backend = "openrouter"
  }

  assert {
    condition = alltrue([
      length(output.service_runtime.secrets) == 1,
      output.service_runtime.secrets["OPENROUTER_API_KEY"] == "openrouter-api-key",
      output.service_runtime.env["MODEL_BACKEND"] == "openrouter",
    ])
    error_message = "the openrouter backend must map OPENROUTER_API_KEY to the openrouter secret id."
  }
}

run "public_service_is_named_archibot" {
  command = plan

  assert {
    condition     = google_cloud_run_v2_service.web.name == "archibot"
    error_message = "The public Cloud Run service must be named archibot (BR-023)."
  }
}
