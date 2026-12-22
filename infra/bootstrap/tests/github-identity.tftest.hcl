# Needs Terraform 1.11 or newer: `override_during = plan` in mock_provider overrides is not supported earlier.
mock_provider "google" {
  override_resource {
    override_during = plan
    target          = google_iam_workload_identity_pool.github
    values          = { name = "projects/123/locations/global/workloadIdentityPools/github" }
  }
  override_resource {
    override_during = plan
    target          = google_service_account.deployer
    values          = { name = "projects/test-project/serviceAccounts/deployer@test-project.iam.gserviceaccount.com" }
  }
  override_resource {
    override_during = plan
    target          = google_service_account.planner
    values          = { name = "projects/test-project/serviceAccounts/planner@test-project.iam.gserviceaccount.com" }
  }
}

variables {
  project_id                 = "dev-archibot"
  environment                = "dev"
  github_repository_id       = "1477144548"
  github_repository_owner_id = "7272287"
  billing_account_id         = "XXXXXX-XXXXXX-XXXXXX"
}

run "retain_existing_development_grants_during_cutover" {
  command = plan

  variables {
    retain_legacy_github_bindings = true
  }

  assert {
    condition     = google_iam_workload_identity_pool_provider.github.attribute_condition == "assertion.repository_id == \"1477144548\" && assertion.repository_owner_id == \"7272287\""
    error_message = "The provider must require the repository ID and owner ID even during cutover."
  }

  assert {
    condition = (
      google_iam_workload_identity_pool_provider.github.attribute_mapping["attribute.repository_id_ref"] == "assertion.repository_id + \"/\" + assertion.ref" &&
      google_iam_workload_identity_pool_provider.github.attribute_mapping["attribute.repository"] == "assertion.repository"
    )
    error_message = "Cutover must add the stable ID/ref mapping while retaining the slug mapping."
  }

  assert {
    condition = (
      endswith(google_service_account_iam_member.planner_wif[0].member, "/attribute.repository/issacamara/archivist") &&
      endswith(google_service_account_iam_member.deployer_wif[0].member, "/attribute.repository_ref/issacamara/archivist/refs/heads/development") &&
      endswith(google_service_account_iam_member.planner_wif_by_id.member, "/attribute.repository_id/1477144548") &&
      endswith(google_service_account_iam_member.deployer_wif_by_id.member, "/attribute.repository_id_ref/1477144548/refs/heads/development")
    )
    error_message = "Both sets of development grants must preserve planner access and the deployer branch restriction."
  }
}

run "production_uses_only_stable_grants_by_default" {
  command = plan

  variables {
    project_id  = "prod-archibot"
    environment = "prod"
  }

  assert {
    condition = (
      !contains(keys(google_iam_workload_identity_pool_provider.github.attribute_mapping), "attribute.repository") &&
      !contains(keys(google_iam_workload_identity_pool_provider.github.attribute_mapping), "attribute.repository_ref") &&
      length(google_service_account_iam_member.planner_wif) == 0 &&
      length(google_service_account_iam_member.deployer_wif) == 0
    )
    error_message = "Default bootstrap must exclude slug-based mappings and grants."
  }

  assert {
    condition     = endswith(google_service_account_iam_member.deployer_wif_by_id.member, "/attribute.repository_id_ref/1477144548/refs/heads/main")
    error_message = "Production deployer authentication must be restricted to main."
  }
}

run "reject_non_numeric_identity_inputs" {
  command = plan

  variables {
    github_repository_id       = "issacamara/archibot"
    github_repository_owner_id = "0"
  }

  expect_failures = [var.github_repository_id, var.github_repository_owner_id]
}
