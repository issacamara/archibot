"""Tests of infra/bootstrap/guard/guard.py (issue #133, AC-1 to AC-4).

Fixtures are hand-built (tests/bootstrap_guard_plans.py), not captured from a real plan.
Each AC-2 item has its own test; the helper `denied` asserts the guard fails for the
expected reason, so a test cannot pass for an unrelated failure.
"""

import ast
import copy
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from tests import bootstrap_guard_plans as P

ROOT = Path(__file__).resolve().parents[1]
GUARD_DIR = ROOT / "infra" / "bootstrap" / "guard"
GUARD_PATH = GUARD_DIR / "guard.py"
STAGES = ("identity-add", "identity-prune")

_spec = importlib.util.spec_from_file_location("bootstrap_guard", GUARD_PATH)
assert _spec and _spec.loader
guard = importlib.util.module_from_spec(_spec)
sys.modules["bootstrap_guard"] = guard
_spec.loader.exec_module(guard)


def run(plan, stage="identity-add", repo=P.REPO_ID, owner=P.OWNER_ID):
    raw = plan if isinstance(plan, bytes) else json.dumps(plan).encode()
    return guard.evaluate(stage, raw, repo, owner)


def allowed(plan, stage="identity-add"):
    ok, summary = run(plan, stage)
    assert ok, summary
    return summary


def denied(plan, expect, stage="identity-add"):
    ok, summary = run(plan, stage)
    assert not ok, "the guard passed a plan it must reject"
    assert expect in summary, summary
    assert summary.startswith("## Bootstrap stage guard: FAIL")
    return summary


def rc(plan, address):
    return P.find(plan, address)


PROVIDER = "google_iam_workload_identity_pool_provider.github"
BUCKET = "google_storage_bucket.state"
ROLE = "google_project_iam_custom_role.planner_extra"
QUEUE = f'{P.GOOGLE_PROJECT}.deployer["roles/cloudtasks.queueAdmin"]'
DEPLOYER_BY_ID = f"{P.GOOGLE_SA_IAM}.deployer_wif_by_id"
LEGACY_DEPLOYER = f"{P.GOOGLE_SA_IAM}.deployer_wif[0]"
PROTECTED = [
    BUCKET,
    "google_iam_workload_identity_pool.github",
    PROVIDER,
    "google_service_account.deployer",
    "google_service_account.planner",
    "google_billing_budget.monthly",
    f'google_project_service.apis["{P.APIS[0]}"]',
]


# ----------------------------------------------------------------
# AC-1: expected plans pass
# ----------------------------------------------------------------


def test_ac1_identity_add_expected_plan_passes():
    summary = allowed(P.good("identity-add"), "identity-add")
    assert "PASS" in summary
    for expected in (
        "google_service_account_iam_member.deployer_wif_by_id",
        "google_service_account_iam_member.planner_wif_by_id",
        'deployer["roles/cloudtasks.queueAdmin"]',
        "cloudtasks.queues.getIamPolicy",
        "google_storage_bucket.state",
    ):
        assert expected in summary
    assert "delete" not in summary.split("### Resource changes")[1].split("###")[0]


def test_ac1_identity_prune_expected_plan_passes():
    summary = allowed(P.good("identity-prune"), "identity-prune")
    table = summary.split("### Resource changes")[1].split("###")[0]
    assert table.count("`delete`") == 2
    assert "deployer_wif[0]" in table and "planner_wif[0]" in table
    assert "google_storage_bucket" not in table


@pytest.mark.parametrize("stage", STAGES)
def test_ac1_replan_after_the_stage_passes(stage):
    allowed(P.all_no_op(stage), stage)


def test_ac1_retry_after_partial_apply_passes():
    plan = P.good("identity-add")
    for address in (DEPLOYER_BY_ID, QUEUE):
        entry = rc(plan, address)
        attrs = copy.deepcopy(entry["change"]["after"])
        attrs["id"], attrs["etag"] = "existing", "CAE="
        entry["change"].update(
            actions=["no-op"], before=attrs, after=attrs, after_unknown={}
        )
    allowed(plan)


def test_ac1_moved_rename_without_previous_address_passes():
    plan = P.good("identity-add")
    del rc(plan, LEGACY_DEPLOYER)["previous_address"]
    allowed(plan)


def test_ac1_stage_must_match_plan_variable():
    denied(P.good("identity-add"), "retain_legacy_github_bindings", "identity-prune")
    denied(P.good("identity-prune"), "retain_legacy_github_bindings", "identity-add")


# ----------------------------------------------------------------
# AC-2: one test per item that must fail
# ----------------------------------------------------------------


@pytest.mark.parametrize("address", PROTECTED)
@pytest.mark.parametrize(
    "actions", [["delete"], ["delete", "create"], ["create", "delete"], ["create"]]
)
def test_ac2_protected_address_delete_replace_or_create(address, actions):
    plan = P.good("identity-add")
    entry = rc(plan, address)["change"]
    entry["actions"] = actions
    if actions == ["delete"]:
        entry["after"] = None
    elif actions == ["create"]:
        entry["before"] = None
    denied(plan, "is not allowed")


def test_ac2_protected_address_missing_from_state_and_plan():
    plan = P.good("identity-add")
    plan["resource_changes"] = [
        r
        for r in plan["resource_changes"]
        if r["address"] != "google_billing_budget.monthly"
    ]
    denied(plan, "expected resource missing")


@pytest.mark.parametrize(
    "role", ["roles/owner", "roles/editor", "roles/iam.securityAdmin"]
)
def test_ac2_forbidden_role(role):
    plan = P.good("identity-add")
    rc(plan, QUEUE)["change"]["after"]["role"] = role
    denied(plan, "role is not the allowed role")


def test_ac2_forbidden_role_on_a_new_address():
    plan = P.good("identity-add")
    clone = copy.deepcopy(rc(plan, QUEUE))
    clone["address"] = f'{P.GOOGLE_PROJECT}.deployer["roles/owner"]'
    clone["index"] = "roles/owner"
    clone["change"]["after"]["role"] = "roles/owner"
    plan["resource_changes"].append(clone)
    denied(plan, "unexpected resource address")


@pytest.mark.parametrize("operation", ["add", "remove", "replace"])
def test_ac2_extra_custom_role_permission(operation):
    plan = P.good("identity-add")
    permissions = rc(plan, ROLE)["change"]["after"]["permissions"]
    if operation == "add":
        permissions.append("iam.serviceAccounts.getAccessToken")
    elif operation == "remove":
        permissions.remove("storage.buckets.get")
    else:
        permissions[0] = "resourcemanager.projects.setIamPolicy"
    summary = denied(plan, "custom role")
    assert "permission list differs" in summary or "allowed additions" in summary


def test_ac2_extra_custom_role_permission_in_noop_prune():
    plan = P.good("identity-prune")
    change = rc(plan, ROLE)["change"]
    change["before"]["permissions"].append("iam.roles.create")
    change["after"]["permissions"].append("iam.roles.create")
    denied(plan, "permission list differs", "identity-prune")


@pytest.mark.parametrize(
    "bad",
    [
        'assertion.repository_id == "1234567890"',
        P.CONDITION.replace("&&", "||"),
        P.CONDITION.replace(P.OWNER_ID, "1"),
        P.CONDITION.replace(P.REPO_ID, "9"),
        'assertion.repository == "issacamara/archibot"',
        "true",
        "",
        P.CONDITION + " ",
    ],
)
def test_ac2_weakened_or_altered_provider_condition(bad):
    plan = P.good("identity-add")
    rc(plan, PROVIDER)["change"]["after"]["attribute_condition"] = bad
    denied(plan, "attribute_condition differs")


def test_ac2_provider_condition_changed_in_prune_stage():
    plan = P.good("identity-prune")
    rc(plan, PROVIDER)["change"]["after"]["attribute_condition"] = "true"
    denied(plan, "attribute_condition differs", "identity-prune")


def test_ac2_provider_condition_unknown_after_apply_cannot_hide_a_change():
    plan = P.good("identity-add")
    change = rc(plan, PROVIDER)["change"]
    del change["after"]["attribute_condition"]
    change["after_unknown"] = {"attribute_condition": True}
    denied(plan, "unknown after apply")


@pytest.mark.parametrize(
    "mutate",
    [
        lambda m: m.update({"attribute.actor": "assertion.actor"}),
        lambda m: m.update({"google.subject": "assertion.repository"}),
        lambda m: m.pop("attribute.repository_ref"),
        lambda m: m.pop("attribute.repository_id"),
    ],
)
def test_ac2_extra_or_changed_attribute_mapping(mutate):
    plan = P.good("identity-add")
    mutate(rc(plan, PROVIDER)["change"]["after"]["attribute_mapping"])
    denied(plan, "attribute_mapping differs")


def test_ac2_prune_must_remove_exactly_the_two_legacy_mappings():
    plan = P.good("identity-prune")
    after = rc(plan, PROVIDER)["change"]["after"]
    after["attribute_mapping"]["attribute.repository_ref"] = "assertion.repository"
    after["attribute_mapping"].pop("attribute.repository_id")
    denied(plan, "attribute_mapping differs", "identity-prune")


def test_ac2_prune_provider_change_must_be_a_removal():
    plan = P.good("identity-prune")
    change = rc(plan, PROVIDER)["change"]
    change["before"]["attribute_mapping"].pop("attribute.repository")
    change["after"]["attribute_mapping"]["attribute.repository"] = (
        "assertion.repository"
    )
    denied(plan, "attribute_mapping differs", "identity-prune")


def new_resource(plan, type_, name, attrs=None):
    entry = {
        "address": f"{type_}.{name}",
        "mode": "managed",
        "type": type_,
        "name": name,
        "provider_name": P.PROVIDER,
        "change": {
            "actions": ["create"],
            "before": None,
            "after": attrs or {},
            "after_unknown": {},
            "before_sensitive": {},
            "after_sensitive": {},
        },
    }
    plan["resource_changes"].append(entry)
    return entry


def test_ac2_new_service_account_key():
    plan = P.good("identity-add")
    new_resource(plan, "google_service_account_key", "runner")
    plan["configuration"]["root_module"]["resources"].append(
        {
            "address": "google_service_account_key.runner",
            "mode": "managed",
            "type": "google_service_account_key",
            "name": "runner",
            "provider_config_key": "google",
            "expressions": {},
        }
    )
    summary = denied(plan, "unexpected resource address")
    assert "configuration resources differ" in summary


@pytest.mark.parametrize(
    "type_",
    [
        "google_project_iam_binding",
        "google_service_account_iam_binding",
        "google_storage_bucket_iam_binding",
    ],
)
def test_ac2_iam_binding(type_):
    plan = P.good("identity-add")
    new_resource(
        plan, type_, "extra", {"role": "roles/viewer", "members": ["allUsers"]}
    )
    denied(plan, "unexpected resource address")


@pytest.mark.parametrize(
    "type_",
    [
        "google_project_iam_policy",
        "google_service_account_iam_policy",
        "google_storage_bucket_iam_policy",
    ],
)
def test_ac2_iam_policy(type_):
    plan = P.good("identity-add")
    new_resource(plan, type_, "extra", {"policy_data": "{}"})
    denied(plan, "unexpected resource address")


def test_ac2_extra_service_account():
    plan = P.good("identity-add")
    new_resource(plan, "google_service_account", "extra", {"account_id": "extra"})
    denied(plan, "unexpected resource address")


def test_ac2_extra_workload_identity_pool():
    plan = P.good("identity-add")
    new_resource(plan, "google_iam_workload_identity_pool", "extra", {})
    denied(plan, "unexpected resource address")


def test_ac2_extra_member_on_an_existing_address():
    plan = P.good("identity-add")
    clone = copy.deepcopy(rc(plan, QUEUE))
    clone["index"] = "roles/viewer"
    clone["address"] = f'{P.GOOGLE_PROJECT}.deployer["roles/viewer"]'
    plan["resource_changes"].append(clone)
    denied(plan, "unexpected resource address")


@pytest.mark.parametrize(
    "member",
    [
        "serviceAccount:bootstrap-runner@dev-archibot.iam.gserviceaccount.com",
        "serviceAccount:Bootstrap-Runner@dev-archibot.iam.gserviceaccount.com",
        "serviceAccount:bootstrap_runner@dev-archibot.iam.gserviceaccount.com",
    ],
)
def test_ac2_runner_member_or_email_reference(member):
    plan = P.good("identity-add")
    rc(plan, QUEUE)["change"]["after"]["member"] = member
    summary = denied(plan, "bootstrap-runner")
    assert "member is not on the allowlist" in summary


def test_ac2_runner_reference_anywhere_in_the_plan():
    plan = P.good("identity-add")
    plan["output_changes"] = {}
    plan["variables"]["project_id"]["description"] = "bootstrap-runner@x"
    denied(plan, "bootstrap-runner")


def test_ac2_runner_reference_in_a_key():
    plan = P.good("identity-add")
    rc(plan, BUCKET)["change"]["after"]["labels"] = {"bootstrap-runner": "x"}
    denied(plan, "bootstrap-runner")


def test_ac2_member_outside_the_allowlist_and_wrong_repository_id():
    plan = P.good("identity-add")
    member = rc(plan, DEPLOYER_BY_ID)["change"]["after"]["member"]
    rc(plan, DEPLOYER_BY_ID)["change"]["after"]["member"] = member.replace(
        P.REPO_ID, "42"
    )
    denied(plan, "member is not on the allowlist")
    plan = P.good("identity-add")
    rc(plan, QUEUE)["change"]["after"]["member"] = "allUsers"
    denied(plan, "member is not on the allowlist")


def test_ac2_planner_principal_set_on_the_deployer():
    plan = P.good("identity-add")
    rc(plan, DEPLOYER_BY_ID)["change"]["after"]["member"] = P.MEMBER_PLANNER_ID
    denied(plan, "member is not on the allowlist")


@pytest.mark.parametrize(
    "address,side",
    [
        (QUEUE, "after"),
        (f"{P.GOOGLE_PROJECT}.planner_viewer", "both"),
        (f"{P.GOOGLE_SA_IAM}.planner_wif_by_id", "after"),
        ("google_storage_bucket_iam_member.state_deployer", "both"),
    ],
)
def test_ac2_iam_condition_on_a_managed_resource(address, side):
    plan = P.good("identity-add")
    change = rc(plan, address)["change"]
    cond = [{"title": "t", "expression": "true", "description": ""}]
    change["after"]["condition"] = cond
    if side == "both":
        change["before"]["condition"] = cond
    ok, summary = run(plan)
    assert not ok
    assert (
        "IAM condition on a managed resource" in summary
        or "outside the specification" in summary
    )


def test_ac2_iam_condition_unknown_after_apply():
    plan = P.good("identity-add")
    rc(plan, QUEUE)["change"]["after_unknown"]["condition"] = [{"expression": True}]
    denied(plan, "unknown after apply")


def test_ac2_iam_condition_in_configuration():
    plan = P.good("identity-add")
    for res in plan["configuration"]["root_module"]["resources"]:
        if res["address"] == "google_project_iam_member.deployer":
            res["expressions"]["condition"] = [
                {"expression": {"constant_value": "true"}}
            ]
    denied(plan, "IAM resource configures a condition")


@pytest.mark.parametrize(
    "mutate",
    [
        lambda a: a.__setitem__("force_destroy", True),
        lambda a: a.__setitem__("location", "US"),
        lambda a: a.__setitem__("public_access_prevention", "inherited"),
        lambda a: a.__setitem__("versioning", [{"enabled": False}]),
        lambda a: a.__setitem__("uniform_bucket_level_access", False),
        lambda a: a.__setitem__("labels", {"x": "y"}),
    ],
)
def test_ac2_bucket_update_outside_the_lifecycle_attribute(mutate):
    plan = P.good("identity-add")
    mutate(rc(plan, BUCKET)["change"]["after"])
    denied(plan, "outside the specification")


@pytest.mark.parametrize(
    "mutate",
    [
        lambda rules: rules.append(P.rule(age=1)),
        lambda rules: rules.pop(),
        lambda rules: rules[0]["action"][0].update(type="SetStorageClass"),
        lambda rules: rules[0]["condition"][0].update(days_since_noncurrent_time=0),
        lambda rules: rules[1]["condition"][0].update(matches_prefix=[""]),
        lambda rules: rules[1]["condition"][0].update(matches_prefix=["state/"]),
        lambda rules: rules[2]["condition"][0].update(num_newer_versions=1),
        lambda rules: rules[2]["condition"][0].update(matches_suffix=[".tfstate"]),
    ],
)
def test_ac2_bucket_lifecycle_content_is_exactly_main_tf(mutate):
    plan = P.good("identity-add")
    mutate(rc(plan, BUCKET)["change"]["after"]["lifecycle_rule"])
    denied(plan, "lifecycle")


@pytest.mark.parametrize(
    "attr, flag",
    [
        ("age", "send_age_if_zero"),
        ("days_since_custom_time", "send_days_since_custom_time_if_zero"),
        ("num_newer_versions", "send_num_newer_versions_if_zero"),
    ],
)
def test_ac2_bucket_lifecycle_deliberate_zero_is_a_value(attr, flag):
    plan = P.good("identity-add")
    cond = rc(plan, BUCKET)["change"]["after"]["lifecycle_rule"][0]["condition"][0]
    cond.update({attr: 0, flag: True})
    denied(plan, "lifecycle")


@pytest.mark.parametrize("address", P.PENDING_ROLES)
def test_ac2_prune_cannot_create_a_deployer_role(address):
    plan = P.good("identity-prune")
    change = rc(plan, address)["change"]
    change.update(actions=["create"], before=None)
    denied(plan, "is not allowed", "identity-prune")


@pytest.mark.parametrize(
    "attr", ["age", "days_since_custom_time", "num_newer_versions"]
)
def test_ac2_bucket_lifecycle_false_is_not_zero(attr):
    plan = P.good("identity-add")
    cond = rc(plan, BUCKET)["change"]["after"]["lifecycle_rule"][0]["condition"][0]
    cond[attr] = False
    denied(plan, "lifecycle")


def test_ac2_bucket_lifecycle_unknown_condition_cannot_hide_a_value():
    plan = P.good("identity-add")
    change = rc(plan, BUCKET)["change"]
    change["after_unknown"] = {
        "lifecycle_rule": [{}, {"condition": [{"age": True}]}, {}]
    }
    denied(plan, "lifecycle rule is outside the allowed shape")


def test_ac2_bucket_lifecycle_unknown_with_state_is_any():
    plan = P.good("identity-add")
    change = rc(plan, BUCKET)["change"]
    rules = change["after"]["lifecycle_rule"]
    rules[0]["condition"][0].pop("with_state")
    change["after_unknown"] = {
        "lifecycle_rule": [{"condition": [{"with_state": True}]}, {}, {}]
    }
    allowed(plan)


@pytest.mark.parametrize("stage", STAGES)
def test_ac2_empty_state_everything_would_be_created(stage):
    plan = P.good(stage)
    for entry in plan["resource_changes"]:
        change = entry["change"]
        if change["actions"] != ["read"]:
            change["actions"] = ["create"]
            change["before"] = None
    plan["prior_state"] = {"format_version": "1.0"}
    summary = denied(plan, "prior state is empty", stage)
    assert "is not allowed" in summary


def test_ac2_wrong_state_prior_state_lacks_protected_resources():
    plan = P.good("identity-add")
    resources = plan["prior_state"]["values"]["root_module"]["resources"]
    plan["prior_state"]["values"]["root_module"]["resources"] = [
        r for r in resources if r["address"] != BUCKET
    ]
    denied(plan, "protected address missing from prior state")


def test_ac2_configuration_with_an_extra_data_source():
    plan = P.good("identity-add")
    plan["configuration"]["root_module"]["resources"].append(
        {
            "address": "data.external.leak",
            "mode": "data",
            "type": "external",
            "name": "leak",
            "provider_config_key": "external",
            "expressions": {"program": {"constant_value": ["sh"]}},
        }
    )
    summary = denied(plan, "configuration resources differ")
    assert "other than google" in summary


def test_ac2_configuration_with_an_extra_google_data_source():
    plan = P.good("identity-add")
    plan["configuration"]["root_module"]["resources"].append(
        {
            "address": "data.google_client_config.default",
            "mode": "data",
            "type": "google_client_config",
            "name": "default",
            "provider_config_key": "google",
            "expressions": {},
        }
    )
    denied(plan, "configuration resources differ")


def test_ac2_configuration_with_a_provisioner():
    plan = P.good("identity-add")
    for res in plan["configuration"]["root_module"]["resources"]:
        if res["address"] == "google_service_account.deployer":
            res["provisioners"] = [{"type": "local-exec", "expressions": {}}]
    denied(plan, "has provisioners")


def test_ac2_configuration_with_a_module_call():
    plan = P.good("identity-add")
    plan["configuration"]["root_module"]["module_calls"] = {
        "evil": {"source": "../../elsewhere", "module": {"resources": []}}
    }
    denied(plan, "configuration calls a module")


def test_ac2_configuration_with_an_extra_provider():
    plan = P.good("identity-add")
    plan["configuration"]["provider_config"]["external"] = {"name": "external"}
    denied(plan, "providers are not exactly google")


def test_ac2_configuration_provider_settings_changed():
    for key, value in (
        ("project", {"constant_value": "other-project"}),
        ("user_project_override", {"constant_value": False}),
        ("impersonate_service_account", {"constant_value": "x"}),
    ):
        plan = P.good("identity-add")
        plan["configuration"]["provider_config"]["google"]["expressions"][key] = value
        denied(plan, "google provider configuration differs")
    plan = P.good("identity-add")
    plan["configuration"]["provider_config"]["google"]["version_constraint"] = ">= 5.0"
    denied(plan, "google provider configuration differs")


def test_ac2_configuration_provider_condition_no_longer_from_the_ids():
    plan = P.good("identity-add")
    for res in plan["configuration"]["root_module"]["resources"]:
        if res["address"] == PROVIDER:
            res["expressions"]["attribute_condition"] = {"constant_value": "true"}
    denied(plan, "no longer derives from the two ID variables")


def test_ac2_configuration_resource_missing_or_extra_variable():
    plan = P.good("identity-add")
    plan["configuration"]["root_module"]["resources"].pop(0)
    denied(plan, "configuration resources differ")
    plan = P.good("identity-add")
    plan["configuration"]["root_module"]["variables"]["extra"] = {}
    denied(plan, "configuration variables differ")


# ----------------------------------------------------------------
# Deny by default: actions, attributes, schema
# ----------------------------------------------------------------


def test_deny_unknown_resource_type_at_a_known_address():
    plan = P.good("identity-add")
    rc(plan, QUEUE)["type"] = "google_project_iam_binding"
    denied(plan, "type, mode or provider differs")


def test_deny_unknown_address():
    plan = P.good("identity-add")
    rc(plan, QUEUE)["address"] = f"{P.GOOGLE_PROJECT}.sneaky"
    denied(plan, "unexpected resource address")


def test_deny_address_that_does_not_match_name_and_index():
    plan = P.good("identity-add")
    rc(plan, QUEUE)["index"] = "roles/owner"
    denied(plan, "address does not match")


@pytest.mark.parametrize(
    "actions", [["read"], ["forget"], ["update"], ["delete"], ["no-op", "update"], []]
)
def test_deny_unknown_or_extra_actions_on_a_no_op_resource(actions):
    plan = P.good("identity-add")
    rc(plan, "google_billing_budget.monthly")["change"]["actions"] = actions
    denied(plan, "is not allowed")


def test_deny_replace_of_an_allowed_update_target():
    plan = P.good("identity-add")
    rc(plan, ROLE)["change"]["actions"] = ["delete", "create"]
    denied(plan, "is not allowed")


def test_deny_replace_paths_and_import():
    plan = P.good("identity-add")
    rc(plan, ROLE)["change"]["replace_paths"] = [["permissions"]]
    denied(plan, "replacement planned")
    plan = P.good("identity-add")
    rc(plan, ROLE)["change"]["importing"] = {"id": "x"}
    denied(plan, "import in plan")


def test_deny_no_op_that_differs():
    plan = P.good("identity-add")
    rc(plan, "google_service_account.planner")["change"]["after"]["display_name"] = "x"
    denied(plan, "no-op change differs")


def test_deny_unknown_attribute_on_an_updated_resource():
    plan = P.good("identity-add")
    rc(plan, BUCKET)["change"]["after"]["unexpected_attribute"] = "x"
    denied(plan, "outside the specification")
    plan = P.good("identity-add")
    rc(plan, QUEUE)["change"]["after"]["surprise"] = "x"
    denied(plan, "outside the specification")


def test_deny_after_unknown_cannot_hide_a_change_on_a_no_op():
    plan = P.good("identity-add")
    change = rc(plan, "google_service_account.deployer")["change"]
    change["after_unknown"] = {"email": True}
    del change["after"]["email"]
    denied(plan, "no-op change differs")


def test_deny_after_unknown_on_an_allowed_path_still_needs_a_known_value():
    plan = P.good("identity-add")
    change = rc(plan, ROLE)["change"]
    change["after_unknown"] = {"permissions": True}
    del change["after"]["permissions"]
    denied(plan, "unknown after apply")


@pytest.mark.parametrize("side", ["before_sensitive", "after_sensitive"])
def test_deny_sensitive_values(side):
    plan = P.good("identity-add")
    rc(plan, ROLE)["change"][side] = {"permissions": True}
    denied(plan, "sensitive values in change")


def test_deny_unexpected_create_attribute_and_unknown_member():
    plan = P.good("identity-add")
    change = rc(plan, QUEUE)["change"]
    change["after_unknown"]["member"] = True
    del change["after"]["member"]
    denied(plan, "unknown after apply")


def test_deny_delete_in_identity_add():
    plan = P.good("identity-add")
    change = rc(plan, LEGACY_DEPLOYER)["change"]
    change["actions"], change["after"] = ["delete"], None
    denied(plan, "is not allowed")


def test_deny_prune_that_deletes_anything_else():
    plan = P.good("identity-prune")
    change = rc(plan, DEPLOYER_BY_ID)["change"]
    change["actions"], change["after"] = ["delete"], None
    denied(plan, "is not allowed", "identity-prune")


def test_deny_prune_that_creates_or_updates_anything_else():
    plan = P.good("identity-prune")
    change = rc(plan, BUCKET)["change"]
    change["actions"] = ["update"]
    change["after"]["lifecycle_rule"] = [P.rule(days=30)]
    denied(plan, "is not allowed", "identity-prune")


def test_deny_prune_with_a_legacy_member_whose_value_changed():
    plan = P.good("identity-prune")
    change = rc(plan, LEGACY_DEPLOYER)["change"]
    change["before"]["member"] = "allUsers"
    denied(plan, "member is not on the allowlist", "identity-prune")


def test_deny_unexpected_previous_address():
    plan = P.good("identity-add")
    rc(plan, "google_service_account.planner")["previous_address"] = (
        "google_service_account.x"
    )
    denied(plan, "unexpected previous address")
    plan = P.good("identity-add")
    rc(plan, LEGACY_DEPLOYER)["previous_address"] = f"{P.GOOGLE_SA_IAM}.planner_wif"
    denied(plan, "unexpected previous address")


def test_deny_duplicate_resource_change_and_missing_resource():
    plan = P.good("identity-add")
    plan["resource_changes"].append(copy.deepcopy(rc(plan, ROLE)))
    denied(plan, "duplicate resource change")
    plan = P.good("identity-add")
    plan["resource_changes"].remove(rc(plan, "google_service_account.deployer"))
    denied(plan, "expected resource missing")


def test_deny_module_or_deposed_resource_change():
    plan = P.good("identity-add")
    rc(plan, ROLE)["module_address"] = "module.x"
    denied(plan, "module or deposed")


def test_deny_project_mismatch_and_wrong_variables():
    plan = P.good("identity-add")
    rc(plan, QUEUE)["change"]["after"]["project"] = "prod-archibot"
    denied(plan, "IAM target differs")
    for name, value in (
        ("project_id", "prod-archibot"),
        ("environment", "prod"),
        ("github_repository_id", "42"),
        ("github_repository_owner_id", "43"),
        ("retain_legacy_github_bindings", "false"),
    ):
        plan = P.good("identity-add")
        plan["variables"][name]["value"] = value
        denied(plan, "variable differs from this run")
    plan = P.good("identity-add")
    del plan["variables"]["github_repository_id"]
    denied(plan, "required variable missing")
    plan = P.good("identity-add")
    plan["variables"]["extra"] = {"value": 1}
    denied(plan, "unexpected variable")


def test_deny_other_repository_or_owner_id_on_the_cli():
    ok, summary = run(P.good("identity-add"), repo="42")
    assert not ok and "variable differs" in summary
    ok, summary = run(P.good("identity-add"), owner="43")
    assert not ok and "variable differs" in summary


@pytest.mark.parametrize(
    "value", ["", "0", "01", "abc", "12 34", "-1", "9" * 21, "١٢٣"]
)
def test_deny_invalid_ids(value):
    ok, summary = run(P.good("identity-add"), repo=value)
    assert not ok and "numeric GitHub ID" in summary
    ok, _ = run(P.good("identity-add"), owner=value)
    assert not ok


def test_deny_resource_drift_cases():
    plan = P.good("identity-add")
    plan["resource_drift"] = [
        {
            "address": ROLE,
            "type": "google_project_iam_custom_role",
            "change": {"actions": ["update"], "before": {}, "after": {}},
        }
    ]
    allowed(plan)
    plan["resource_drift"][0]["change"]["actions"] = ["delete"]
    denied(plan, "removed outside Terraform")
    plan["resource_drift"][0]["address"] = "google_service_account_key.x"
    denied(plan, "drift on an unexpected address")


def test_moved_rename_may_appear_in_resource_drift():
    plan = P.good("identity-add")
    plan["resource_drift"] = [
        {
            "address": LEGACY_DEPLOYER,
            "previous_address": f"{P.GOOGLE_SA_IAM}.deployer_wif",
            "type": P.GOOGLE_SA_IAM,
            "change": {"actions": ["no-op"], "before": {}, "after": {}},
        }
    ]
    allowed(plan)


def test_deny_unexpected_top_level_keys_and_outputs():
    plan = P.good("identity-add")
    plan["deferred_changes"] = []
    denied(plan, "unexpected plan keys")
    plan = P.good("identity-add")
    plan["output_changes"] = {"extra": {}}
    denied(plan, "unexpected output changes")
    plan = P.good("identity-add")
    plan["errored"] = True
    denied(plan, "marked errored")


def test_deny_data_source_reading_another_project():
    plan = P.good("identity-add")
    rc(plan, "data.google_project.this")["change"]["after"]["project_id"] = "other"
    denied(plan, "pinned project")


def test_deny_project_numbers_that_differ_between_members():
    plan = P.good("identity-add")
    member = rc(plan, DEPLOYER_BY_ID)["change"]["after"]["member"]
    rc(plan, DEPLOYER_BY_ID)["change"]["after"]["member"] = member.replace(
        P.PROJECT_NUMBER, "999999999999"
    )
    denied(plan, "more than one project number")


def test_deny_oidc_changes():
    for mutate in (
        lambda o: o.update(issuer_uri="https://evil.example"),
        lambda o: o.update(allowed_audiences=["x"]),
        lambda o: o.update(jwks_json="{}"),
    ):
        plan = P.good("identity-add")
        mutate(rc(plan, PROVIDER)["change"]["after"]["oidc"][0])
        denied(plan, "OIDC issuer or audiences changed")


# ----------------------------------------------------------------
# Parsing: fail closed
# ----------------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"not json",
        b"[]",
        b"null",
        b'{"a": 1,}',
        b"\xef\xbb\xbf{}",
        b"\xff\xfe",
        b'{"format_version": NaN}',
        b'{"format_version": Infinity}',
        b'{"a": 1, "a": 2}',
        b"[" * 100000 + b"]" * 100000,
        b'{"x":' * 200 + b"1" + b"}" * 200,
    ],
)
def test_malformed_input_fails_closed(raw):
    ok, summary = run(raw)
    assert not ok
    assert "FAIL" in summary
    assert "Traceback" not in summary


def test_duplicate_keys_are_rejected_even_when_nested():
    text = json.dumps(P.good("identity-add"))
    text = text.replace('"errored": false', '"errored": false, "errored": false')
    ok, summary = run(text.encode())
    assert not ok and "not valid JSON" in summary or "duplicate" in summary


def test_oversized_plan_is_rejected(monkeypatch):
    monkeypatch.setattr(guard, "MAX_PLAN_BYTES", 1000)
    ok, summary = run(json.dumps(P.good("identity-add")).encode())
    assert not ok and "larger than" in summary


@pytest.mark.parametrize("version", ["1.0", "1.1", "1.3", "2.0", "", None, 1.2])
def test_unexpected_format_version_fails(version):
    plan = P.good("identity-add")
    plan["format_version"] = version
    denied(plan, "format_version")


@pytest.mark.parametrize("key", ["variables", "resource_changes", "configuration"])
def test_missing_required_sections_fail(key):
    plan = P.good("identity-add")
    del plan[key]
    denied(plan, f"plan lacks {key}")


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: p.update(resource_changes={}),
        lambda p: p.update(resource_changes=[1]),
        lambda p: p.update(variables=[]),
        lambda p: p.update(configuration=[]),
        lambda p: p["resource_changes"][0].update(change=None),
        lambda p: p["resource_changes"][0]["change"].update(actions="update"),
        lambda p: p["resource_changes"][0]["change"].update(after_unknown="x"),
        lambda p: p["resource_changes"][0]["change"].update(after_sensitive="x"),
        lambda p: p.update(resource_drift={}),
    ],
)
def test_unexpected_shapes_fail_closed(mutate):
    plan = P.good("identity-add")
    mutate(plan)
    ok, summary = run(plan)
    assert not ok and "Traceback" not in summary


def test_unknown_stage_and_spec_problems_fail(tmp_path):
    ok, summary = guard.evaluate("identity-x", b"{}", P.REPO_ID, P.OWNER_ID)
    assert not ok
    for name in (
        "baseline.json",
        "stage-identity-add.json",
        "allowed-roles.txt",
        "allowed-members.txt",
    ):
        (tmp_path / name).write_bytes((GUARD_DIR / name).read_bytes())
    (tmp_path / "allowed-roles.txt").write_text("roles/viewer\n")
    plan = json.dumps(P.good("identity-add")).encode()
    ok, summary = guard.evaluate("identity-add", plan, P.REPO_ID, P.OWNER_ID, tmp_path)
    assert not ok and "allowed-roles" in summary
    (tmp_path / "baseline.json").write_text("{}")
    ok, summary = guard.evaluate("identity-add", plan, P.REPO_ID, P.OWNER_ID, tmp_path)
    assert not ok
    ok, _ = guard.evaluate(
        "identity-add", plan, P.REPO_ID, P.OWNER_ID, tmp_path / "none"
    )
    assert not ok


def test_specification_files_are_consistent():
    for stage in STAGES:
        spec = guard.Spec(stage, P.REPO_ID, P.OWNER_ID, GUARD_DIR)
        for address, entry in spec.table.items():
            if entry.get("protected"):
                for actions in entry["actions"]:
                    assert "create" not in actions and "delete" not in actions
            for actions in entry["actions"]:
                assert actions not in (["delete", "create"], ["create", "delete"])
            iam = entry.get("iam")
            if iam:
                assert spec._expand(iam["role"]) in spec.roles
    assert "runner" not in (GUARD_DIR / "allowed-members.txt").read_text().replace(
        "# ", ""
    ).replace("bootstrap-runner is deliberately absent", "")


def test_stage_specifications_state_exactly_the_documented_changes():
    add = {
        e["address"]: e
        for e in json.loads((GUARD_DIR / "stage-identity-add.json").read_text())[
            "resources"
        ]
    }
    creates = {a for a, e in add.items() if [["create"], ["no-op"]] == e["actions"]}
    assert creates == {
        DEPLOYER_BY_ID,
        *P.PENDING_ROLES,
        f"{P.GOOGLE_SA_IAM}.planner_wif_by_id",
    }
    assert not any(["delete"] in e["actions"] for e in add.values())
    prune = {
        e["address"]
        for e in json.loads((GUARD_DIR / "stage-identity-prune.json").read_text())[
            "resources"
        ]
        if ["delete"] in e["actions"]
    }
    assert prune == {LEGACY_DEPLOYER, f"{P.GOOGLE_SA_IAM}.planner_wif[0]"}


# ----------------------------------------------------------------
# Specification matches infra/bootstrap/main.tf
# ----------------------------------------------------------------

MAIN_TF = (ROOT / "infra" / "bootstrap" / "main.tf").read_text()


def tf_list(name):
    block = re.search(rf"{name}\s*=\s*\[(.*?)\]", MAIN_TF, re.S)
    assert block
    return re.findall(r'"([^"]+)"', block.group(1))


def test_baseline_resources_equal_main_tf():
    baseline = json.loads((GUARD_DIR / "baseline.json").read_text())
    found = re.findall(r'^(resource|data) "([^"]+)" "([^"]+)"', MAIN_TF, re.M)
    from_main = sorted(
        (("data." if mode == "data" else "") + f"{type_}.{name}", type_)
        for mode, type_, name in found
    )
    from_spec = sorted(
        (e["address"], e["type"]) for e in baseline["configuration"]["resources"]
    )
    assert from_main == from_spec


def test_baseline_roles_apis_and_permissions_equal_main_tf():
    baseline = json.loads((GUARD_DIR / "baseline.json").read_text())
    entries = baseline["resources"]
    deployer = sorted(
        e["iam"]["role"]
        for e in entries
        if e["address"].startswith(f"{P.GOOGLE_PROJECT}.deployer[")
    )
    assert deployer == sorted(tf_list("deployer_roles"))
    apis = sorted(
        re.search(r'\["(.*)"\]', e["address"]).group(1)
        for e in entries
        if e["address"].startswith("google_project_service.apis[")
    )
    assert apis == sorted(tf_list("apis"))
    assert baseline["planner_permissions"] == tf_list("permissions")
    roles = set(
        line
        for line in (GUARD_DIR / "allowed-roles.txt").read_text().splitlines()
        if line and not line.startswith("#")
    )
    assert set(tf_list("deployer_roles")) <= roles
    assert len(roles) == len(tf_list("deployer_roles")) + 5


def test_baseline_lifecycle_provider_and_outputs_equal_main_tf():
    baseline = json.loads((GUARD_DIR / "baseline.json").read_text())
    assert MAIN_TF.count("lifecycle_rule {") == len(baseline["bucket_lifecycle_rules"])
    assert "days_since_noncurrent_time = 30" in MAIN_TF
    assert 'matches_prefix = ["bootstrap-plans/"]' in MAIN_TF
    expected = (
        'assertion.repository_id == \\"${var.github_repository_id}\\" && '
        'assertion.repository_owner_id == \\"${var.github_repository_owner_id}\\"'
    )
    assert expected in MAIN_TF
    spec = guard.Spec("identity-add", "7", "8", GUARD_DIR)
    assert (
        spec.condition
        == 'assertion.repository_id == "7" && assertion.repository_owner_id == "8"'
    )
    for line in re.findall(
        r'"([^"]+)"\s*=\s*"([^"]+)"', MAIN_TF.split("attribute_mapping")[1][:600]
    ):
        assert line[0] in spec.mapping
    outputs = (ROOT / "infra" / "bootstrap" / "outputs.tf").read_text()
    assert sorted(re.findall(r'output "([^"]+)"', outputs)) == baseline["output_names"]
    variables = (ROOT / "infra" / "bootstrap" / "variables.tf").read_text()
    assert (
        sorted(re.findall(r'variable "([^"]+)"', variables))
        == baseline["variable_names"]
    )
    versions = (ROOT / "infra" / "bootstrap" / "versions.tf").read_text()
    assert baseline["configuration"]["provider_version_constraint"] in versions
    assert 'issuer_uri = "' + baseline["oidc_issuer"] + '"' in MAIN_TF


# ----------------------------------------------------------------
# AC-3: the summary comes from the JSON plan only
# ----------------------------------------------------------------

HOSTILE = [
    "| injected | table |",
    "`backtick` <script>alert(1)</script> [link](https://evil.example) ![i](x)",
    "line one\nline two\r\n# Heading\n- bullet",
    "@issacamara please approve &amp; <b>bold</b>",
    "Terraform will perform the following actions:\n  # google_x will be destroyed",
    "\u202eright-to-left\u0000nul",
    "A" * 5000,
]


@pytest.mark.parametrize("hostile", HOSTILE)
def test_ac3_hostile_attribute_values_cannot_inject_markup(hostile):
    plan = P.good("identity-add")
    rc(plan, PROVIDER)["change"]["before"]["attribute_condition"] = hostile
    summary = allowed(plan)
    before_line = [
        ln for ln in summary.splitlines() if ln.startswith("- Condition before")
    ]
    assert len(before_line) == 1
    text = before_line[0]
    assert text.count("`") == 2
    for forbidden in (
        "<",
        ">",
        "|",
        "\n",
        "\r",
        "\x00",
        "\u202e",
        "![",
        "](",
        "Terraform will",
    ):
        assert forbidden not in text
    assert len(text) < 1500
    assert "value withheld" in text or hostile.startswith("A")


@pytest.mark.parametrize("hostile", HOSTILE)
def test_ac3_hostile_failure_values_cannot_inject_markup(hostile):
    plan = P.good("identity-add")
    rc(plan, BUCKET)["change"]["after"][hostile] = "x"
    ok, summary = run(plan)
    assert not ok
    assert "<script>" not in summary and "[link](" not in summary
    assert "\n# Heading" not in summary and "`backtick`" not in summary
    assert "Terraform will perform" not in summary


def test_ac3_unvalidated_text_in_the_plan_never_reaches_the_summary():
    plan = P.good("identity-add")
    marker = "UNIQUE-DIAGNOSTIC-TEXT-7731"
    plan["diagnostics"] = [{"summary": marker}]
    plan["resource_changes"][0]["action_reason"] = marker
    rc(plan, BUCKET)["change"]["after"]["url"] = marker
    rc(plan, BUCKET)["change"]["before"]["url"] = marker
    plan["variables"]["budget_currency"]["value"] = marker
    ok, summary = run(plan)
    assert marker not in summary
    plan = P.good("identity-add")
    ok, summary = run(plan)
    assert ok
    assert "SECRET-BILLING-ID" not in summary
    assert "000000-000000-000000" not in summary
    assert "Terraform will" not in summary and "Plan:" not in summary


def test_ac3_summary_is_bounded():
    plan = P.good("identity-add")
    for _ in range(guard.MAX_VIOLATIONS * 3):
        new_resource(plan, "google_service_account_key", "k" * 400)
    ok, summary = run(plan)
    assert not ok
    assert len(summary) < guard.MAX_SUMMARY_CHARS + 200
    assert "further violations omitted" in summary or summary.count("- ") <= 120
    plan = P.good("identity-add")
    big = {f"attribute.k{i}": "x" * 100 for i in range(3000)}
    rc(plan, PROVIDER)["change"]["before"]["attribute_mapping"].update(big)
    ok, summary = run(plan)
    assert len(summary) <= guard.MAX_SUMMARY_CHARS + 200


def test_ac3_summary_lists_the_reviewable_facts():
    summary = allowed(P.good("identity-add"))
    assert "Condition before" in summary and "Condition after" in summary
    assert "Mapping before" in summary and "Mapping after" in summary
    assert "added" in summary and "roles/cloudtasks.queueAdmin" in summary
    summary = allowed(P.good("identity-prune"), "identity-prune")
    assert "removed" in summary and "Mapping before" in summary


def test_ac3_escape_function():
    assert guard.esc("a|b`c<d>\n") == "a\\u007cb\\u0060c\\u003cd\\u003e\\u000a"
    assert guard.esc("x" * 400, 10) == "x" * 10 + "..."
    assert guard.esc({"k": 1}) == '\\u007b"k": 1\\u007d'
    assert guard.esc("\U0001f600") == "\\U0001f600"


# ----------------------------------------------------------------
# AC-4: no network or Terraform dependency, deterministic
# ----------------------------------------------------------------

STDLIB_ALLOWED = {"__future__", "argparse", "json", "re", "sys", "pathlib", "typing"}
BANNED_CALLS = {"eval", "exec", "compile", "__import__", "input", "system", "popen"}
BANNED_ATTRS = {"system", "popen", "Popen", "call", "exec", "eval", "urlopen"}


def test_ac4_imports_are_standard_library_and_minimal():
    tree = ast.parse(GUARD_PATH.read_text())
    modules = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            modules.add((node.module or "").split(".")[0])
    assert modules <= STDLIB_ALLOWED, modules


def test_ac4_no_eval_exec_or_process_calls():
    tree = ast.parse(GUARD_PATH.read_text())
    names, attrs = set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name):
                names.add(func.id)
            elif isinstance(func, ast.Attribute):
                attrs.add(func.attr)
    assert not names & BANNED_CALLS, names & BANNED_CALLS
    assert not attrs & BANNED_ATTRS, attrs & BANNED_ATTRS
    identifiers = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)} | {
        node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)
    }
    banned = {"subprocess", "socket", "urllib", "requests", "environ", "getenv"}
    assert not identifiers & banned, identifiers & banned


def test_ac4_deterministic_output():
    for stage in STAGES:
        plan = json.dumps(P.good(stage)).encode()
        first = run(plan, stage)
        assert all(run(plan, stage) == first for _ in range(3))
        reordered = json.dumps(P.good(stage), sort_keys=True).encode()
        assert run(reordered, stage) == first
    bad = P.good("identity-add")
    rc(bad, QUEUE)["change"]["after"]["role"] = "roles/owner"
    assert run(bad) == run(bad)


def test_ac4_runs_with_network_and_subprocess_disabled(monkeypatch):
    import socket

    def blocked(*args, **kwargs):
        raise AssertionError("the guard must not use the network or a process")

    monkeypatch.setattr(socket, "socket", blocked)
    monkeypatch.setattr(subprocess, "Popen", blocked)
    allowed(P.good("identity-add"))
    allowed(P.good("identity-prune"), "identity-prune")


# ----------------------------------------------------------------
# CLI contract shared with #134 and #135
# ----------------------------------------------------------------


def cli(tmp_path, plan, *args):
    path = tmp_path / "plan.json"
    path.write_bytes(plan if isinstance(plan, bytes) else json.dumps(plan).encode())
    command = [
        sys.executable,
        "-I",
        str(GUARD_PATH),
        "--stage",
        args[0],
        "--plan",
        str(path),
        "--repository-id",
        P.REPO_ID,
        "--owner-id",
        P.OWNER_ID,
    ]
    return subprocess.run(command, capture_output=True, text=True, check=False)  # noqa: S603


@pytest.mark.parametrize("stage", STAGES)
def test_cli_pass_exit_zero_and_summary_on_stdout(tmp_path, stage):
    result = cli(tmp_path, P.good(stage), stage)
    assert result.returncode == 0, result.stdout
    assert result.stdout.startswith("## Bootstrap stage guard: PASS")
    assert result.stderr == ""


def test_cli_fail_exit_one(tmp_path):
    plan = P.good("identity-add")
    rc(plan, QUEUE)["change"]["after"]["role"] = "roles/owner"
    result = cli(tmp_path, plan, "identity-add")
    assert result.returncode == 1
    assert "FAIL" in result.stdout


def test_cli_missing_plan_garbage_and_usage_errors(tmp_path):
    result = subprocess.run(  # noqa: S603
        [
            sys.executable,
            "-I",
            str(GUARD_PATH),
            "--stage",
            "identity-add",
            "--plan",
            str(tmp_path / "missing.json"),
            "--repository-id",
            "1",
            "--owner-id",
            "2",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1 and "FAIL" in result.stdout
    assert cli(tmp_path, b"{", "identity-add").returncode == 1
    for argv in ([], ["--stage", "apply"], ["--stage", "identity-add"]):
        result = subprocess.run(  # noqa: S603
            [sys.executable, "-I", str(GUARD_PATH), *argv],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 2


# ---------------------------------------------------------------------------
# Real Terraform plan shape (QA finding F1)
# ---------------------------------------------------------------------------

REAL = json.loads(
    (ROOT / "tests/fixtures/bootstrap_guard/real_plan_shape.json").read_text()
)


def checker(plan, stage="identity-add"):
    spec = guard.Spec(stage, P.REPO_ID, P.OWNER_ID, GUARD_DIR)
    return guard.Checker(spec, plan)


def test_real_plan_records_the_cli_boolean_as_a_string():
    assert REAL["variables"]["retain_legacy_github_bindings"]["value"] == "true"


@pytest.mark.parametrize(
    "stage,text", [("identity-add", "true"), ("identity-prune", "false")]
)
def test_string_form_of_the_retain_variable_passes(stage, text):
    plan = P.good(stage)
    plan["variables"]["retain_legacy_github_bindings"]["value"] = text
    allowed(plan, stage)


@pytest.mark.parametrize(
    "stage,wrong",
    [
        ("identity-add", "false"),
        ("identity-add", "True"),
        ("identity-add", " true"),
        ("identity-add", "true "),
        ("identity-add", "TRUE"),
        ("identity-add", "1"),
        ("identity-add", 1),
        ("identity-add", None),
        ("identity-add", ["true"]),
        ("identity-add", False),
        ("identity-prune", "true"),
        ("identity-prune", "False"),
        ("identity-prune", "0"),
        ("identity-prune", ""),
        ("identity-prune", 0),
        ("identity-prune", True),
    ],
)
def test_other_forms_of_the_retain_variable_fail(stage, wrong):
    plan = P.good(stage)
    plan["variables"]["retain_legacy_github_bindings"]["value"] = wrong
    denied(plan, "variable differs from this run", stage)


def test_other_string_variables_stay_exact():
    plan = P.good("identity-add")
    plan["variables"]["github_repository_id"]["value"] = int(P.REPO_ID)
    denied(plan, "variable differs from this run")


def test_real_plan_variables_and_configuration_pass():
    c = checker(REAL)
    c.plan = REAL
    c.check_variables()
    c.check_configuration()
    assert c.report.violations == []


def test_real_plan_variables_fail_for_the_wrong_stage():
    c = checker(REAL, "identity-prune")
    c.check_variables()
    assert any("retain_legacy" in v for v in c.report.violations)


def test_real_plan_resource_changes_have_the_expected_shape():
    plan = dict(REAL)
    c = checker(plan)
    c.check_resource_changes()
    text = "\n".join(c.report.violations)
    # Creates against an empty state are rightly refused, but never as malformed.
    assert "action set is not allowed" in text
    for bad in ("malformed", "unexpected resource change keys", "type, mode"):
        assert bad not in text
    assert "address does not match" not in text


def test_real_plan_is_refused_as_a_whole():
    ok, summary = run(REAL)
    assert not ok


# ---------------------------------------------------------------------------
# Project number, provider 7.x identity, summary wording
# ---------------------------------------------------------------------------


def test_member_project_number_must_equal_the_pool_number():
    plan = P.good("identity-add")
    for address in (DEPLOYER_BY_ID, f"{P.GOOGLE_SA_IAM}.planner_wif_by_id"):
        change = rc(plan, address)["change"]
        change["after"]["member"] = change["after"]["member"].replace(
            P.PROJECT_NUMBER, "999999999999"
        )
    # Legacy members keep the live number, so the mix is also refused.
    denied(plan, "more than one project number")
    plan = P.good("identity-prune")
    for entry in plan["resource_changes"]:
        member = entry["change"].get("after") or {}
        if isinstance(member, dict) and isinstance(member.get("member"), str):
            member["member"] = member["member"].replace(
                P.PROJECT_NUMBER, "999999999999"
            )
        before = entry["change"].get("before") or {}
        if isinstance(before.get("member"), str):
            before["member"] = before["member"].replace(
                P.PROJECT_NUMBER, "999999999999"
            )
    denied(plan, "differs from the pool", "identity-prune")


def test_pool_name_missing_or_foreign_fails():
    plan = P.good("identity-add")
    pool = rc(plan, "google_iam_workload_identity_pool.github")["change"]
    pool["after"]["name"] = "projects/1/locations/eu/workloadIdentityPools/x"
    pool["before"]["name"] = pool["after"]["name"]
    denied(plan, "pool name is missing or malformed")


@pytest.mark.parametrize("key", ["after_identity", "before_identity"])
def test_provider_7x_identity_keys_fail_closed(key):
    plan = P.good("identity-add")
    rc(plan, ROLE)["change"][key] = {"id": "x"}
    denied(plan, "change object has unexpected shape")


def test_summary_is_not_an_approval():
    summary = allowed(P.good("identity-add"))
    assert "not an approval" in summary
    assert "approved" not in summary.lower().replace("not an approval", "")


# ---------------------------------------------------------------------------
# Remaining bindings between baseline.json and main.tf (QA finding N1)
# ---------------------------------------------------------------------------


def tf_block(kind, name):
    start = MAIN_TF.index(f'{kind} "{name}"')
    return MAIN_TF[start : MAIN_TF.index("\n}\n", start)]


def test_bound_lifecycle_rule_values():
    block = tf_block("resource", 'google_storage_bucket" "state')
    assert block.count("age            = 1") == 1
    assert 'with_state     = "LIVE"' in block
    assert block.count("days_since_noncurrent_time = 30") == 1
    assert block.count("days_since_noncurrent_time = 1\n") == 1
    assert "prevent_destroy = true" in block
    assert "force_destroy               = false" in block
    baseline = json.loads((GUARD_DIR / "baseline.json").read_text())
    rules = baseline["bucket_lifecycle_rules"]
    assert [
        (r["age"], r["days_since_noncurrent_time"], r["with_state"]) for r in rules
    ] == [
        (None, 30, "ANY"),
        (1, None, "LIVE"),
        (None, 1, "ANY"),
    ]


def test_bound_mapping_values_roles_and_members():
    spec = guard.Spec("identity-add", "7", "8", GUARD_DIR)
    mapping = dict(
        re.findall(
            r'"([a-z.]+[a-z_]*)"\s*=\s*(".*?[^\\]"|"assertion\.sub")',
            MAIN_TF.split("attribute_mapping")[1].split("attribute_condition")[0],
        )
    )
    expected = {k: json.loads(json.dumps(v)) for k, v in spec.mapping.items()}
    for key, raw in mapping.items():
        assert key in expected
        assert raw.strip('"').replace('\\"', '"') == expected[key]
    baseline = json.loads((GUARD_DIR / "baseline.json").read_text())
    by_address = {e["address"]: e for e in baseline["resources"]}
    for name, role in (
        ("state_deployer", "roles/storage.objectAdmin"),
        ("state_planner", "roles/storage.objectViewer"),
    ):
        assert f'role   = "{role}"' in tf_block(
            "resource", f'google_storage_bucket_iam_member" "{name}'
        )
        assert (
            by_address[f"google_storage_bucket_iam_member.{name}"]["iam"]["role"]
            == role
        )
    assert 'role    = "roles/viewer"' in tf_block(
        "resource", 'google_project_iam_member" "planner_viewer'
    )
    assert (
        by_address["google_project_iam_member.planner_viewer"]["iam"]["role"]
        == "roles/viewer"
    )
    for name, tail in (
        (
            "deployer_wif_by_id",
            "attribute.repository_id_ref/${var.github_repository_id}/${local.deploy_ref}",
        ),
        ("planner_wif_by_id", "attribute.repository_id/${var.github_repository_id}"),
        (
            "deployer_wif",
            "attribute.repository_ref/${var.github_repository}/${local.deploy_ref}",
        ),
        ("planner_wif", "attribute.repository/${var.github_repository}"),
    ):
        block = tf_block("resource", f'google_service_account_iam_member" "{name}')
        assert tail in block
        assert 'role               = "roles/iam.workloadIdentityUser"' in block
    assert (
        'default     = "issacamara/archivist"'
        in (ROOT / "infra/bootstrap/variables.tf").read_text()
    )
    assert baseline["legacy_repository"] == "issacamara/archivist"
    assert 'dev = "development", prod = "main"' in MAIN_TF
    assert baseline["deploy_ref"] == "refs/heads/development"
