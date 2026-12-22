# Durable worker implementation notes (issue #96)

Implements the execution half of [design v2](design-v2.md) and the private worker in [contracts](contracts.md) (BR-019, BR-022, evaluation ADR-012). Code: `archivist/engine.py` (dispatch, leases, controls, recovery), `archivist/stages.py` (answer and judge stages), `archivist/cloudtasks.py` (queue client), `archivist/worker_app.py` (private HTTP surface). No public `/api` contract, OpenAPI or generated-type change in #96: the owner endpoints that call the controls are #97 (now implemented), and the queue, worker service and IAM are #101.

## Dispatch and leases
- Each checkpoint (a saved attempt) records the next **intent** (`item`, `stage`, `dispatch revision`, optional `not_before`) on the run document in the same transaction. The task is sent after commit as `eval-{run}-{revision}`; Cloud Tasks treats a repeated name as created. A failed send leaves the intent unsent for `dispatch` or reconciliation.
- `POST /internal/evaluation-stage` accepts a queue OIDC token only (audience = the worker URL, email = the queue service account). It acknowledges (204) duplicate, stale, paused, cancelled, completed and deleted work without a provider call, and asks for a retry (503) while the stage is leased, a wake is early or infrastructure fails.
- The lease (token, stage, expiry, `call_started`) is taken in one transaction; one question is in flight per run. Every checkpoint is fenced by the token (`StaleWrite` otherwise) and by the item revision. Before each external attempt the engine rechecks the owner's controls, reserves a UTC counter slot (`quota.UsageCounters`, evaluation cap 150 of 200) and marks `call_started`. No transaction is open during a provider call.

## Lifecycle
`runs.TRANSITIONS` is the only lifecycle table (enforced by `set_state` and the engine): queued and running reach every state; paused reaches queued, running or cancelled; waiting reaches running, paused or cancelled; completed and cancelled never restart; completed_with_errors reaches queued only (explicit retry). One active run per owner. A terminal run keeps the slot while a request is in flight.

| Control | Effect |
|---|---|
| pause | Holds the run. The stage in flight finishes and is saved; the next intent is kept and nothing is sent until resume. A second attempt of a fallback chain is not started. |
| resume | Paused to running under a new revision. A run waiting for quota is not woken early (no money or quota is spent to bypass a wait). |
| cancel | Permanent. The outstanding result is accepted once; unfinished stages become `unprocessed`; the slot frees when the lease clears. |
| retry | Re-queues failed or pending stages only (`item.parked`), including `uncertain_attempt`; a completed_with_errors run reacquires the slot. Successful stages are never repeated. |

## Pending outcomes and recovery
- An item whose judge or answer records an error attempt is **parked** and the run moves to the next item: `no_independent_judge`, `judge_failed`, `missing_index`, `missing_passage`, `not_independent` (judge) and `missing_index`, `no_eligible_model`, `retrieval_failed`, `generation_failed`, `generation_rejected` (answer). At the end the run is `completed_with_errors` until the owner retries.
- `QuotaExhausted` waits for the next UTC reset plus 5 s; `ProviderQuota` (no reset known) uses bounded backoff 15 min doubling to 6 h, reset by a success. Both save the stage and schedule a new revision with `schedule_time`; the wake rechecks controls.
- A lease that outlives its request is recovered by the next delivery or the recurring reconciliation task. If a call had started the attempt is flagged `uncertain_attempt` and parked (exactly-once billing cannot be guaranteed); otherwise the same stage is dispatched again.
- Reconciliation (`POST /internal/evaluation-reconcile`) schedules its successor first (`eval-reconcile-{slot}`), recovers leases, sends unsent intents, replaces a task that never ran after one hour, and writes `evaluation_worker/heartbeat` (the stale-heartbeat alert is Terraform, #101).

## Configuration and deployment (issue #101)
`WORKER_URL`, `TASKS_SERVICE_ACCOUNT`, `GOOGLE_CLOUD_PROJECT`, `TASKS_LOCATION`, `TASKS_QUEUE`, `CORPUS_BUCKET`, `ALLOWED_PRINCIPALS`, `ASK_DAILY_LIMIT`, `EVALUATION_DAILY_LIMIT` and the model backend variables are set by Terraform (`infra/app/worker.tf`). Start command: `uvicorn --factory archivist.worker_app:create_app` (set by the deploy workflow `worker` job, because the first apply runs a placeholder image).

- **Private, OIDC only.** Cloud Run ingress is internal only, IAP is off, and the single `roles/run.invoker` member is the queue account `archivist-tasks`, whose token audience is the worker URL (deterministic `https://archivist-worker-<project number>.<region>.run.app`). The worker also verifies the token itself. Denied-call checks run in the deploy workflows and in `tests/test_deploy_worker.py`.
- **Scaling.** min 0, max 1 instance, concurrency 4. This is configuration: reconciliation reschedules itself every 5 minutes unconditionally once any run was dispatched (it is also what keeps the heartbeat metric reporting), so after the first run the worker is typically warm, not at zero instances. Cost stays low (per-request billing). Making reconciliation stop when no run is active would let it scale to zero but would trip the absence alert while idle, so it was not done; the observed instance count is to be recorded after the first deploy.
- **Lease and timeouts.** The 600 s lease (`LEASE_TTL_S`) is not renewed during a provider call. Cloud Run request timeout 540 s < lease 600 s < Cloud Tasks minimum retry spacing 660 s. Terraform preconditions and `tests/test_infra_worker_contract.py` enforce the order and equality with `LEASE_TTL_S`. The queue cannot set the per-task dispatch deadline: `archivist/cloudtasks.py` sets `dispatchDeadline` to 570 s on every task (above the Cloud Run timeout, below the lease).
- **Queue.** One concurrent dispatch, 1 per second, 10 attempts, backoff 660 s doubling three times up to 3600 s; the engine reconciles lost work every 5 minutes, so exhausted retries do not lose runs.
- **Heartbeat alert.** A log-based metric counts 204 answers of `/internal/evaluation-reconcile`; absence for 20 minutes emails the owner (runbook 10.8). That an environment that never dispatched a run raises no alert is unverified.
- **IAM.** Worker account: `roles/datastore.user` (default database), corpus read, model-key secret access, `roles/cloudtasks.enqueuer` on the queue, `roles/iam.serviceAccountUser` on the tasks account. The API runtime account gets the enqueuer and actAs rights to create tasks. The ingest job gets `roles/datastore.user` (default database) so index pruning can read and claim pins (#93).

## Visuals
`sequence-evaluation.puml` gains the reconciliation loop. The component, class and deployment diagrams already show the worker, queue, leases and checkpoints. Archify is not installed in this environment, so no generated outputs were refreshed (recorded as a gap on the PR). The `deployment-archivist.archify.*` outputs are marked stale in `docs/architecture/deployment-archivist.archify.STALE.md`.
