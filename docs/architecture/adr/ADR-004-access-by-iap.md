# ADR-004: Access by Google sign-in through IAP

## Identity and status

- ID: ADR-004-access-by-iap
- Owner: sf-architect-agent (author); decision: repository owner at the architecture gate
- Status: Accepted
- Decided by owner in chat, 2026-12-01 (relayed to the architect): Google sign-in through IAP, owner account only
- Architecture gate: the human decision on the PR head, recorded on the architecture PR, applies to the whole set
- Related: [SAD](../sad-archibot.md), BRD PR #2, UX PR #3, architecture PR #4, BR-008, BR-015, RK-A, UX-001

## Context

Approved inputs: BRD head `2279e1a76d9865d63e6d0b399831ed41c72191be`, UX head `23941092783f85e1b4f32ed6db7dcdf6f9842b73`, target gcp with Terraform.

The BRD recorded a private link with no sign-in (BR-015) and flagged the conflict with single-user use (BR-008, RK-A) for this gate. At this gate the owner chose Google sign-in through Identity-Aware Proxy, restricted to their own Google account. The app has no sign-in or account screens (UX-001).

## Supersession of the BRD text

The owner's decision here supersedes the BRD wording "private link, no sign-in" in BR-015, AC-019, A16 and RK-A, and satisfies AC-019 (which requires the owner decision at Architecture) by making the decision. The merged, approved BRD is not edited; this ADR and the SAD are the record. The merge decision can cite this section.

## Decision

Facts used (Cloud Run IAP documentation `run/docs/securing/identity-aware-proxy-cloud-run` and `iap/docs/custom-oauth-configuration`, checked by the coordinating agent on 2026-12-01): native Cloud Run IAP works for a project without an organisation and a personal @gmail.com account; it then needs a custom OAuth client and an External consent screen, because Google-managed OAuth clients serve only internal users of an organisation; Terraform cannot create the OAuth client in a project without an organisation; IAP cannot be enabled on both a load balancer and the service.

- Native IAP on the Cloud Run service (`iap_enabled = true` on `google_cloud_run_v2_service`), no load balancer.
- Owner bootstrap steps, once per project, holding `roles/iap.settingsAdmin` and `roles/oauthconfig.editor`: configure an External OAuth consent screen; create the IAP OAuth client in the console ("Auto generate credentials" is acceptable); add the client secret as a version of Secret Manager `iap-oauth-client-secret`; set the Terraform variable `iap_oauth_client_id`.
- Terraform `google_iap_settings` points IAP at that client. The secret is passed through a write-only or ephemeral argument if the provider offers one for that field (checked at implementation); otherwise it is stored in Terraform state, protected by the private, versioned state bucket.
- `google_iap_web_cloud_run_service_iam_member` grants `roles/iap.httpsResourceAccessor` to `user:${var.owner_email}` (Terraform variable, never hard-coded) and to the environment's CI deployer service account (smoke test). `roles/run.invoker` only for `service-<PROJECT_NUMBER>@gcp-sa-iap.iam.gserviceaccount.com`. No `allUsers` binding.
- The app checks `X-Goog-Authenticated-User-Email` against `ALLOWED_PRINCIPALS` from Terraform and returns 403 otherwise (guard against IAM misconfiguration). The API accepts only JSON and rejects foreign `Origin` headers (CSRF through the IAP session).

## Alternatives and consequences

- Revocable secret link and cookie (earlier proposal): no sign-in, but possession of the link is full access. Rejected by the owner.
- External HTTPS load balancer with serverless NEG and IAP: not needed, since native IAP supports the owner's account; it would add a forwarding rule cost. Rejected.
- Google-managed OAuth client: works only for internal users of an organisation. Not applicable.
- Consequences: RK-A is closed; only the owner and the CI deployer SA can reach the app. Access depends on the owner's Google account security. The OAuth client is a manual console artefact outside Terraform; losing it means recreating it and updating the secret and variable. The client secret may sit in Terraform state. IAP pricing was not checked (SAD open question).

## Verification and approval

Verified as listed in the SAD test strategy (unauthenticated redirect to Google sign-in, second account refused, IAM shows only the IAP service agent as invoker). Applicable decision: the human architecture decision on the architecture PR head.
