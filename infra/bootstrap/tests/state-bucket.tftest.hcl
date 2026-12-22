# Needs Terraform 1.11 or newer: `override_during = plan` in mock_provider overrides is not supported earlier.
# Covers #129 (ADR-012 (bootstrap), bootstrap-apply-design.md section 2.1): state bucket protection and
# plan-prefix lifecycle backstop. Provider is mocked; nothing is planned against GCP.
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

# AC-2: plan-prefix rules plus the unchanged 30 day rule for all other prefixes.
run "state_bucket_lifecycle_rules" {
  command = plan

  assert {
    condition     = length(google_storage_bucket.state.lifecycle_rule) == 3
    error_message = "The state bucket must have exactly three lifecycle rules."
  }

  assert {
    condition = length([
      for r in google_storage_bucket.state.lifecycle_rule : r
      if one(r.condition).days_since_noncurrent_time == 30 && length(coalesce(one(r.condition).matches_prefix, [])) == 0 && one(r.action).type == "Delete"
    ]) == 1
    error_message = "The 30 day noncurrent rule without a prefix must remain."
  }

  assert {
    condition = length([
      for r in google_storage_bucket.state.lifecycle_rule : r
      if one(r.condition).age == 1 && one(r.condition).with_state == "LIVE" && one(r.action).type == "Delete" &&
      toset(coalesce(one(r.condition).matches_prefix, [])) == toset(["bootstrap-plans/"])
    ]) == 1
    error_message = "Live objects under bootstrap-plans/ must be deleted at age 1 day, for that prefix only."
  }

  assert {
    condition = length([
      for r in google_storage_bucket.state.lifecycle_rule : r
      if one(r.condition).days_since_noncurrent_time == 1 && one(r.action).type == "Delete" &&
      toset(coalesce(one(r.condition).matches_prefix, [])) == toset(["bootstrap-plans/"])
    ]) == 1
    error_message = "Noncurrent versions under bootstrap-plans/ must be deleted 1 day after becoming noncurrent."
  }
}

# AC-3: the existing bucket keeps its in-place attributes (a lifecycle-rule-only change).
run "state_bucket_other_attributes_unchanged" {
  command = plan

  assert {
    condition = (
      google_storage_bucket.state.name == "dev-archibot-tfstate" &&
      one(google_storage_bucket.state.versioning).enabled &&
      google_storage_bucket.state.uniform_bucket_level_access &&
      google_storage_bucket.state.public_access_prevention == "enforced" &&
      !google_storage_bucket.state.force_destroy
    )
    error_message = "Only the lifecycle rules may change on the state bucket."
  }
}
