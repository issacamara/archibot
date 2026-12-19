#!/usr/bin/env bash
# Plan step of .github/workflows/terraform-plan.yml, kept in a file so it can be tested offline
# (tests/ci/test_terraform_plan_script.py runs it with a fake terraform binary).
#
#   terraform-plan.sh run     plan infra/app and write $OUT_DIR/plan-$TF_ENV.md; exit code is the plan's
#   terraform-plan.sh notice  if no plan markdown exists, write a FAILED one naming the failed steps
#
# Env: TF_ENV PROJECT_ID OWNER_EMAIL EXTRA_VARS OUT_DIR RUNNER_TEMP GITHUB_STEP_SUMMARY
#      TERRAFORM (binary, default terraform) APP_DIR (default infra/app) STEP_OUTCOMES ("auth=failure ...")
set -euo pipefail

TERRAFORM="${TERRAFORM:-terraform}"
APP_DIR="${APP_DIR:-infra/app}"
limit=40000
out="${OUT_DIR:?}/plan-${TF_ENV:?}.md"
mkdir -p "$OUT_DIR"

# Redact secrets and emails, neutralise fences and mentions so output cannot break out of the comment.
# shellcheck disable=SC2016 # backticks in the sed pattern are literal
sanitize() {
  sed -E \
    -e '/-----BEGIN [A-Z ]*PRIVATE KEY-----/,/-----END [A-Z ]*PRIVATE KEY-----/s/.*/[REDACTED PRIVATE KEY]/' \
    -e 's/AIza[0-9A-Za-z_-]{30,}/[REDACTED]/g' \
    -e 's/GOCSPX-[0-9A-Za-z_-]+/[REDACTED]/g' \
    -e 's/ya29\.[0-9A-Za-z_.-]+/[REDACTED]/g' \
    -e 's/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/[REDACTED EMAIL]/g' \
    -e 's/((secret|password|passwd|token|private_key|api_key|client_secret)[A-Za-z_]*"?[[:space:]]*[:=][[:space:]]*).*/\1[REDACTED]/I' \
    -e 's/```/` ` `/g' \
    -e 's/@/(at)/g'
}

notice() {
  [ -e "$out" ] && return 0
  local failed="" kv
  for kv in ${STEP_OUTCOMES:-}; do
    [ "${kv#*=}" = "failure" ] && failed="$failed ${kv%%=*}"
  done
  {
    printf '### Terraform plan: %s\n\n' "$TF_ENV"
    printf '> **FAILED before a plan was produced.** Failed step(s):%s. See the workflow run log (no plan output is shown here).\n' "${failed:- unknown}"
  } > "$out"
}

run() {
  # The planner SA has roles/viewer plus a minimal read role and must not read Secret Manager data.
  # secrets_ready and iap_oauth_client_id are therefore forced off so no secret version data source is
  # evaluated. Extra non-secret overrides (for example model ids) come from <ENV>_TF_EXTRA_VARS (JSON object).
  local extra="${EXTRA_VARS:-}"
  [ -n "$extra" ] || extra='{}'
  jq -n --argjson extra "$extra" --arg p "$PROJECT_ID" --arg e "$TF_ENV" --arg o "$OWNER_EMAIL" \
    '$extra + {project_id: $p, environment: $e, owner_email: $o, secrets_ready: false, iap_oauth_client_id: ""}' \
    > "$RUNNER_TEMP/plan.tfvars.json"

  cd "$APP_DIR"
  "$TERRAFORM" init -backend-config="env/${TF_ENV}.backend.hcl" -input=false

  local rc
  set +e
  # Speculative: no state lock, so a plan can never block or race an apply (ADR-005).
  "$TERRAFORM" plan -lock=false -input=false -no-color -out="$RUNNER_TEMP/tfplan" \
    -var-file="$RUNNER_TEMP/plan.tfvars.json" > "$RUNNER_TEMP/plan.raw" 2>&1
  rc=$?
  set -e

  if [ "$rc" -ne 0 ]; then
    sanitize < "$RUNNER_TEMP/plan.raw" | tail -c "$limit" > "$RUNNER_TEMP/plan.txt"
    {
      printf '### Terraform plan: %s\n\n> **FAILED** (exit %s). The check fails until the plan succeeds.\n\n' "$TF_ENV" "$rc"
      printf '<details open><summary>Error output (redacted, last %s characters)</summary>\n\n```text\n' "$limit"
      cat "$RUNNER_TEMP/plan.txt"
      printf '\n```\n</details>\n'
    } > "$out"
    echo "::group::terraform plan output (redacted)"; cat "$RUNNER_TEMP/plan.txt"; echo "::endgroup::"
    exit "$rc"
  fi

  "$TERRAFORM" show -json "$RUNNER_TEMP/tfplan" > "$RUNNER_TEMP/plan.json"
  "$TERRAFORM" show -no-color "$RUNNER_TEMP/tfplan" | sanitize > "$RUNNER_TEMP/plan.txt"
  echo "::group::terraform plan (redacted)"; cat "$RUNNER_TEMP/plan.txt"; echo "::endgroup::"

  # Only addresses and counts are taken from the JSON; no attribute values are ever printed from it.
  # google_iap_settings.app exists only when secrets_ready is true; this plan forces it false, so a delete
  # of it is an artifact of the speculative inputs, not a real destroy. It is reported separately.
  jq -r '
    def gated: .address | test("^google_iap_settings\\.app(\\[|$)");
    [.resource_changes[]? | select(.change.actions != ["no-op"] and .change.actions != ["read"])] as $c
    | ($c | map(select(.change.actions == ["delete"] and (gated | not)))) as $del
    | ($c | map(select(.change.actions | length == 2))) as $rep
    | {
        add: ($c | map(select(.change.actions == ["create"])) | length),
        change: ($c | map(select(.change.actions == ["update"])) | length),
        destroy: ($del | length),
        replace: ($rep | length),
        lines: (($del | map("- `\(.address)` (destroy)")) + ($rep | map("- `\(.address)` (replace)")) | join("\n")),
        gated: ($c | map(select(gated and .change.actions == ["delete"]) | "- `\(.address)`") | join("\n"))
      }' "$RUNNER_TEMP/plan.json" > "$RUNNER_TEMP/summary.json"

  local add chg des rep gated
  add=$(jq -r .add "$RUNNER_TEMP/summary.json"); chg=$(jq -r .change "$RUNNER_TEMP/summary.json")
  des=$(jq -r .destroy "$RUNNER_TEMP/summary.json"); rep=$(jq -r .replace "$RUNNER_TEMP/summary.json")
  gated=$(jq -r .gated "$RUNNER_TEMP/summary.json" | sanitize)
  {
    printf '### Terraform plan: %s\n\n' "$TF_ENV"
    # shellcheck disable=SC2016 # backticks are literal Markdown
    printf '**%s to add, %s to change, %s to destroy, %s to replace.** Speculative (`-lock=false`) with the read-only planner SA.\n\n' "$add" "$chg" "$des" "$rep"
    if [ "$((des + rep))" -gt 0 ]; then
      printf '> [!WARNING]\n> **Destroy or replace actions. Review before approving:**\n>\n'
      jq -r .lines "$RUNNER_TEMP/summary.json" | sanitize | sed 's/^/> /'
      printf '\n'
    else
      printf 'No destroy or replace actions.\n\n'
    fi
    if [ -n "$gated" ]; then
      printf 'Not a real destroy (secrets-gated, see note):\n%s\n\n' "$gated"
    fi
    # shellcheck disable=SC2016 # backticks are literal Markdown
    printf '_Secrets note: plans run with `secrets_ready=false` and no `iap_oauth_client_id` so the planner never reads Secret Manager. Once `secrets_ready` is true in the applied state, this plan shows two standing changes: `GEMINI_API_KEY` removed from both the Cloud Run service and the ingest job. `google_iap_settings.app` is listed as secrets-gated. The real apply plan keeps all three._\n\n'
    printf '<details><summary>Full plan (redacted, truncated to %s characters)</summary>\n\n```text\n' "$limit"
    head -c "$limit" "$RUNNER_TEMP/plan.txt"
    if [ "$(wc -c < "$RUNNER_TEMP/plan.txt")" -gt "$limit" ]; then printf '\n... truncated; see the redacted job log for the rest ...'; fi
    printf '\n```\n</details>\n'
  } > "$out"
  cat "$out" >> "${GITHUB_STEP_SUMMARY:-/dev/null}"
}

case "${1:-run}" in
  run) run ;;
  notice) notice ;;
  *) echo "usage: $0 run|notice" >&2; exit 2 ;;
esac
