"""Hand-built `terraform show -json` plans for tests/test_bootstrap_guard.py.

These fixtures are built by hand from the real google provider schemas (read
with `terraform providers schema -json`) and the resources of
infra/bootstrap/main.tf. They are not captured from a real `terraform plan`,
which needs credentials. The real-plan integration evidence is the owner's
first plan (issue #138). Every value below is fictional.
"""

import copy
import json

PROJECT = "dev-archibot"
PROJECT_NUMBER = "123456789012"
REPO_ID = "1234567890"
OWNER_ID = "987654321"
LEGACY = "issacamara/archivist"
DEPLOY_REF = "refs/heads/development"
PROVIDER = "registry.terraform.io/hashicorp/google"
POOL_NAME = f"projects/{PROJECT_NUMBER}/locations/global/workloadIdentityPools/github"
DEPLOYER = f"deployer@{PROJECT}.iam.gserviceaccount.com"
PLANNER = f"planner@{PROJECT}.iam.gserviceaccount.com"
CONDITION = (
    f'assertion.repository_id == "{REPO_ID}" && '
    f'assertion.repository_owner_id == "{OWNER_ID}"'
)
OLD_CONDITION = f'assertion.repository == "{LEGACY}"'
MAPPING_LEGACY_ONLY = {
    "google.subject": "assertion.sub",
    "attribute.repository": "assertion.repository",
    "attribute.repository_ref": 'assertion.repository + "/" + assertion.ref',
}
MAPPING_ADD = {
    "google.subject": "assertion.sub",
    "attribute.repository_id": "assertion.repository_id",
    "attribute.repository_id_ref": 'assertion.repository_id + "/" + assertion.ref',
    "attribute.repository": "assertion.repository",
    "attribute.repository_ref": 'assertion.repository + "/" + assertion.ref',
}
MAPPING_PRUNE = {
    key: value
    for key, value in MAPPING_ADD.items()
    if key not in ("attribute.repository", "attribute.repository_ref")
}
APIS = [
    "artifactregistry.googleapis.com",
    "billingbudgets.googleapis.com",
    "cloudbilling.googleapis.com",
    "cloudresourcemanager.googleapis.com",
    "firestore.googleapis.com",
    "iam.googleapis.com",
    "iamcredentials.googleapis.com",
    "iap.googleapis.com",
    "run.googleapis.com",
    "secretmanager.googleapis.com",
    "serviceusage.googleapis.com",
    "storage.googleapis.com",
    "sts.googleapis.com",
]
DEPLOYER_ROLES = [
    "roles/artifactregistry.admin",
    "roles/cloudtasks.queueAdmin",
    "roles/datastore.owner",
    "roles/iap.admin",
    "roles/iam.serviceAccountAdmin",
    "roles/logging.configWriter",
    "roles/monitoring.alertPolicyEditor",
    "roles/monitoring.notificationChannelEditor",
    "roles/resourcemanager.projectIamAdmin",
    "roles/run.admin",
    "roles/secretmanager.admin",
    "roles/serviceusage.serviceUsageAdmin",
    "roles/storage.admin",
]
PERMISSIONS = [
    "cloudtasks.queues.getIamPolicy",
    "iap.web.getIamPolicy",
    "iap.webServices.getIamPolicy",
    "storage.buckets.get",
    "storage.buckets.getIamPolicy",
]
POOL_PRINCIPAL = "principalSet://iam.googleapis.com/" + POOL_NAME + "/"
MEMBER_DEPLOYER_ID = (
    f"{POOL_PRINCIPAL}attribute.repository_id_ref/{REPO_ID}/{DEPLOY_REF}"
)
MEMBER_PLANNER_ID = f"{POOL_PRINCIPAL}attribute.repository_id/{REPO_ID}"
MEMBER_DEPLOYER_LEGACY = (
    f"{POOL_PRINCIPAL}attribute.repository_ref/{LEGACY}/{DEPLOY_REF}"
)
MEMBER_PLANNER_LEGACY = f"{POOL_PRINCIPAL}attribute.repository/{LEGACY}"
WIU = "roles/iam.workloadIdentityUser"
# In main.tf but not yet applied to dev before the identity-add stage.
PENDING_ROLES = [
    f'google_project_iam_member.deployer["roles/{role}"]'
    for role in (
        "cloudtasks.queueAdmin",
        "logging.configWriter",
        "monitoring.alertPolicyEditor",
        "monitoring.notificationChannelEditor",
    )
]
CUSTOM_ROLE = f"projects/{PROJECT}/roles/archivistPlannerExtra"
GOOGLE_PROJECT = "google_project_iam_member"
GOOGLE_SA_IAM = "google_service_account_iam_member"


def condition(age=None, days=None, prefix=(), state="ANY"):
    return {
        "age": age,
        "created_before": None,
        "custom_time_before": None,
        "days_since_custom_time": None,
        "days_since_noncurrent_time": days,
        "matches_prefix": list(prefix),
        "matches_storage_class": [],
        "matches_suffix": [],
        "noncurrent_time_before": None,
        "num_newer_versions": None,
        "send_age_if_zero": True,
        "send_days_since_custom_time_if_zero": False,
        "send_days_since_noncurrent_time_if_zero": False,
        "send_num_newer_versions_if_zero": False,
        "size_above_bytes": None,
        "size_below_bytes": None,
        "with_state": state,
    }


def rule(**kwargs):
    return {
        "action": [{"storage_class": "", "type": "Delete"}],
        "condition": [condition(**kwargs)],
    }


def refreshed(**kwargs):
    """A rule read back from live state: provider 6.50 reports unset numbers as 0."""
    out = rule(**kwargs)
    cond = out["condition"][0]
    for key in (
        "age",
        "days_since_custom_time",
        "days_since_noncurrent_time",
        "num_newer_versions",
    ):
        cond[key] = cond[key] or 0
    cond["send_age_if_zero"] = False
    return out


RULES_FULL = [
    refreshed(days=30),
    rule(age=1, prefix=["bootstrap-plans/"], state="LIVE"),
    rule(days=1, prefix=["bootstrap-plans/"]),
]
RULES_OLD = [refreshed(days=30)]


def bucket(rules):
    return {
        "name": f"{PROJECT}-tfstate",
        "id": f"{PROJECT}-tfstate",
        "project": PROJECT,
        "location": "EUROPE-WEST1",
        "storage_class": "STANDARD",
        "uniform_bucket_level_access": True,
        "public_access_prevention": "enforced",
        "force_destroy": False,
        "versioning": [{"enabled": True}],
        "lifecycle_rule": copy.deepcopy(rules),
        "url": f"gs://{PROJECT}-tfstate",
    }


def provider(condition_text, mapping):
    return {
        "id": f"{POOL_NAME}/providers/github-oidc",
        "name": f"{POOL_NAME}/providers/github-oidc",
        "project": PROJECT,
        "workload_identity_pool_id": "github",
        "workload_identity_pool_provider_id": "github-oidc",
        "display_name": "GitHub OIDC",
        "disabled": False,
        "state": "ACTIVE",
        "attribute_condition": condition_text,
        "attribute_mapping": dict(mapping),
        "oidc": [
            {
                "allowed_audiences": [],
                "issuer_uri": "https://token.actions.githubusercontent.com",
                "jwks_json": "",
            }
        ],
        "aws": [],
        "saml": [],
        "x509": [],
    }


def custom_role(permissions):
    return {
        "id": CUSTOM_ROLE,
        "name": CUSTOM_ROLE,
        "role_id": "archivistPlannerExtra",
        "project": PROJECT,
        "title": "Archivist planner extra read",
        "permissions": sorted(permissions),
        "stage": "GA",
        "deleted": False,
    }


def sa_iam(account, role, member):
    return {
        "service_account_id": f"projects/{PROJECT}/serviceAccounts/{account}",
        "role": role,
        "member": member,
        "condition": [],
        "id": f"projects/{PROJECT}/serviceAccounts/{account} {role} {member}",
        "etag": "BwZ0000000=",
    }


def project_iam(role, member):
    return {
        "project": PROJECT,
        "role": role,
        "member": member,
        "condition": [],
        "id": f"{PROJECT}/{role}/{member}",
        "etag": "BwZ0000001=",
    }


def bucket_iam(role, member):
    return {
        "bucket": f"b/{PROJECT}-tfstate",
        "role": role,
        "member": member,
        "condition": [],
        "id": f"b/{PROJECT}-tfstate/{role}/{member}",
        "etag": "CAE=",
    }


def service_account(account):
    email = f"{account}@{PROJECT}.iam.gserviceaccount.com"
    return {
        "account_id": account,
        "email": email,
        "name": f"projects/{PROJECT}/serviceAccounts/{email}",
        "project": PROJECT,
        "display_name": account,
        "disabled": False,
        "member": f"serviceAccount:{email}",
    }


def resource(address, type_, name, attrs, index=None, mode="managed"):
    return {
        "address": address,
        "type": type_,
        "name": name,
        "index": index,
        "attrs": attrs,
        "mode": mode,
    }


def baseline_resources(stage, rules, permissions, provider_state):
    """The live state as it is before the stage, as a list of resource descriptions."""
    out = []
    for api in APIS:
        out.append(
            resource(
                f'google_project_service.apis["{api}"]',
                "google_project_service",
                "apis",
                {
                    "id": f"{PROJECT}/{api}",
                    "project": PROJECT,
                    "service": api,
                    "disable_on_destroy": False,
                },
                api,
            )
        )
    out += [
        resource(
            "google_storage_bucket.state",
            "google_storage_bucket",
            "state",
            bucket(rules),
        ),
        resource(
            "google_iam_workload_identity_pool.github",
            "google_iam_workload_identity_pool",
            "github",
            {
                "id": POOL_NAME,
                "name": POOL_NAME,
                "project": PROJECT,
                "workload_identity_pool_id": "github",
                "display_name": "GitHub Actions",
            },
        ),
        resource(
            "google_iam_workload_identity_pool_provider.github",
            "google_iam_workload_identity_pool_provider",
            "github",
            provider_state,
        ),
        resource(
            "google_service_account.deployer",
            "google_service_account",
            "deployer",
            service_account("deployer"),
        ),
        resource(
            "google_service_account.planner",
            "google_service_account",
            "planner",
            service_account("planner"),
        ),
        resource(
            "google_billing_budget.monthly",
            "google_billing_budget",
            "monthly",
            {
                "billing_account": "000000-000000-000000",
                "display_name": f"{PROJECT} monthly budget",
            },
        ),
    ]
    legacy_present = stage != "identity-prune-after"
    if legacy_present:
        out.append(
            resource(
                f"{GOOGLE_SA_IAM}.deployer_wif[0]",
                GOOGLE_SA_IAM,
                "deployer_wif",
                sa_iam(DEPLOYER, WIU, MEMBER_DEPLOYER_LEGACY),
                0,
            )
        )
        out.append(
            resource(
                f"{GOOGLE_SA_IAM}.planner_wif[0]",
                GOOGLE_SA_IAM,
                "planner_wif",
                sa_iam(PLANNER, WIU, MEMBER_PLANNER_LEGACY),
                0,
            )
        )
    out += [
        resource(
            f"{GOOGLE_SA_IAM}.deployer_wif_by_id",
            GOOGLE_SA_IAM,
            "deployer_wif_by_id",
            sa_iam(DEPLOYER, WIU, MEMBER_DEPLOYER_ID),
        ),
        resource(
            f"{GOOGLE_SA_IAM}.planner_wif_by_id",
            GOOGLE_SA_IAM,
            "planner_wif_by_id",
            sa_iam(PLANNER, WIU, MEMBER_PLANNER_ID),
        ),
    ]
    for role in DEPLOYER_ROLES:
        out.append(
            resource(
                f'{GOOGLE_PROJECT}.deployer["{role}"]',
                GOOGLE_PROJECT,
                "deployer",
                project_iam(role, f"serviceAccount:{DEPLOYER}"),
                role,
            )
        )
    out += [
        resource(
            f"{GOOGLE_PROJECT}.planner_viewer",
            GOOGLE_PROJECT,
            "planner_viewer",
            project_iam("roles/viewer", f"serviceAccount:{PLANNER}"),
        ),
        resource(
            "google_project_iam_custom_role.planner_extra",
            "google_project_iam_custom_role",
            "planner_extra",
            custom_role(permissions),
        ),
        resource(
            f"{GOOGLE_PROJECT}.planner_extra",
            GOOGLE_PROJECT,
            "planner_extra",
            project_iam(CUSTOM_ROLE, f"serviceAccount:{PLANNER}"),
        ),
        resource(
            "google_storage_bucket_iam_member.state_deployer",
            "google_storage_bucket_iam_member",
            "state_deployer",
            bucket_iam("roles/storage.objectAdmin", f"serviceAccount:{DEPLOYER}"),
        ),
        resource(
            "google_storage_bucket_iam_member.state_planner",
            "google_storage_bucket_iam_member",
            "state_planner",
            bucket_iam("roles/storage.objectViewer", f"serviceAccount:{PLANNER}"),
        ),
    ]
    return out


def make_rc(res, actions, before, after, unknown=None, previous=None):
    rc = {
        "address": res["address"],
        "mode": res["mode"],
        "type": res["type"],
        "name": res["name"],
        "provider_name": PROVIDER,
        "change": {
            "actions": actions,
            "before": before,
            "after": after,
            "after_unknown": unknown if unknown is not None else {},
            "before_sensitive": {},
            "after_sensitive": {},
        },
    }
    if res["index"] is not None:
        rc["index"] = res["index"]
    if previous:
        rc["previous_address"] = previous
    return rc


def configuration():
    def res(address, type_, **expressions):
        return {
            "address": address,
            "mode": "managed",
            "type": type_,
            "name": address.split(".")[1],
            "provider_config_key": "google",
            "expressions": expressions,
            "schema_version": 0,
        }

    resources = [
        res("google_project_service.apis", "google_project_service"),
        res("google_storage_bucket.state", "google_storage_bucket"),
        res(
            "google_iam_workload_identity_pool.github",
            "google_iam_workload_identity_pool",
        ),
        res(
            "google_iam_workload_identity_pool_provider.github",
            "google_iam_workload_identity_pool_provider",
            attribute_condition={
                "references": [
                    "var.github_repository_id",
                    "var.github_repository_owner_id",
                ]
            },
        ),
        res("google_service_account.deployer", "google_service_account"),
        res("google_service_account.planner", "google_service_account"),
        res(
            "google_service_account_iam_member.deployer_wif",
            "google_service_account_iam_member",
        ),
        res(
            "google_service_account_iam_member.planner_wif",
            "google_service_account_iam_member",
        ),
        res(
            "google_service_account_iam_member.deployer_wif_by_id",
            "google_service_account_iam_member",
        ),
        res(
            "google_service_account_iam_member.planner_wif_by_id",
            "google_service_account_iam_member",
        ),
        res("google_project_iam_member.deployer", "google_project_iam_member"),
        res("google_project_iam_member.planner_viewer", "google_project_iam_member"),
        res(
            "google_project_iam_custom_role.planner_extra",
            "google_project_iam_custom_role",
        ),
        res("google_project_iam_member.planner_extra", "google_project_iam_member"),
        res(
            "google_storage_bucket_iam_member.state_deployer",
            "google_storage_bucket_iam_member",
        ),
        res(
            "google_storage_bucket_iam_member.state_planner",
            "google_storage_bucket_iam_member",
        ),
        res("google_billing_budget.monthly", "google_billing_budget"),
    ]
    data = res("data.google_project.this", "google_project")
    data["address"] = "data.google_project.this"
    data["mode"] = "data"
    data["name"] = "this"
    resources.append(data)
    names = [
        "billing_account_id",
        "budget_amount",
        "budget_currency",
        "environment",
        "github_repository",
        "github_repository_id",
        "github_repository_owner_id",
        "project_id",
        "region",
        "retain_legacy_github_bindings",
    ]
    return {
        "provider_config": {
            "google": {
                "name": "google",
                "full_name": PROVIDER,
                "version_constraint": "~> 6.0",
                "expressions": {
                    "project": {"references": ["var.project_id"]},
                    "region": {"references": ["var.region"]},
                    "user_project_override": {"constant_value": True},
                    "billing_project": {"references": ["var.project_id"]},
                },
            }
        },
        "root_module": {
            "resources": resources,
            "variables": {name: {} for name in names},
            "outputs": {
                "state_bucket": {"expression": {}},
                "workload_identity_provider": {"expression": {}},
            },
        },
    }


def variables(retain):
    def value(v):
        return {"value": v}

    return {
        "project_id": value(PROJECT),
        "environment": value("dev"),
        "region": value("europe-west1"),
        "github_repository_id": value(REPO_ID),
        "github_repository_owner_id": value(OWNER_ID),
        "github_repository": value(LEGACY),
        "retain_legacy_github_bindings": value(retain),
        "billing_account_id": value("SECRET-BILLING-ID"),
        "budget_amount": value(5),
        "budget_currency": value("EUR"),
    }


def wrap(rcs, retain, state_resources):
    return {
        "format_version": "1.2",
        "terraform_version": "1.13.5",
        "variables": variables(retain),
        "planned_values": {"root_module": {}},
        "resource_changes": rcs,
        "configuration": configuration(),
        "prior_state": {
            "format_version": "1.0",
            "values": {
                "root_module": {
                    "resources": [{"address": r["address"]} for r in state_resources]
                }
            },
        },
        "timestamp": "2026-12-22T00:00:00Z",
        "applyable": True,
        "complete": True,
        "errored": False,
    }


def _noop(res):
    return make_rc(res, ["no-op"], res["attrs"], res["attrs"])


def identity_add_plan():
    """Live state before identity-add (slug condition, old lifecycle)."""
    before_provider = provider(OLD_CONDITION, MAPPING_LEGACY_ONLY)
    live = baseline_resources(
        "identity-add",
        RULES_OLD,
        [p for p in PERMISSIONS if p != "cloudtasks.queues.getIamPolicy"],
        before_provider,
    )
    rcs = []
    for res in live:
        address = res["address"]
        attrs = res["attrs"]
        if address == "google_iam_workload_identity_pool_provider.github":
            after = provider(CONDITION, MAPPING_ADD)
            rcs.append(make_rc(res, ["update"], attrs, after))
        elif address == "google_storage_bucket.state":
            rcs.append(make_rc(res, ["update"], attrs, bucket(RULES_FULL)))
        elif address == "google_project_iam_custom_role.planner_extra":
            rcs.append(make_rc(res, ["update"], attrs, custom_role(PERMISSIONS)))
        elif address.endswith("_wif_by_id"):
            after = dict(attrs)
            unknown = {"id": True, "etag": True}
            after.pop("id")
            after.pop("etag")
            rcs.append(make_rc(res, ["create"], None, after, unknown))
        elif address in PENDING_ROLES:
            after = dict(attrs)
            after.pop("id")
            after.pop("etag")
            rcs.append(
                make_rc(res, ["create"], None, after, {"id": True, "etag": True})
            )
        elif address.endswith("_wif[0]"):
            previous = address.replace("[0]", "")
            rcs.append(make_rc(res, ["no-op"], attrs, attrs, previous=previous))
        else:
            rcs.append(_noop(res))
    # Terraform does not list the new members or the new role grants in the prior state.
    state = [
        r
        for r in live
        if not r["address"].endswith("_wif_by_id") and r["address"] not in PENDING_ROLES
    ]
    rcs.append(data_read())
    return wrap(rcs, True, state)


def data_read():
    return {
        "address": "data.google_project.this",
        "mode": "data",
        "type": "google_project",
        "name": "this",
        "provider_name": PROVIDER,
        "change": {
            "actions": ["read"],
            "before": None,
            "after": {"project_id": PROJECT, "number": PROJECT_NUMBER},
            "after_unknown": {},
            "before_sensitive": False,
            "after_sensitive": {},
        },
    }


def identity_prune_plan():
    """Live state after identity-add and before identity-prune."""
    live = baseline_resources(
        "identity-prune", RULES_FULL, PERMISSIONS, provider(CONDITION, MAPPING_ADD)
    )
    rcs = []
    for res in live:
        address = res["address"]
        attrs = res["attrs"]
        if address == "google_iam_workload_identity_pool_provider.github":
            rcs.append(
                make_rc(res, ["update"], attrs, provider(CONDITION, MAPPING_PRUNE))
            )
        elif address.endswith("_wif[0]"):
            rcs.append(make_rc(res, ["delete"], attrs, None))
        else:
            rcs.append(_noop(res))
    rcs.append(data_read())
    return wrap(rcs, False, live)


def all_no_op(stage):
    """A re-plan after the stage was applied: nothing left to do."""
    if stage == "identity-add":
        live = baseline_resources(
            "identity-add", RULES_FULL, PERMISSIONS, provider(CONDITION, MAPPING_ADD)
        )
        retain = True
    else:
        live = baseline_resources(
            "identity-prune-after",
            RULES_FULL,
            PERMISSIONS,
            provider(CONDITION, MAPPING_PRUNE),
        )
        retain = False
    rcs = [_noop(r) for r in live]
    return wrap(rcs, retain, live)


def good(stage):
    # A JSON round trip breaks the sharing between before and after that deepcopy keeps.
    plan = identity_add_plan() if stage == "identity-add" else identity_prune_plan()
    return json.loads(json.dumps(plan))


def find(plan, address):
    for rc in plan["resource_changes"]:
        if rc["address"] == address:
            return rc
    raise KeyError(address)
