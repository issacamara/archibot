# ADR-011 Archibot identity and repository cutover

Proposed for [issue #72](https://github.com/issacamara/archivist/issues/72), based on development commit `7356639fff74ea787588d271a2f861db01c2e85d`. This amends the repository identity in [ADR-005](ADR-005-terraform-projects-state-and-identity.md).

## Decision

Use **Archibot** in user-facing project references, `issacamara/archibot` on GitHub, and `archibot` for the primary checkout. Set the GCP display names to **Archibot Development** and **Archibot Production**. Preserve the project IDs `dev-archibot` and `prod-archibot`, their `*-tfstate` buckets, backend prefixes, and deployed resource identifiers. Keep historical references where they identify an existing artifact or resource.

The active development GitHub OIDC provider matches `issacamara/archivist`. The Terraform planner and deployer bindings also key off that slug. No production Workload Identity Federation pool was visible during the preflight. Confirm that status before cutover. If production bootstrap has not run, use the updated configuration when that separately authorized bootstrap takes place.

Bind Workload Identity Federation to GitHub's OIDC `repository_id` and `repository_owner_id` claims. GitHub reports repository ID `1477144548` and owner ID `7272287`. Match both claims in the provider condition to reject other repositories and keep the restriction in effect if the repository is transferred. The existing pool and provider IDs and service account emails stay in place. The new planner principal set matches the repository ID across refs. The new deployer principal set matches repository ID plus the environment ref, `refs/heads/development` or `refs/heads/main`. Preserve the existing GitHub workflow trigger and fork restrictions. Keep numeric IDs as explicit Terraform inputs, with the reviewed values shown in this project's environment examples.

## Cutover

1. Verify GitHub repository and owner IDs, destination slug availability, open PRs and running Actions jobs. Inventory every configured environment's providers, planner and deployer bindings, repository variables and exact Terraform bootstrap state location. Verify the primary checkout, its linked worktrees and destination path before moving it. Plan an owner maintenance window for the rename and avoid starting a deployment during it.
2. In `infra/bootstrap`, add the ID and ID/ref mappings while retaining the old mappings. Change the provider condition to require the two IDs, and add separate ID-based IAM members alongside the existing members. The owner reviews and applies a saved bootstrap plan using the existing state and state locking. Proceed only if the plan is limited to the intended provider update and member additions. Keep the plan and state backup private. The current Actions Terraform plan covers `infra/app`, so it cannot substitute for this bootstrap plan.
3. Wait for IAM propagation, then compare the live provider and account policies with the plan. Apply a second reviewed bootstrap plan removing only the two old slug-based member bindings and their unused provider mappings. Verify fresh planner and authorized deployer authentication with the old slug still in place. Exercise a same-repository Terraform plan and use an authentication-only check on the allowed deployment branch, avoiding a production deploy just for verification. Verify that a wrong repository, wrong owner, or wrong deploy branch cannot satisfy the relevant predicates. Repeat for every already-bootstrapped environment.
4. Rename the GitHub repository. Confirm the repository and owner IDs, default branch, branch rules, Actions variables and open PRs. Run fresh Actions checks under the new slug, including the planner's Terraform plan and the deployer authentication check. A skipped plan does not satisfy this check. Verify the old slug is absent from the current trust configuration.
5. Update documentation and name references through the normal PR gates. Use the new canonical origin URL locally. Close or rebind tools that use the old path, move the primary checkout after confirming the destination is free, then repair and verify linked worktree pointers with Git. Reopen the project at the new path. The owner can update the GCP display names in project settings as separate metadata edits, and verify the IDs and state bucket locations afterward.

[Cutover activity](../archibot-cutover.puml) · [Interactive diagram](../archibot-cutover.archify.html) · [Validation receipt](../archibot-cutover.archify.finalize-summary.json)

## Recovery

If authentication fails before the GitHub rename, pause the cutover. Review and apply a rollback plan restoring the prior provider condition, mappings and members against the same bootstrap state. Verify the old slug works before resuming. If authentication fails after the rename, pause promotion and diagnose provider claims, service-account members and workflow configuration. If recovery requires reverting the slug, confirm the old slug is available before reverting and keep the ID-based trust where it is working. Restore the directory and origin only if necessary, repairing the worktree pointers after a move. A display-name failure can be retried or rolled back independently.

## Acceptance evidence

| Criterion | Verification |
| --- | --- |
| AC-1 Canonical GitHub and local identity | GitHub shows `issacamara/archibot` with the same numeric IDs. `git remote get-url origin` points to the new slug, `git ls-remote origin` succeeds, and `git worktree list` plus `git status` from each checkout verify repaired links. |
| AC-2 Federation survives the rename | Record the reviewed bootstrap plans, provider and binding inspection, a successful Actions planner run and branch-authorized deployer authentication before and after rename. Record the negative claim/ref checks. Record production as pending bootstrap if inapplicable. |
| AC-3 Cloud and state identity | Verify both project display names, unchanged project IDs and state backends, and bootstrap plans free of unrelated changes or resource replacements. |
| AC-4 Versioned references and checks | Review the rename diff for labels, canonical links and workflow callers. Verify tests, lint, build and security checks against the implementation PR head. |
