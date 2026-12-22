# ruff: noqa: E501, S603
"""Properties of .github/workflows/bootstrap-apply.yml (issue #135, ADR-012 (bootstrap), design sections 4.1, 4.2, 5).

`analyze` parses the workflow and returns one message per violated property (AC-1 to AC-6). The real file
must produce none; mutated copies must each produce the matching message. The workflow is never run here:
no key, secret or network access is needed.
"""

import copy
import re
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import check_bootstrap_workflows as cbw  # noqa: E402

WORKFLOW = ROOT / ".github/workflows/bootstrap-apply.yml"
REL = ".github/workflows/bootstrap-apply.yml"
JOBS = ("preflight", "plan", "apply")
SHA_USE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+@[0-9a-f]{40}$")
USES_LINE = re.compile(r"^\s*-?\s*uses:\s*(\S+)\s*(#.*)?$")
VERSION_COMMENT = re.compile(r"#\s*v\d+(\.\d+){0,2}\s*$")
TERRAFORM_CMD = re.compile(
    r"\bterraform\s+(init|plan|show|apply|output|state|console)\b"
)
REDIRECT = re.compile(r'>\s*"\$WORK/[A-Za-z0-9._-]+"')


def load(text):
    return yaml.load(text, Loader=cbw._Loader)  # noqa: S506 - SafeLoader subclass


def steps_of(job):
    return job.get("steps", [])


def run_bodies(doc):
    for name, job in doc["jobs"].items():
        for step in steps_of(job):
            if "run" in step:
                yield name, step, step["run"]


def logical_lines(body):
    """Shell lines with backslash continuations joined; comment-only and blank lines dropped."""
    joined = re.sub(r"\\\n\s*", " ", body)
    return [
        ln.strip()
        for ln in joined.splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]


def find_step(job, needle):
    for step in steps_of(job):
        if needle in step.get("name", ""):
            return step
    return None


def index_of(job, needle):
    for i, step in enumerate(steps_of(job)):
        if needle in step.get("name", ""):
            return i
    return -1


def job_text(job):
    return yaml.safe_dump(job)


def analyze(text):  # noqa: C901, PLR0912, PLR0915 - one flat list of independent property checks
    v = []
    doc = load(text)
    jobs = doc.get("jobs", {})

    # AC-1 triggers and inputs
    if cbw.triggers(doc) != {"workflow_dispatch"}:
        v.append("AC-1 triggers are not exactly workflow_dispatch")
    on = doc.get("on", doc.get(True)) or {}
    inputs = (
        (on.get("workflow_dispatch") or {}).get("inputs", {})
        if isinstance(on, dict)
        else {}
    )
    stage = inputs.get("stage", {})
    if stage.get("type") != "choice" or stage.get("options") != [
        "identity-add",
        "identity-prune",
    ]:
        v.append("AC-1 stage input is not the identity-add/identity-prune choice")
    if inputs.get("expected_commit", {}).get("type") != "string":
        v.append("AC-1 expected_commit input is not a string input")
    if set(inputs) != {"stage", "expected_commit"}:
        v.append("AC-1 inputs are not exactly stage and expected_commit")

    # AC-2 permissions, pins, run bodies, actor and ref checks, concurrency, timeouts
    if doc.get("permissions") != {}:
        v.append("AC-2 top-level permissions is not {}")
    if "id-token" in text:
        v.append("AC-2 id-token appears in the workflow")
    if set(jobs) != set(JOBS):
        v.append("AC-2 jobs are not exactly preflight, plan and apply")
    if doc.get("concurrency") != {
        "group": "bootstrap-dev",
        "cancel-in-progress": False,
    }:
        v.append(
            "AC-2 concurrency is not group bootstrap-dev with cancel-in-progress false"
        )
    for name, job in jobs.items():
        if job.get("permissions") != {"contents": "read"}:
            v.append(f"AC-2 job {name} permissions is not exactly contents: read")
        if not isinstance(job.get("timeout-minutes"), int):
            v.append(f"AC-2 job {name} has no integer timeout-minutes")
        cond = str(job.get("if", ""))
        if (
            "github.ref == 'refs/heads/development'" not in cond
            or "github.triggering_actor == 'issacamara'" not in cond
        ):
            v.append(f"AC-2 job {name} if lacks the ref and triggering_actor checks")
        first = steps_of(job)[0] if steps_of(job) else {}
        env = first.get("env", {})
        body = first.get("run", "")
        if (
            env.get("RUN_REF") != "${{ github.ref }}"
            or env.get("RUN_ACTOR") != "${{ github.triggering_actor }}"
            or "refs/heads/development" not in body
            or "issacamara" not in body
            or "exit 1" not in body
        ):
            v.append(
                f"AC-2 job {name} first step is not a failing ref and triggering_actor check"
            )
    for ln in text.splitlines():
        m = USES_LINE.match(ln)
        if m:
            target, comment = m.group(1), m.group(2) or ""
            if not SHA_USE.match(target):
                v.append(f"AC-2 action {target} is not pinned to a 40-character SHA")
            elif not VERSION_COMMENT.search(comment):
                v.append(f"AC-2 action {target} has no version comment")
    for name, job in jobs.items():
        for step in steps_of(job):
            if "uses" in step and not SHA_USE.match(str(step["uses"])):
                v.append(
                    f"AC-2 action {step['uses']} is not pinned to a 40-character SHA"
                )
            if str(step.get("uses", "")).startswith("actions/checkout") and (
                (step.get("with") or {}).get("persist-credentials") is not False
            ):
                v.append(
                    f"AC-2 job {name} checkout does not set persist-credentials false"
                )
            if str(step.get("uses", "")).startswith("hashicorp/setup-terraform"):
                w = step.get("with") or {}
                if w.get("terraform_wrapper") is not False:
                    v.append(f"AC-2 job {name} setup-terraform wrapper is not disabled")
                if not re.fullmatch(
                    r"\d+\.\d+\.\d+", str(w.get("terraform_version", ""))
                ):
                    v.append(f"AC-2 job {name} Terraform version is not pinned")
    for name, step, body in run_bodies(doc):
        if "${{" in body or "}}" in body:
            v.append(
                f"AC-2 job {name} step {step.get('name')!r} has an expression in a run body"
            )

    # AC-3 environment and secrets
    for name, job in jobs.items():
        env_name = job.get("environment")
        if name in ("plan", "apply"):
            if env_name != "bootstrap-dev":
                v.append(
                    f"AC-3 job {name} environment is not the literal bootstrap-dev"
                )
        elif "environment" in job:
            v.append(f"AC-3 job {name} names an environment")
    pre = jobs.get("preflight", {})
    if "secrets" in job_text(pre).lower() or "environment" in pre:
        v.append("AC-3 preflight references secrets or an environment")
    if re.findall(r"secrets\.(?!BOOTSTRAP_(?:SA_KEY|BILLING_ACCOUNT_ID)\b)\w+", text):
        v.append(
            "AC-3 a secret other than BOOTSTRAP_SA_KEY and BOOTSTRAP_BILLING_ACCOUNT_ID is used"
        )
    for name in ("plan", "apply"):
        for step in steps_of(jobs.get(name, {})):
            uses = str(step.get("uses", ""))
            if "BOOTSTRAP_SA_KEY" in yaml.safe_dump(step) and not uses.startswith(
                "google-github-actions/auth@"
            ):
                v.append(
                    f"AC-3 job {name} reads BOOTSTRAP_SA_KEY outside the auth step"
                )
            if "BOOTSTRAP_BILLING_ACCOUNT_ID" in yaml.safe_dump(step) and (
                set(step.get("env", {})) & {"TF_VAR_billing_account_id"} == set()
                or "run" not in step
                or "BOOTSTRAP_BILLING_ACCOUNT_ID" in step.get("run", "")
            ):
                v.append(
                    f"AC-3 job {name} passes the billing account outside TF_VAR_billing_account_id env"
                )
    if "BOOTSTRAP_PROJECT_ID" in text:
        v.append("AC-4 a BOOTSTRAP_PROJECT_ID variable is referenced")
    if re.search(
        r"\b(service_account|workload_identity_provider|gcloud (iam|services)|terraform import)\b",
        text,
    ):
        v.append(
            "AC-3 the workflow manages the runner service account, identity or state"
        )

    # AC-4 backend override and committed vars
    for name in ("plan", "apply"):
        job = jobs.get(name, {})
        bodies = "\n".join(s.get("run", "") for s in steps_of(job))
        if (
            "infra/bootstrap/backend_override.tf" not in bodies
            or 'backend "gcs"' not in bodies
        ):
            v.append(f"AC-4 job {name} does not write backend_override.tf at run time")
        if "-lockfile=readonly" not in bodies:
            v.append(f"AC-4 job {name} init lacks -lockfile=readonly")
        if "workflow/dev.vars.json" not in bodies:
            v.append(f"AC-4 job {name} does not use workflow/dev.vars.json")
    plan_bodies = "\n".join(s.get("run", "") for s in steps_of(jobs.get("plan", {})))
    if "bootstrap/default.tfstate" not in plan_bodies or "prefix = " not in plan_bodies:
        v.append(
            "AC-4 plan does not require the existing state object and the bootstrap prefix"
        )

    # Repository and owner ids, stage mapping, retain variable
    for name in ("plan", "apply"):
        for step in steps_of(jobs.get(name, {})):
            body = step.get("run", "")
            if "guard.py" in body:
                env = step.get("env", {})
                if env.get("REPOSITORY_ID") != "${{ github.repository_id }}":
                    v.append(
                        f"AC-5 job {name} guard repository id is not from github.repository_id"
                    )
                if env.get("OWNER_ID") != "${{ github.repository_owner_id }}":
                    v.append(
                        f"AC-5 job {name} guard owner id is not from github.repository_owner_id"
                    )
                if env.get("STAGE") != "${{ inputs.stage }}" or "--stage" not in body:
                    v.append(f"AC-5 job {name} guard stage is not from the stage input")
            if re.search(r"\bterraform\s+plan\b", body) and "-var-file" in body:
                env = step.get("env", {})
                if (
                    env.get("TF_VAR_github_repository_id")
                    != "${{ github.repository_id }}"
                ):
                    v.append(
                        f"AC-5 job {name} TF_VAR_github_repository_id is not from github.repository_id"
                    )
                if (
                    env.get("TF_VAR_github_repository_owner_id")
                    != "${{ github.repository_owner_id }}"
                ):
                    v.append(
                        f"AC-5 job {name} TF_VAR_github_repository_owner_id is not from the owner context"
                    )
                if (
                    env.get("TF_VAR_billing_account_id")
                    != "${{ secrets.BOOTSTRAP_BILLING_ACCOUNT_ID }}"
                ):
                    v.append(
                        f"AC-5 job {name} TF_VAR_billing_account_id is not passed through env"
                    )
                if (
                    '-var "retain_legacy_github_bindings=${RETAIN}"' not in body
                    or env.get("RETAIN") != ("${{ steps.vars.outputs.retain }}")
                ):
                    v.append(
                        f"AC-5 job {name} does not pass retain_legacy_github_bindings with -var"
                    )
    for name, job in jobs.items():
        step = find_step(job, "map the stage")
        if name != "preflight" and (
            step is None
            or "identity-add) retain=true" not in step["run"]
            or "identity-prune) retain=false" not in step["run"]
        ):
            v.append(
                f"AC-5 job {name} does not map the stage to retain_legacy_github_bindings"
            )

    # Preflight
    pf = jobs.get("preflight", {})
    pf_bodies = "\n".join(s.get("run", "") for s in steps_of(pf))
    if "--require-workflow" not in pf_bodies or "preflight.py" not in pf_bodies:
        v.append("AC-5 preflight does not run preflight.py with --require-workflow")
    if "--expected-commit" not in pf_bodies or find_step(pf, "preflight") is None:
        v.append("AC-5 preflight does not pass --expected-commit")
    if re.search(r"--skip", text):
        v.append("AC-5 a --skip option is used")
    pre_step = find_step(pf, "Run the bootstrap preflight")
    if (
        not pre_step
        or pre_step.get("env", {}).get("EXPECTED_COMMIT")
        != "${{ inputs.expected_commit }}"
    ):
        v.append("AC-5 expected_commit does not reach preflight through env")
    if not pre_step or "--require-run-identity" not in pre_step.get("run", ""):
        v.append("AC-5 preflight does not run preflight.py with --require-run-identity")
    if not pre_step or (
        pre_step.get("env", {}).get("GITHUB_WORKFLOW_SHA")
        != "${{ github.workflow_sha }}"
        or pre_step.get("env", {}).get("GITHUB_SHA") != "${{ github.sha }}"
    ):
        v.append("AC-5 run identity values do not reach preflight through env")
    if pre_step and "${{" in pre_step.get("run", ""):
        v.append("AC-5 the preflight step uses an expression inside run")
    runs_preflight = [st for st in steps_of(pf) if "preflight.py" in st.get("run", "")]
    if len(runs_preflight) != 1:
        v.append("AC-5 preflight.py is not run exactly once in the preflight job")
    for name in ("plan", "apply"):
        if "needs" not in jobs.get(name, {}):
            v.append(f"AC-5 job {name} has no needs")
    if jobs.get("plan", {}).get("needs") != "preflight":
        v.append("AC-5 plan does not need preflight")
    if jobs.get("apply", {}).get("needs") != "plan":
        v.append("AC-5 apply does not need plan")

    # Plan job order: show -json and guard before the upload, then outputs
    plan = jobs.get("plan", {})
    p_plan = index_of(plan, "Plan the stage")
    p_guard = index_of(plan, "Run the stage guard")
    p_store = index_of(plan, "Store the plan")
    if not (-1 < p_plan < p_guard < p_store):
        v.append("AC-5 plan job does not plan, then guard, then store")
    plan_step = find_step(plan, "Plan the stage")
    if (
        not plan_step
        or "terraform show -json" not in plan_step["run"]
        or "-out=" not in plan_step["run"]
    ):
        v.append("AC-5 plan job does not run terraform show -json on the saved plan")
    guard_step = find_step(plan, "Run the stage guard")
    if guard_step:
        gb = guard_step["run"]
        if (
            "GITHUB_STEP_SUMMARY" not in gb
            or '"$rc" -ne 0' not in gb
            or "exit 1" not in gb
        ):
            v.append(
                "AC-5 plan guard step does not publish the guard summary and fail on its exit code"
            )
    for out in ("plan_sha256", "plan_created_epoch"):
        if f"steps.store.outputs.{out}" not in str(
            plan.get("outputs", {}).get(out, "")
        ):
            v.append(f"AC-5 plan job output {out} is missing")
    store = find_step(plan, "Store the plan")
    if (
        not store
        or "bootstrap-plans/" not in store["run"]
        or "sha256sum" not in store["run"]
        or "date +%s" not in store["run"]
    ):
        v.append(
            "AC-5 plan job does not store the plan under bootstrap-plans/ with a hash and epoch"
        )
    if store and store.get("id") != "store":
        v.append("AC-5 store step id is not store")

    # AC-5 apply
    apply_ = jobs.get("apply", {})
    fetch = find_step(apply_, "Fetch the plan")
    if not fetch:
        v.append("AC-5 apply has no fetch, hash and age step")
    else:
        fe = fetch.get("env", {})
        if fe.get("PLAN_SHA256") != "${{ needs.plan.outputs.plan_sha256 }}" or fe.get(
            "PLAN_CREATED_EPOCH"
        ) != ("${{ needs.plan.outputs.plan_created_epoch }}"):
            v.append("AC-5 apply hash or epoch does not come from the plan job outputs")
        if (
            "86400" not in fetch["run"]
            or 'sha256sum "$WORK/plan.tfplan"' not in fetch["run"]
        ):
            v.append("AC-5 apply does not check the 24 hour age and the hash")
        if "metadata" in fetch["run"] or ".json" in fetch["run"]:
            v.append("AC-5 apply reads the metadata object")
    a_names = [s.get("name", "") for s in steps_of(apply_)]
    order = [
        "Fetch the plan",
        "Re-run the stage guard",
        "Apply the saved plan",
        "Delete every generation",
        "Require no drift",
    ]
    idx = [next((i for i, n in enumerate(a_names) if o in n), -1) for o in order]
    if -1 in idx or idx != sorted(idx):
        v.append("AC-5 apply steps are not fetch, guard, apply, delete, drift in order")
    ap = find_step(apply_, "Apply the saved plan")
    if not ap or not re.search(
        r'terraform apply [^\n]*"\$WORK/plan\.tfplan"', ap["run"]
    ):
        v.append("AC-5 apply does not apply the saved plan file")
    if re.search(r"auto-approve", text):
        v.append("AC-5 -auto-approve is used")
    ag = find_step(apply_, "Re-run the stage guard")
    if not ag or "terraform show -json" not in ag["run"] or "guard.py" not in ag["run"]:
        v.append("AC-5 apply does not re-run the guard on terraform show -json")
    dl = find_step(apply_, "Delete every generation")
    if not dl or "storage rm --all-versions" not in dl["run"]:
        v.append("AC-5 apply does not delete all generations of the plan objects")
    drift = find_step(apply_, "Require no drift")
    if (
        not drift
        or "-detailed-exitcode" not in drift["run"]
        or '"$rc" -ne 0' not in drift["run"]
    ):
        v.append("AC-5 post-apply drift check does not require exit 0")
    plan_cmds = [
        ln
        for _, _, b in run_bodies(doc)
        for ln in logical_lines(b)
        if re.search(r"\bterraform\s+plan\b", ln) and not ln.startswith("echo")
    ]
    apply_plan_cmds = [
        ln
        for s in steps_of(apply_)
        for ln in logical_lines(s.get("run", ""))
        if re.search(r"\bterraform\s+plan\b", ln) and not ln.startswith("echo")
    ]
    if len(apply_plan_cmds) != 1 or "-detailed-exitcode" not in apply_plan_cmds[0]:
        v.append(
            "AC-5 apply contains a terraform plan other than the post-apply drift check (re-plan)"
        )
    if not plan_cmds:
        v.append("AC-5 no terraform plan command found")

    # AC-6 no Terraform text in the public log, no artifacts, cleanup
    if re.search(r"(upload|download)-artifact", text):
        v.append("AC-6 a GitHub artifact action is used")
    if re.search(
        r"\bset\s+-[a-z]*x|\bset\s+-o\s+xtrace|ACTIONS_STEP_DEBUG|ACTIONS_RUNNER_DEBUG",
        text,
    ):
        v.append("AC-6 shell tracing or debug logging is enabled")
    for name, step, body in run_bodies(doc):
        for ln in logical_lines(body):
            if ln.startswith("echo") or ln.startswith("printf"):
                if re.search(r"\$\{?(TF_VAR|GOOGLE|BOOTSTRAP)", ln):
                    v.append(f"AC-6 job {name} echoes a credential variable")
                continue
            if TERRAFORM_CMD.search(ln) and not REDIRECT.search(ln):
                v.append(
                    f"AC-6 job {name} runs terraform without redirecting its output to a file: {ln[:60]}"
                )
            if re.search(
                r"\b(cat|tail|head|less|grep(?! -q))\b[^|;&]*\$WORK/[\w.-]*\.(log|err|json|tfplan)",
                ln,
            ) and ("GITHUB_STEP_SUMMARY" not in ln or "guard-summary.md" not in ln):
                v.append(f"AC-6 job {name} prints a work file to the log: {ln[:60]}")
        if re.search(r"\bgcloud\b", body):
            for ln in logical_lines(body):
                if (
                    re.search(r"\bgcloud\b", ln)
                    and not ln.startswith("echo")
                    and ">" not in ln
                ):
                    v.append(
                        f"AC-6 job {name} runs gcloud without redirecting its output: {ln[:60]}"
                    )
        if "guard.py" in body and "2>" not in body:
            v.append(f"AC-6 job {name} does not redirect guard stderr")
    for name in ("plan", "apply"):
        job = jobs.get(name, {})
        last = steps_of(job)[-1] if steps_of(job) else {}
        body = last.get("run", "")
        if (
            last.get("if") != "always()"
            or 'rm -rf -- "$WORK"' not in body
            or "backend_override.tf" not in body
            or "GOOGLE_APPLICATION_CREDENTIALS" not in body
        ):
            v.append(
                f"AC-6 job {name} does not end with an always() cleanup of output, override and key"
            )
        auth = next(
            (
                s
                for s in steps_of(job)
                if str(s.get("uses", "")).startswith("google-github-actions/auth@")
            ),
            None,
        )
        if not auth or (auth.get("with") or {}).get("cleanup_credentials") is not True:
            v.append(f"AC-6 job {name} auth does not enable cleanup_credentials")
        elif auth["with"].get("credentials_json") != "${{ secrets.BOOTSTRAP_SA_KEY }}":
            v.append(
                f"AC-6 job {name} auth does not use credentials_json from the environment secret"
            )

    # Finding 2: exact secret placement, exact checks, no neutering, exact action set, no env writes
    san = copy.deepcopy(doc)
    designed = {"plan": "Plan the stage", "apply": "Require no drift"}
    for jname, sname in designed.items():
        for step in (san.get("jobs", {}).get(jname) or {}).get("steps", []):
            w = step.get("with") or {}
            if (
                str(step.get("uses", "")).startswith("google-github-actions/auth@")
                and w.get("credentials_json") == "${{ secrets.BOOTSTRAP_SA_KEY }}"
            ):
                w["credentials_json"] = "X"
            e = step.get("env") or {}
            if step.get("name", "").startswith(sname) and (
                e.get("TF_VAR_billing_account_id")
                == "${{ secrets.BOOTSTRAP_BILLING_ACCOUNT_ID }}"
            ):
                e["TF_VAR_billing_account_id"] = "X"
    if re.search(r"\bsecrets\b", yaml.safe_dump(san), re.IGNORECASE):
        v.append(
            "AC-3 secrets are used outside the auth credentials_json input and the TF_VAR_billing_account_id env of the plan and drift steps"
        )
    for name, job in jobs.items():
        for step in steps_of(job):
            if "continue-on-error" in step or "continue-on-error" in job:
                v.append(f"AC-5 job {name} uses continue-on-error")
            if "if" in step and step is not steps_of(job)[-1]:
                v.append(f"AC-5 job {name} step {step.get('name')!r} is conditional")
    if re.search(r"continue-on-error", text):
        v.append("AC-5 continue-on-error appears in the workflow")
    if re.search(r"\|\|\s*(true|:|exit\s+0)\b", text):
        v.append("AC-5 a command failure is swallowed with || true")
    fetch2 = find_step(jobs.get("apply", {}), "Fetch the plan")
    if fetch2:
        body2 = fetch2["run"]
        if not re.search(
            r'actual=\$\(sha256sum "\$WORK/plan\.tfplan" \| cut -d\' \' -f1\)\n\s*if \[ "\$actual" != "\$PLAN_SHA256" \]; then\n[^\n]*\n\s*exit 1\n\s*fi',
            body2,
        ):
            v.append("AC-5 apply hash comparison is not the exact fail-closed check")
        if (
            'if [ "$age" -lt 0 ] || [ "$age" -gt 86400 ]; then' not in body2
            or not re.search(r"-gt 86400 \]; then\n[^\n]*\n\s*exit 1\n\s*fi", body2)
        ):
            v.append(
                "AC-5 apply age check is not exactly 86400 seconds and fail-closed"
            )
    dl2 = find_step(jobs.get("apply", {}), "Delete every generation")
    if dl2 and (
        'if [ "$ls_rc" -eq 0 ] || ! grep -q "matched no objects" "$WORK/verify-delete.log"; then'
        not in dl2["run"]
    ):
        v.append("AC-5 plan deletion check does not fail closed on a failed listing")
    if store and "Commit:" not in store["run"]:
        v.append("AC-5 plan summary does not include the commit")
    ap2 = find_step(jobs.get("apply", {}), "Apply the saved plan")
    if ap2 and "dispatch a new plan job" not in ap2["run"]:
        v.append("AC-5 apply failure message does not name the next step")
    for _name, _step, body in run_bodies(doc):
        if re.search(r"billing", body, re.IGNORECASE):
            v.append("AC-3 the billing account is referenced in a run body")
        for m in re.finditer(r"(?<![\w-])-var(?![-\w])[= ]\s*\"?([A-Za-z_]\w*)", body):
            if m.group(1) != "retain_legacy_github_bindings":
                v.append(
                    f"AC-3 a -var other than retain_legacy_github_bindings is used: {m.group(1)}"
                )
        for m in re.finditer(r"-var-file=(\S+)", body):
            if m.group(1) != "workflow/dev.vars.json":
                v.append("AC-4 a -var-file other than workflow/dev.vars.json is used")
    allowed_actions = {
        "actions/checkout",
        "google-github-actions/auth",
        "hashicorp/setup-terraform",
    }
    for name, job in jobs.items():
        if "uses" in job:
            v.append(f"AC-2 job {name} calls a reusable workflow")
        for step in steps_of(job):
            if (
                "uses" in step
                and str(step["uses"]).split("@")[0] not in allowed_actions
            ):
                v.append(
                    f"AC-2 job {name} uses an uncommissioned action {step['uses']}"
                )
    if re.search(r"GITHUB_ENV|GITHUB_PATH", text):
        v.append("AC-2 the workflow writes to GITHUB_ENV or GITHUB_PATH")
    expected_outputs = {
        "vars": {"bucket", "retain"},
        "store": {"plan_sha256", "plan_created_epoch", "plan_prefix"},
    }
    for name, step, body in run_bodies(doc):
        if "GITHUB_OUTPUT" in body:
            keys = set(re.findall(r'echo "(\w+)=', body))
            if (
                step.get("id") not in expected_outputs
                or keys != expected_outputs[step.get("id")]
            ):
                v.append(
                    f"AC-2 job {name} step {step.get('name')!r} writes undesigned step outputs"
                )
    return v


@pytest.fixture(scope="module")
def text():
    return WORKFLOW.read_text(encoding="utf-8")


def test_workflow_has_no_violations(text):
    assert analyze(text) == []


def test_repository_check_passes_the_workflow(text):
    assert cbw.check_text(REL, text) == []
    files, problems = cbw.check_repo(ROOT)
    assert REL in files and problems == []


def test_actionlint_clean_when_available(text):
    import shutil
    import subprocess

    exe = shutil.which("actionlint")
    if not exe:
        pytest.skip("actionlint is not installed (the workflow-lint CI job runs it)")
    result = subprocess.run(
        [exe, "-color", str(WORKFLOW)], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout


def test_backend_override_is_not_committed():
    assert not list((ROOT / "infra/bootstrap").glob("*override*"))


def test_actions_match_the_pins_used_elsewhere(text):
    others = "\n".join(
        p.read_text(encoding="utf-8")
        for p in (ROOT / ".github/workflows").glob("*.yml")
        if p.name != WORKFLOW.name
    )
    for line in text.splitlines():
        m = USES_LINE.match(line)
        if m:
            assert m.group(1) in others, (
                f"{m.group(1)} is not pinned the same way in another workflow"
            )


def test_vars_file_exists_and_names_the_project():
    import json

    data = json.loads(
        (ROOT / "infra/bootstrap/workflow/dev.vars.json").read_text(encoding="utf-8")
    )
    assert re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", data["project_id"])


def test_guard_and_preflight_interfaces_match_the_workflow(text):
    guard = (ROOT / "infra/bootstrap/guard/guard.py").read_text(encoding="utf-8")
    pre = (ROOT / "infra/bootstrap/guard/preflight.py").read_text(encoding="utf-8")
    for flag in ("--stage", "--plan", "--repository-id", "--owner-id"):
        assert flag in guard and flag in text
    for flag in ("--expected-commit", "--require-workflow", "--require-run-identity"):
        assert flag in pre and flag in text
    assert "--skip-guard-tests" not in text


# ------------------------------------------------------------------ mutations


def mutate(text, old, new, count=1):
    assert old in text, old
    return text.replace(old, new, count)


MUTATIONS = {
    "extra push trigger": (
        lambda t: mutate(
            t, "on:\n  workflow_dispatch:", "on:\n  push:\n  workflow_dispatch:"
        ),
        "AC-1 triggers",
    ),
    "pull_request_target trigger": (
        lambda t: mutate(
            t,
            "on:\n  workflow_dispatch:",
            "on:\n  pull_request_target:\n  workflow_dispatch:",
        ),
        "AC-1 triggers",
    ),
    "schedule trigger": (
        lambda t: mutate(
            t,
            "on:\n  workflow_dispatch:",
            "on:\n  schedule:\n    - cron: '0 0 * * *'\n  workflow_dispatch:",
        ),
        "AC-1 triggers",
    ),
    "workflow_run trigger": (
        lambda t: mutate(
            t,
            "on:\n  workflow_dispatch:",
            "on:\n  workflow_run:\n    workflows: [x]\n  workflow_dispatch:",
        ),
        "AC-1 triggers",
    ),
    "environment input": (
        lambda t: mutate(
            t,
            "      expected_commit:",
            "      environment:\n        type: string\n      expected_commit:",
        ),
        "AC-1 inputs",
    ),
    "top-level permissions": (
        lambda t: mutate(t, "permissions: {}\n", "permissions:\n  contents: read\n"),
        "AC-2 top-level permissions",
    ),
    "id-token permission": (
        lambda t: mutate(
            t,
            "    permissions:\n      contents: read\n    steps:",
            "    permissions:\n      contents: read\n      id-token: write\n    steps:",
        ),
        "AC-2 id-token",
    ),
    "write permission": (
        lambda t: mutate(
            t,
            "      contents: read\n    outputs:",
            "      contents: write\n    outputs:",
        ),
        "AC-2 job plan permissions",
    ),
    "unpinned action": (
        lambda t: mutate(
            t,
            "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1",
            "actions/checkout@v4",
        ),
        "not pinned",
    ),
    "short sha": (
        lambda t: mutate(
            t,
            "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
            "actions/checkout@3d3c42e",
        ),
        "not pinned",
    ),
    "missing version comment": (
        lambda t: mutate(
            t,
            "google-github-actions/auth@7c6bc770dae815cd3e89ee6cdf493a5fab2cc093 # v3.0.0",
            "google-github-actions/auth@7c6bc770dae815cd3e89ee6cdf493a5fab2cc093",
        ),
        "no version comment",
    ),
    "expression in run": (
        lambda t: mutate(
            t,
            'echo "bucket=${project_id}-tfstate"',
            'echo "bucket=${{ inputs.stage }}"',
        ),
        "expression in a run body",
    ),
    "no ref check": (
        lambda t: mutate(
            t,
            "if: github.ref == 'refs/heads/development' && github.triggering_actor == 'issacamara'\n    runs-on: ubuntu-latest\n    timeout-minutes: 60",
            "if: github.triggering_actor == 'issacamara'\n    runs-on: ubuntu-latest\n    timeout-minutes: 60",
        ),
        "job apply if",
    ),
    "actor instead of triggering_actor": (
        lambda t: mutate(
            t,
            "github.triggering_actor == 'issacamara'",
            "github.actor == 'issacamara'",
            3,
        ),
        "triggering_actor",
    ),
    "cancel in progress": (
        lambda t: mutate(t, "cancel-in-progress: false", "cancel-in-progress: true"),
        "AC-2 concurrency",
    ),
    "no timeout": (
        lambda t: mutate(t, "    timeout-minutes: 15\n", ""),
        "timeout-minutes",
    ),
    "no persist-credentials false": (
        lambda t: mutate(t, "          persist-credentials: false\n", ""),
        "persist-credentials",
    ),
    "terraform wrapper": (
        lambda t: mutate(t, "terraform_wrapper: false", "terraform_wrapper: true"),
        "wrapper",
    ),
    "unpinned terraform": (
        lambda t: mutate(t, "terraform_version: 1.13.5", "terraform_version: latest"),
        "Terraform version",
    ),
    "another job names the environment": (
        lambda t: mutate(
            t,
            "    timeout-minutes: 15\n    permissions:",
            "    timeout-minutes: 15\n    environment: bootstrap-dev\n    permissions:",
        ),
        "AC-3 job preflight",
    ),
    "environment from input": (
        lambda t: mutate(
            t, "environment: bootstrap-dev", "environment: ${{ inputs.stage }}"
        ),
        "AC-3 job",
    ),
    "secret in preflight": (
        lambda t: mutate(
            t,
            "          EXPECTED_COMMIT: ${{ inputs.expected_commit }}",
            "          EXPECTED_COMMIT: ${{ inputs.expected_commit }}\n          K: ${{ secrets.BOOTSTRAP_SA_KEY }}",
        ),
        "AC-3 preflight",
    ),
    "other secret": (
        lambda t: mutate(
            t, "${{ secrets.BOOTSTRAP_BILLING_ACCOUNT_ID }}", "${{ secrets.OTHER }}", 1
        ),
        "AC-3",
    ),
    "project id variable": (
        lambda t: mutate(
            t, "steps.vars.outputs.bucket", "vars.BOOTSTRAP_PROJECT_ID", 1
        ),
        "BOOTSTRAP_PROJECT_ID",
    ),
    "no backend override": (
        lambda t: mutate(
            t, "infra/bootstrap/backend_override.tf", "infra/bootstrap/backend.tf", -1
        ),
        "backend_override.tf",
    ),
    "no readonly lockfile": (
        lambda t: mutate(t, "-lockfile=readonly", "-upgrade", 1),
        "-lockfile=readonly",
    ),
    "skip guard tests": (
        lambda t: mutate(
            t, "--require-workflow", "--require-workflow --skip-guard-tests"
        ),
        "--skip",
    ),
    "no require-workflow": (
        lambda t: mutate(t, " --require-workflow", ""),
        "--require-workflow",
    ),
    "auto approve": (
        lambda t: mutate(
            t,
            "terraform apply -input=false",
            "terraform apply -auto-approve -input=false",
        ),
        "auto-approve",
    ),
    "re-plan before apply": (
        lambda t: mutate(
            t,
            "      - name: Apply the saved plan\n        env:\n          WORK: ${{ runner.temp }}/bootstrap-work\n        run: |\n          set -euo pipefail\n",
            '      - name: Apply the saved plan\n        env:\n          WORK: ${{ runner.temp }}/bootstrap-work\n        run: |\n          set -euo pipefail\n          (cd infra/bootstrap && terraform plan -out=x) > "$WORK/x.log" 2>&1\n',
        ),
        "re-plan",
    ),
    "hash from bucket": (
        lambda t: mutate(
            t,
            "PLAN_SHA256: ${{ needs.plan.outputs.plan_sha256 }}",
            "PLAN_SHA256: ${{ vars.PLAN_SHA256 }}",
        ),
        "job outputs",
    ),
    "no age check": (lambda t: mutate(t, "86400", "999999999"), "24 hour age"),
    "drift check not required": (
        lambda t: mutate(
            t,
            '          if [ "$rc" -ne 0 ]; then\n            echo "::error::The post-apply drift',
            '          if false; then\n            echo "::error::The post-apply drift',
        ),
        "drift",
    ),
    "drift without detailed exitcode": (
        lambda t: mutate(t, "terraform plan -detailed-exitcode", "terraform plan"),
        "drift",
    ),
    "plan not deleted": (
        lambda t: mutate(t, "gcloud storage rm --all-versions", "gcloud storage rm"),
        "all generations",
    ),
    "retain not passed": (
        lambda t: mutate(
            t,
            '-var "retain_legacy_github_bindings=${RETAIN}"',
            '-var "retain_legacy_github_bindings=true"',
            1,
        ),
        "retain_legacy_github_bindings",
    ),
    "repository id literal": (
        lambda t: mutate(
            t, "REPOSITORY_ID: ${{ github.repository_id }}", "REPOSITORY_ID: '1'", 1
        ),
        "repository id",
    ),
    "terraform output in log": (
        lambda t: mutate(t, ' > "$WORK/init.log" 2>&1; then', "; then", 1),
        "without redirecting",
    ),
    "log printed": (
        lambda t: mutate(
            t,
            'echo "::error::terraform plan failed',
            'cat "$WORK/plan.log"\n            echo "::error::terraform plan failed',
            1,
        ),
        "prints a work file",
    ),
    "artifact upload": (
        lambda t: mutate(
            t,
            "      - name: Remove Terraform output, the plan files and the key\n        if: always()",
            "      - uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7.0.2\n        with:\n          path: x\n      - name: Remove Terraform output, the plan files and the key\n        if: always()",
            1,
        ),
        "artifact",
    ),
    "cleanup not always": (
        lambda t: mutate(t, "        if: always()\n", "", 1),
        "always() cleanup",
    ),
    "no cleanup_credentials": (
        lambda t: mutate(t, "          cleanup_credentials: true\n", "", 1),
        "cleanup_credentials",
    ),
    "shell tracing": (
        lambda t: mutate(t, "set -euo pipefail", "set -euxo pipefail", 1),
        "tracing",
    ),
    "secret in job-level env": (
        lambda t: mutate(
            t,
            "    environment: bootstrap-dev\n",
            "    environment: bootstrap-dev\n    env:\n      K: ${{ secrets.BOOTSTRAP_SA_KEY }}\n",
        ),
        "secrets are used outside",
    ),
    "secret in workflow-level env": (
        lambda t: mutate(
            t,
            "permissions: {}\n",
            "permissions: {}\n\nenv:\n  K: ${{ secrets.BOOTSTRAP_BILLING_ACCOUNT_ID }}\n",
        ),
        "secrets are used outside",
    ),
    "secret in another step env": (
        lambda t: mutate(
            t,
            "      - name: Run the stage guard\n        env:\n",
            "      - name: Run the stage guard\n        env:\n          K: ${{ secrets.BOOTSTRAP_SA_KEY }}\n",
        ),
        "secrets are used outside",
    ),
    "hash comparison neutered": (
        lambda t: mutate(
            t, 'if [ "$actual" != "$PLAN_SHA256" ]; then', "if false; then"
        ),
        "hash comparison",
    ),
    "hash comparison inverted": (
        lambda t: mutate(
            t,
            'if [ "$actual" != "$PLAN_SHA256" ]; then',
            'if [ "$actual" = "$PLAN_SHA256" ]; then',
        ),
        "hash comparison",
    ),
    "hash step conditional": (
        lambda t: mutate(
            t,
            "      - name: Fetch the plan and verify its hash and age from the job outputs\n",
            "      - name: Fetch the plan and verify its hash and age from the job outputs\n        if: false\n",
        ),
        "is conditional",
    ),
    "continue-on-error on drift": (
        lambda t: mutate(
            t,
            "      - name: Require no drift after the apply\n",
            "      - name: Require no drift after the apply\n        continue-on-error: true\n",
        ),
        "continue-on-error",
    ),
    "continue-on-error on apply job": (
        lambda t: mutate(
            t,
            "    timeout-minutes: 60\n",
            "    timeout-minutes: 60\n    continue-on-error: true\n",
        ),
        "continue-on-error",
    ),
    "drift swallowed with true": (
        lambda t: mutate(
            t,
            '|| rc=$?\n          if [ "$rc" -ne 0 ]; then\n            echo "::error::The post-apply',
            '|| rc=$? || true\n          if [ "$rc" -ne 0 ]; then\n            echo "::error::The post-apply',
        ),
        "|| true",
    ),
    "apply swallowed with true": (
        lambda t: mutate(
            t,
            '"$WORK/plan.tfplan") > "$WORK/apply.log" 2>&1; then',
            '"$WORK/plan.tfplan") > "$WORK/apply.log" 2>&1 || true; then',
        ),
        "|| true",
    ),
    "guard swallowed with true": (
        lambda t: mutate(
            t,
            '> "$WORK/guard-summary.md" 2> "$WORK/guard.err" || rc=$?',
            '> "$WORK/guard-summary.md" 2> "$WORK/guard.err" || true',
        ),
        "|| true",
    ),
    "age limit widened": (
        lambda t: mutate(t, "86400", "604800"),
        "86400",
    ),
    "billing id through -var": (
        lambda t: mutate(
            t,
            "              -var-file=workflow/dev.vars.json \\\n",
            '              -var-file=workflow/dev.vars.json \\\n              -var "billing_account_id=${TF_VAR_billing_account_id}" \\\n',
        ),
        "-var other than",
    ),
    "billing secret in run body": (
        lambda t: mutate(
            t,
            'echo "bucket=${project_id}-tfstate"',
            'echo "bucket=${project_id}-tfstate"; echo "$BILLING"',
        ),
        "billing",
    ),
    "actions/cache added": (
        lambda t: mutate(
            t,
            "      - name: Check out the dispatched commit\n",
            "      - uses: actions/cache@0057852bfaa89a56745cba8c7296529d2fc39830 # v4.0.0\n        with:\n          path: x\n          key: y\n      - name: Check out the dispatched commit\n",
        ),
        "uncommissioned action",
    ),
    "setup-gcloud added": (
        lambda t: mutate(
            t,
            "      - name: Check out the dispatched commit\n",
            "      - uses: google-github-actions/setup-gcloud@aa5489c8933f4cc7a4f7d45035b3b1440c9c10db # v3.0.1\n      - name: Check out the dispatched commit\n",
        ),
        "uncommissioned action",
    ),
    "write to GITHUB_ENV": (
        lambda t: mutate(
            t,
            '          mkdir -m 700 "$RUNNER_TEMP/bootstrap-work"\n',
            '          mkdir -m 700 "$RUNNER_TEMP/bootstrap-work"\n          echo "LD_PRELOAD=x" >> "$GITHUB_ENV"\n',
        ),
        "GITHUB_ENV",
    ),
    "write to GITHUB_PATH": (
        lambda t: mutate(
            t,
            '          mkdir -m 700 "$RUNNER_TEMP/bootstrap-work"\n',
            '          mkdir -m 700 "$RUNNER_TEMP/bootstrap-work"\n          echo "/tmp/x" >> "$GITHUB_PATH"\n',
        ),
        "GITHUB_ENV or GITHUB_PATH",
    ),
    "extra step output": (
        lambda t: mutate(
            t,
            '            echo "retain=${retain}"\n',
            '            echo "retain=${retain}"\n            echo "extra=1"\n',
        ),
        "undesigned step outputs",
    ),
    "extra store output": (
        lambda t: mutate(
            t,
            '            echo "plan_prefix=${prefix}"\n',
            '            echo "plan_prefix=${prefix}"\n            echo "approved=true"\n',
        ),
        "undesigned step outputs",
    ),
    "run identity flag removed": (
        lambda t: mutate(t, " --require-run-identity", ""),
        "--require-run-identity",
    ),
    "run identity workflow sha removed": (
        lambda t: mutate(
            t, "          GITHUB_WORKFLOW_SHA: ${{ github.workflow_sha }}\n", ""
        ),
        "run identity values",
    ),
    "run identity sha wrong context": (
        lambda t: mutate(
            t, "GITHUB_SHA: ${{ github.sha }}", "GITHUB_SHA: ${{ github.ref }}"
        ),
        "run identity values",
    ),
    "run identity expression in run": (
        lambda t: mutate(
            t,
            '--expected-commit "$EXPECTED_COMMIT"',
            "--expected-commit ${{ inputs.expected_commit }}",
        ),
        "expression inside run",
    ),
    "delete verification fails open": (
        lambda t: mutate(
            t,
            ' || ! grep -q "matched no objects" "$WORK/verify-delete.log"',
            "",
        ),
        "fail closed on a failed listing",
    ),
    "summary without commit": (
        lambda t: mutate(t, 'echo "Commit: \\`${COMMIT}\\`"', 'echo "Commit"'),
        "include the commit",
    ),
    "apply failure message without next step": (
        lambda t: mutate(t, "dispatch a new plan job", "retry"),
        "next step",
    ),
}


@pytest.mark.parametrize("name", sorted(MUTATIONS))
def test_mutated_workflow_is_rejected(text, name):
    mutator, expected = MUTATIONS[name]
    found = analyze(mutator(text))
    assert any(expected in msg for msg in found), (name, found)


REPOSITORY_CHECK_MUTATIONS = {
    "extra trigger": (
        lambda t: mutate(
            t, "on:\n  workflow_dispatch:", "on:\n  push:\n  workflow_dispatch:"
        ),
        "only workflow_dispatch",
    ),
    "pull_request trigger": (
        lambda t: mutate(
            t, "on:\n  workflow_dispatch:", "on:\n  pull_request:\n  workflow_dispatch:"
        ),
        "only workflow_dispatch",
    ),
}


@pytest.mark.parametrize("name", sorted(REPOSITORY_CHECK_MUTATIONS))
def test_repository_check_rejects_mutated_apply_workflow(text, name):
    mutator, expected = REPOSITORY_CHECK_MUTATIONS[name]
    problems = cbw.check_text(REL, mutator(text))
    assert any(expected in p for p in problems), problems


def test_repository_check_rejects_the_environment_in_another_workflow(text):
    other = ".github/workflows/other.yml"
    assert cbw.check_text(other, text), "a copy under another name must fail"
    assert any(
        "reserved" in p or "bootstrap-dev" in p for p in cbw.check_text(other, text)
    )


def test_repository_check_rejects_whole_secrets_context_added_to_the_workflow(text):
    mutated = mutate(
        text,
        "          RUN_REF: ${{ github.ref }}",
        "          RUN_REF: ${{ github.ref }}\n          ALL: ${{ toJSON(secrets) }}",
    )
    assert any("whole-context" in p for p in cbw.check_text(REL, mutated))
