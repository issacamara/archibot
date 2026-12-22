#!/usr/bin/env python3
"""Deny-by-default stage guard for the bootstrap apply workflow.

ADR-012 (bootstrap), design section 4.4. Usage:

    guard.py --stage identity-add|identity-prune --plan plan.json \
        --repository-id ID --owner-id ID

The input is the output of `terraform show -json plan.tfplan`. The guard passes
only when every resource change, the planned configuration, the variables and
the prior state match the committed expectations (baseline.json,
stage-<stage>.json, allowed-roles.txt, allowed-members.txt) exactly. Anything
not listed fails: unknown resource types, addresses, attributes, actions and
plan keys.

Properties (tests/test_bootstrap_guard.py):
- Standard library only. No network, no Terraform, no subprocess, no eval or
  exec. Deterministic.
- Every parse or schema problem fails closed (exit 1). Exit 2 is a usage error.
- The summary printed on stdout is built from the JSON plan only. Every
  plan-derived string is escaped to a small safe alphabet, shown in a code span
  and bounded in size. No Terraform text and no attribute value that was not
  validated first reaches the output.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

GUARD_DIR = Path(__file__).resolve().parent
STAGES = ("identity-add", "identity-prune")
MAX_PLAN_BYTES = 16 * 1024 * 1024
MAX_SPEC_BYTES = 1024 * 1024
MAX_DEPTH = 64
MAX_VIOLATIONS = 100
MAX_SUMMARY_CHARS = 40000
MAX_CELL_CHARS = 300
ID_PATTERN = re.compile(r"[1-9][0-9]{0,19}")
VERSION_PATTERN = re.compile(
    r"[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}(-[0-9A-Za-z.]{1,20})?"
)
SAFE_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 ._:/@=+\"'(),&-[]"
)
PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")
IAM_REQUIRED_KEYS = ("role", "member")
CHANGE_KEYS = {
    "actions",
    "before",
    "after",
    "after_unknown",
    "before_sensitive",
    "after_sensitive",
    "replace_paths",
    "importing",
    "generated_config",
}
RC_KEYS = {
    "address",
    "previous_address",
    "module_address",
    "mode",
    "type",
    "name",
    "index",
    "provider_name",
    "deposed",
    "change",
    "action_reason",
}
FORBIDDEN_CONDITION_ATTRS = (
    "created_before",
    "custom_time_before",
    "days_since_custom_time",
    "matches_storage_class",
    "matches_suffix",
    "noncurrent_time_before",
    "num_newer_versions",
    "size_above_bytes",
    "size_below_bytes",
)
FLAG_CONDITION_ATTRS = (
    "send_age_if_zero",
    "send_days_since_custom_time_if_zero",
    "send_days_since_noncurrent_time_if_zero",
    "send_num_newer_versions_if_zero",
)
KNOWN_CONDITION_ATTRS = (
    frozenset(FORBIDDEN_CONDITION_ATTRS)
    | frozenset(FLAG_CONDITION_ATTRS)
    | {"age", "days_since_noncurrent_time", "matches_prefix", "with_state"}
)
EMPTY: tuple[Any, ...] = (None, "", [])
# Provider 6.x reads an unset numeric condition back as 0; it is a real 0 only
# when the matching flag is true.
ZERO_FLAGS = {
    "age": "send_age_if_zero",
    "days_since_custom_time": "send_days_since_custom_time_if_zero",
    "days_since_noncurrent_time": "send_days_since_noncurrent_time_if_zero",
    "num_newer_versions": "send_num_newer_versions_if_zero",
}
UNKNOWN = object()
POOL_ADDRESS = "google_iam_workload_identity_pool.github"
POOL_NAME = re.compile(
    r"projects/([0-9]{1,20})/locations/global/workloadIdentityPools/github"
)


class GuardError(Exception):
    """A malformed input or specification. Always fails closed."""


# ------------------------------------------------------------
# Safe loading
# ------------------------------------------------------------


def _object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise GuardError("duplicate JSON object key")
        result[key] = value
    return result


def _reject_constant(_name: str) -> Any:
    raise GuardError("non-finite JSON number")


def _check_depth(document: Any) -> None:
    stack = [(document, 1)]
    while stack:
        node, depth = stack.pop()
        if depth > MAX_DEPTH:
            raise GuardError("JSON nesting too deep")
        if isinstance(node, dict):
            stack.extend((child, depth + 1) for child in node.values())
        elif isinstance(node, list):
            stack.extend((child, depth + 1) for child in node)


def parse_json(raw: bytes, label: str, limit: int) -> Any:
    """Parse bounded UTF-8 JSON; reject duplicate keys, NaN and deep nesting."""
    if len(raw) > limit:
        raise GuardError(f"{label} is larger than {limit} bytes")
    try:
        document = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_object_pairs,
            parse_constant=_reject_constant,
        )
    except GuardError:
        raise
    except (ValueError, RecursionError) as exc:
        raise GuardError(f"{label} is not valid JSON") from exc
    _check_depth(document)
    return document


def read_bounded(path: Path, label: str, limit: int) -> bytes:
    try:
        with path.open("rb") as handle:
            raw = handle.read(limit + 1)
    except OSError as exc:
        raise GuardError(f"cannot read {label}") from exc
    if len(raw) > limit:
        raise GuardError(f"{label} is larger than {limit} bytes")
    return raw


def load_json_file(path: Path, label: str, limit: int) -> Any:
    return parse_json(read_bounded(path, label, limit), label, limit)


def load_lines(path: Path, label: str) -> list[str]:
    raw = read_bounded(path, label, MAX_SPEC_BYTES)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise GuardError(f"{label} is not UTF-8") from exc
    lines = [line.strip() for line in text.splitlines()]
    return [line for line in lines if line and not line.startswith("#")]


# ------------------------------------------------------------
# Output escaping
# ------------------------------------------------------------


def esc(value: Any, limit: int = MAX_CELL_CHARS) -> str:
    """Escape any value to a bounded string over a small safe alphabet."""
    text = (
        value
        if isinstance(value, str)
        else json.dumps(value, sort_keys=True, default=str)
    )
    truncated = len(text) > limit
    pieces = []
    for char in text[:limit]:
        if char in SAFE_CHARS:
            pieces.append(char)
        else:
            pieces.append(
                f"\\u{ord(char):04x}" if ord(char) < 0x10000 else f"\\U{ord(char):08x}"
            )
    return "".join(pieces) + ("..." if truncated else "")


def shown(value: Any, limit: int = MAX_CELL_CHARS) -> str:
    """Show a plan string only if it is plain; otherwise say that it was withheld."""
    if (
        isinstance(value, str)
        and len(value) <= limit
        and all(char in SAFE_CHARS for char in value)
        and "](" not in value
    ):
        return "`" + value.replace("`", "") + "`"
    return "`(value withheld: unexpected characters or length)`"


def code(value: Any, limit: int = MAX_CELL_CHARS) -> str:
    return "`" + esc(value, limit) + "`"


# ------------------------------------------------------------
# Plan value helpers
# ------------------------------------------------------------


def has_true(node: Any) -> bool:
    """True if a sensitivity or unknown tree flags anything."""
    stack = [node]
    while stack:
        item = stack.pop()
        if item is True:
            return True
        if isinstance(item, dict):
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
        elif item not in (None, False):
            raise GuardError("unexpected value in unknown or sensitive tree")
    return False


def flatten(value: Any, unknown: Any, path: tuple = ()) -> dict[tuple, Any]:
    """Leaf map of a value; unknown leaves marked, empty containers absent."""
    out: dict[tuple, Any] = {}
    stack = [(value, unknown, path)]
    while stack:
        val, unk, here = stack.pop()
        if unk is True:
            out[here] = UNKNOWN
            continue
        if unk not in (None, False) and not isinstance(unk, (dict, list)):
            raise GuardError("unexpected unknown marker")
        if isinstance(unk, dict) and val is None:
            val = {}
        if isinstance(unk, list) and val is None:
            val = []
        if isinstance(val, dict):
            unk_map = unk if isinstance(unk, dict) else {}
            if unk not in (None, False) and not isinstance(unk, dict):
                raise GuardError("value and unknown marker shapes differ")
            for key in set(val) | set(unk_map):
                stack.append((val.get(key), unk_map.get(key), (*here, key)))
        elif isinstance(val, list):
            unk_list = unk if isinstance(unk, list) else []
            if unk not in (None, False) and not isinstance(unk, list):
                raise GuardError("value and unknown marker shapes differ")
            for index in range(max(len(val), len(unk_list))):
                item = val[index] if index < len(val) else None
                marker = unk_list[index] if index < len(unk_list) else None
                stack.append((item, marker, (*here, index)))
        elif val is not None:
            out[here] = json.dumps(val)
    return out


def pointer(path: tuple) -> str:
    return (
        "".join("/" + str(part).replace("~", "~0").replace("/", "~1") for part in path)
        or "/"
    )


def path_allowed(pointer_text: str, allowed: list[str]) -> bool:
    return any(
        pointer_text == item or pointer_text.startswith(item + "/") for item in allowed
    )


def changed_paths(
    before: Any, after: Any, after_unknown: Any
) -> tuple[dict[tuple, Any], dict[tuple, Any], set[tuple]]:
    before_flat = flatten(before, None)
    after_flat = flatten(after, after_unknown)
    changed = set()
    for path in set(before_flat) | set(after_flat):
        if after_flat.get(path, "<absent>") is UNKNOWN:
            changed.add(path)
        elif before_flat.get(path, "<absent>") != after_flat.get(path, "<absent>"):
            changed.add(path)
    return before_flat, after_flat, changed


# ------------------------------------------------------------
# Specification
# ------------------------------------------------------------


class Spec:
    """The merged, validated expectations for one stage and one run."""

    def __init__(
        self, stage: str, repository_id: str, owner_id: str, spec_dir: Path
    ) -> None:
        if stage not in STAGES:
            raise GuardError("unknown stage")
        for label, value in (("repository id", repository_id), ("owner id", owner_id)):
            if not ID_PATTERN.fullmatch(value):
                raise GuardError(f"{label} must be a positive numeric GitHub ID")
        self.stage = stage
        self.repository_id = repository_id
        self.owner_id = owner_id
        baseline = load_json_file(
            spec_dir / "baseline.json", "baseline.json", MAX_SPEC_BYTES
        )
        stage_spec = load_json_file(
            spec_dir / f"stage-{stage}.json", f"stage-{stage}.json", MAX_SPEC_BYTES
        )
        if (
            not isinstance(baseline, dict)
            or not isinstance(stage_spec, dict)
            or baseline.get("spec_version") != 1
            or stage_spec.get("spec_version") != 1
            or stage_spec.get("stage") != stage
        ):
            raise GuardError(
                "specification files are not the expected version or stage"
            )
        self.baseline = baseline
        self.stage_spec = stage_spec
        self.project_id = self._text(baseline, "project_id")
        self.values = {
            "project_id": self.project_id,
            "repository_id": repository_id,
            "legacy_repository": self._text(baseline, "legacy_repository"),
            "deploy_ref": self._text(baseline, "deploy_ref"),
        }
        self.roles = {
            self._expand(line)
            for line in load_lines(spec_dir / "allowed-roles.txt", "allowed-roles.txt")
        }
        self.member_templates = set(
            load_lines(spec_dir / "allowed-members.txt", "allowed-members.txt")
        )
        self.condition = (
            f'assertion.repository_id == "{repository_id}" && '
            f'assertion.repository_owner_id == "{owner_id}"'
        )
        self.mapping = stage_spec.get("attribute_mapping")
        self.retain_legacy = stage_spec.get("retain_legacy_github_bindings")
        if not isinstance(self.mapping, dict) or not isinstance(
            self.retain_legacy, bool
        ):
            raise GuardError(
                "stage specification lacks attribute_mapping or retain flag"
            )
        self.table = self._merge()

    @staticmethod
    def _text(mapping: dict, key: str) -> str:
        value = mapping.get(key)
        if not isinstance(value, str) or not value:
            raise GuardError(f"specification value {key} is missing")
        return value

    def _expand(self, template: str) -> str:
        def fill(match: re.Match) -> str:
            name = match.group(1)
            if name not in self.values:
                raise GuardError("unknown placeholder in specification")
            return self.values[name]

        return PLACEHOLDER.sub(fill, template)

    def member_regex(self, template: str) -> re.Pattern:
        """Regex of a member template; {project_number} matches digits."""
        if template not in self.member_templates:
            raise GuardError("member template is not in allowed-members.txt")
        parts = re.split(r"(\{[a-z_]+\})", template)
        pattern = ""
        for part in parts:
            if part == "{project_number}":
                pattern += "(?P<project_number>[0-9]{1,20})"
            elif PLACEHOLDER.fullmatch(part):
                pattern += re.escape(self._expand(part))
            else:
                pattern += re.escape(part)
        return re.compile(pattern)

    def _merge(self) -> dict[str, dict]:
        table: dict[str, dict] = {}
        for entry in self.baseline.get("resources", []):
            merged = {
                "actions": [["no-op"]],
                "changed_paths": [],
                "mode": "managed",
                **entry,
            }
            self._add(table, merged)
        for entry in self.stage_spec.get("resources", []):
            base = table.get(entry.get("address"), {})
            self._add(table, {**base, **entry}, replace=True)
        for address, entry in table.items():
            for key in ("address", "type", "actions"):
                if key not in entry:
                    raise GuardError("specification entry is incomplete")
            if entry.get("protected"):
                for actions in entry["actions"]:
                    if "create" in actions or "delete" in actions:
                        raise GuardError("protected address allows create or delete")
            for actions in entry["actions"]:
                if actions not in (
                    ["no-op"],
                    ["update"],
                    ["create"],
                    ["delete"],
                    ["read"],
                ):
                    raise GuardError("specification allows an unsupported action set")
            iam = entry.get("iam")
            if iam:
                if self._expand(iam["role"]) not in self.roles:
                    raise GuardError("specification role is not in allowed-roles.txt")
                iam["_member_regex"] = self.member_regex(iam["member"])
                if address.startswith("data."):
                    raise GuardError("IAM entry cannot be a data source")
        return table

    @staticmethod
    def _add(table: dict[str, dict], entry: dict, replace: bool = False) -> None:
        address = entry.get("address")
        if not isinstance(address, str) or (address in table and not replace):
            raise GuardError("specification address is missing or duplicated")
        table[address] = entry


# ------------------------------------------------------------
# Checker
# ------------------------------------------------------------


class Report:
    def __init__(self) -> None:
        self.violations: list[str] = []
        self.rows: list[dict] = []
        self.iam_changes: list[tuple[str, str, str, str]] = []
        self.moved: list[tuple[str, str]] = []
        self.provider: dict[str, Any] | None = None
        self.permissions: tuple[list[str], list[str]] | None = None
        self.lifecycle: tuple[int, int] | None = None
        self.drift: list[tuple[Any, str]] = []
        self.terraform_version = ""

    def fail(self, message: str) -> None:
        if len(self.violations) < MAX_VIOLATIONS:
            self.violations.append(message)
        elif len(self.violations) == MAX_VIOLATIONS:
            self.violations.append("further violations omitted")

    @property
    def ok(self) -> bool:
        return not self.violations


class Checker:
    def __init__(self, spec: Spec, plan: Any) -> None:
        self.spec = spec
        self.plan = plan
        self.report = Report()
        self.project_numbers: set[str] = set()

    def fail(self, message: str, subject: Any = None) -> None:
        text = message if subject is None else f"{message}: {code(subject)}"
        self.report.fail(text)

    # -- top level ----

    def run(self) -> Report:
        plan = self.plan
        if not isinstance(plan, dict):
            raise GuardError("plan is not a JSON object")
        baseline = self.spec.baseline
        extra = set(plan) - set(baseline["plan_top_level_keys"])
        if extra:
            self.fail("unexpected plan keys", sorted(extra))
        for key in ("format_version", "variables", "resource_changes", "configuration"):
            if key not in plan:
                raise GuardError(f"plan lacks {key}")
        if plan["format_version"] not in baseline["plan_format_versions"]:
            raise GuardError("unsupported plan format_version")
        version = plan.get("terraform_version", "")
        if isinstance(version, str) and VERSION_PATTERN.fullmatch(version):
            self.report.terraform_version = version
        else:
            self.fail("terraform_version is missing or malformed")
        if plan.get("errored") is True:
            self.fail("plan is marked errored")
        self.scan_forbidden_strings()
        self.check_variables()
        self.check_configuration()
        self.check_prior_state()
        self.check_resource_changes()
        self.check_resource_drift()
        self.check_outputs()
        self.check_project_number()
        return self.report

    def scan_forbidden_strings(self) -> None:
        needles = [
            item.casefold() for item in self.spec.baseline["forbidden_substrings"]
        ]
        stack = [self.plan]
        while stack:
            node = stack.pop()
            if isinstance(node, dict):
                for key, child in node.items():
                    stack.append(key)
                    stack.append(child)
            elif isinstance(node, list):
                stack.extend(node)
            elif isinstance(node, str):
                lowered = node.casefold()
                if any(needle in lowered for needle in needles):
                    self.fail("plan references the bootstrap-runner")
                    return

    def check_project_number(self) -> None:
        """Every IAM member must carry the project number of the pool in this plan."""
        if len(self.project_numbers) > 1:
            self.fail("IAM members use more than one project number")
        pool = None
        for rc in self.plan["resource_changes"]:
            if isinstance(rc, dict) and rc.get("address") == POOL_ADDRESS:
                change = rc.get("change")
                after = change.get("after") if isinstance(change, dict) else None
                pool = after.get("name") if isinstance(after, dict) else None
        match = POOL_NAME.fullmatch(pool) if isinstance(pool, str) else None
        if match is None:
            self.fail("pool name is missing or malformed, project number unknown")
        elif self.project_numbers - {match.group(1)}:
            self.fail("IAM member project number differs from the pool's")

    def check_variables(self) -> None:
        variables = self.plan["variables"]
        if not isinstance(variables, dict):
            raise GuardError("variables is not an object")
        base = self.spec.baseline
        expected = {
            "project_id": base["project_id"],
            "environment": base["environment"],
            "github_repository_id": self.spec.repository_id,
            "github_repository_owner_id": self.spec.owner_id,
            "retain_legacy_github_bindings": self.spec.retain_legacy,
            "region": base["region"],
        }
        for name, value in expected.items():
            entry = variables.get(name)
            if not isinstance(entry, dict) or "value" not in entry:
                self.fail("required variable missing", name)
            elif not self.variable_matches(entry["value"], value):
                self.fail("variable differs from this run", name)
        for name in variables:
            if name not in base["variable_names"]:
                self.fail("unexpected variable", name)
        legacy = variables.get("github_repository")
        if (
            isinstance(legacy, dict)
            and legacy.get("value") != base["legacy_repository"]
        ):
            self.fail("variable differs from this run", "github_repository")

    @staticmethod
    def variable_matches(actual: Any, expected: Any) -> bool:
        """Exact match. Terraform records a boolean given with -var as the string
        "true" or "false"; exactly those two strings are accepted for a boolean."""
        if isinstance(expected, bool):
            return actual is expected or actual == ("true" if expected else "false")
        return actual == expected and type(actual) is type(expected)

    # -- configuration ----

    def check_configuration(self) -> None:
        conf = self.plan["configuration"]
        expect = self.spec.baseline["configuration"]
        if not isinstance(conf, dict) or set(conf) != {
            "provider_config",
            "root_module",
        }:
            self.fail(
                "configuration keys are not exactly provider_config and root_module"
            )
            return
        providers = conf["provider_config"]
        if not isinstance(providers, dict) or set(providers) != {
            expect["provider_name"]
        }:
            self.fail("configuration providers are not exactly google")
        else:
            provider = providers[expect["provider_name"]]
            if (
                not isinstance(provider, dict)
                or provider.get("name") != expect["provider_name"]
                or provider.get("full_name") != expect["provider_full_name"]
                or provider.get("version_constraint")
                != expect["provider_version_constraint"]
                or provider.get("expressions") != expect["provider_expressions"]
                or set(provider)
                - {
                    "name",
                    "full_name",
                    "version_constraint",
                    "expressions",
                    "module_address",
                }
                or provider.get("module_address") not in (None, "")
            ):
                self.fail("google provider configuration differs from the expectation")
        root = conf["root_module"]
        if not isinstance(root, dict):
            self.fail("root_module is not an object")
            return
        if set(root) - {"resources", "variables", "outputs", "module_calls"}:
            self.fail("root_module has unexpected keys")
        if root.get("module_calls") not in (None, {}):
            self.fail("configuration calls a module")
        variables = root.get("variables")
        if not isinstance(variables, dict) or set(variables) != set(
            self.spec.baseline["variable_names"]
        ):
            self.fail("configuration variables differ from variables.tf")
        outputs = root.get("outputs", {})
        if not isinstance(outputs, dict) or set(outputs) - set(
            self.spec.baseline["output_names"]
        ):
            self.fail("configuration outputs differ from outputs.tf")
        resources = root.get("resources")
        if not isinstance(resources, list):
            self.fail("configuration resources is not a list")
            return
        seen = []
        for resource in resources:
            if not isinstance(resource, dict):
                self.fail("configuration resource is not an object")
                continue
            seen.append(
                (resource.get("address"), resource.get("mode"), resource.get("type"))
            )
            if "provisioners" in resource:
                self.fail(
                    "configuration resource has provisioners", resource.get("address")
                )
            if resource.get("provider_config_key") != expect["provider_name"]:
                self.fail(
                    "resource uses a provider other than google",
                    resource.get("address"),
                )
            expressions = resource.get("expressions")
            if isinstance(resource.get("type"), str) and "iam_" in resource["type"]:
                if isinstance(expressions, dict) and "condition" in expressions:
                    self.fail(
                        "IAM resource configures a condition", resource.get("address")
                    )
            if (
                resource.get("address")
                == "google_iam_workload_identity_pool_provider.github"
            ):
                refs = (expressions or {}).get("attribute_condition", {})
                if not isinstance(refs, dict) or sorted(
                    refs.get("references", [])
                ) != sorted(expect["provider_attribute_condition_references"]):
                    self.fail(
                        "provider condition no longer derives from the two ID variables"
                    )
        wanted = sorted(
            (e["address"], e["mode"], e["type"]) for e in expect["resources"]
        )
        if sorted(seen, key=repr) != sorted(wanted, key=repr) or len(set(seen)) != len(
            seen
        ):
            self.fail("configuration resources differ from the committed set")

    def check_prior_state(self) -> None:
        prior = self.plan.get("prior_state")
        values = prior.get("values") if isinstance(prior, dict) else None
        module = values.get("root_module") if isinstance(values, dict) else None
        resources = module.get("resources") if isinstance(module, dict) else None
        if not isinstance(resources, list) or not resources:
            self.fail(
                "prior state is empty or missing (wrong or empty bootstrap state)"
            )
            return
        if isinstance(module, dict) and module.get("child_modules"):
            self.fail("prior state contains a child module")
        present = {r.get("address") for r in resources if isinstance(r, dict)}
        for address, entry in self.spec.table.items():
            if entry.get("protected") and address not in present:
                self.fail("protected address missing from prior state", address)

    # -- resource changes ----

    def check_resource_changes(self) -> None:
        changes = self.plan["resource_changes"]
        if not isinstance(changes, list):
            raise GuardError("resource_changes is not a list")
        seen: set[str] = set()
        for rc in changes:
            if not isinstance(rc, dict) or not isinstance(rc.get("address"), str):
                self.fail("resource change without an address")
                continue
            address = rc["address"]
            if address in seen:
                self.fail("duplicate resource change", address)
                continue
            seen.add(address)
            entry = self.spec.table.get(address)
            if entry is None:
                self.fail("unexpected resource address", address)
                continue
            try:
                self.check_one(rc, entry)
            except GuardError as exc:
                self.fail(f"malformed change ({esc(str(exc))})", address)
        for address, entry in self.spec.table.items():
            if address not in seen and not entry.get("optional"):
                self.fail("expected resource missing from the plan", address)

    def check_one(self, rc: dict, entry: dict) -> None:
        address = rc["address"]
        spec = self.spec
        if set(rc) - RC_KEYS:
            self.fail("unexpected resource change keys", address)
        if "module_address" in rc or "deposed" in rc:
            self.fail("module or deposed resource change", address)
        if (
            rc.get("type") != entry["type"]
            or rc.get("mode") != entry.get("mode", "managed")
            or rc.get("provider_name") != spec.baseline["provider_name"]
        ):
            self.fail("type, mode or provider differs from the specification", address)
        expected_address = self.address_of(rc)
        if expected_address != address:
            self.fail("address does not match type, name and index", address)
        previous = rc.get("previous_address")
        if previous not in (None, entry.get("previous_address")):
            self.fail("unexpected previous address", address)
        elif previous is not None:
            self.report.moved.append((previous, address))
        change = rc.get("change")
        if not isinstance(change, dict) or set(change) - CHANGE_KEYS:
            self.fail("change object has unexpected shape", address)
            return
        if change.get("importing") or change.get("generated_config"):
            self.fail("import in plan", address)
        if change.get("replace_paths"):
            self.fail("replacement planned", address)
        actions = change.get("actions")
        if not isinstance(actions, list) or not all(
            isinstance(a, str) for a in actions
        ):
            self.fail("actions are not a list of strings", address)
            return
        if actions not in entry["actions"]:
            self.fail("action set is not allowed", address)
            return
        if has_true(change.get("before_sensitive")) or has_true(
            change.get("after_sensitive")
        ):
            self.fail("sensitive values in change", address)
        kind = actions[0]
        before, after = change.get("before"), change.get("after")
        unknown = change.get("after_unknown")
        if kind == "delete" and after is not None:
            self.fail("delete with an after value", address)
        if kind == "create" and not isinstance(after, dict):
            self.fail("create without an after object", address)
            return
        if kind == "create" and before is not None:
            self.fail("create with a before value", address)
        if kind in ("update", "no-op") and not (
            isinstance(before, dict) and isinstance(after, dict)
        ):
            self.fail("update or no-op without before and after objects", address)
            return
        if kind == "read":
            self.check_data(address, after, unknown)
        else:
            self.check_diff(address, kind, before, after, unknown, entry)
            if kind == "delete":
                self.check_iam_side(address, entry, before)
            else:
                self.check_semantics(address, entry, after, unknown)
            if kind == "update":
                self.check_permission_update(address, entry, before, after)
        self.report.rows.append({"address": address, "actions": actions})
        side = before if kind == "delete" else after
        if (
            entry.get("iam")
            and kind in ("create", "delete", "update")
            and isinstance(side, dict)
        ):
            self.report.iam_changes.append(
                (address, kind, str(side.get("role")), str(side.get("member")))
            )

    def check_iam_side(self, address: str, entry: dict, side: Any) -> None:
        if entry.get("iam") and isinstance(side, dict):
            self.check_iam(address, entry["iam"], side, None)

    def check_permission_update(
        self, address: str, entry: dict, before: Any, after: Any
    ) -> None:
        allowed = entry.get("permissions_may_add")
        if allowed is None:
            return
        old, new = before.get("permissions"), after.get("permissions")
        if not isinstance(old, list) or not isinstance(new, list):
            self.fail("custom role permissions are not lists", address)
        elif not set(old) <= set(new) or not set(new) - set(old) <= set(allowed):
            self.fail(
                "custom role update is not limited to the allowed additions", address
            )

    @staticmethod
    def address_of(rc: dict) -> str:
        base = f"{rc.get('type')}.{rc.get('name')}"
        if rc.get("mode") == "data":
            base = "data." + base
        index = rc.get("index")
        if isinstance(index, str):
            return f"{base}[{json.dumps(index)}]"
        if isinstance(index, int) and not isinstance(index, bool):
            return f"{base}[{index}]"
        return base

    def check_data(self, address: str, after: Any, unknown: Any) -> None:
        if (
            not isinstance(after, dict)
            or after.get("project_id") != self.spec.project_id
        ):
            self.fail("project data source does not read the pinned project", address)

    def check_diff(
        self,
        address: str,
        kind: str,
        before: Any,
        after: Any,
        unknown: Any,
        entry: dict,
    ) -> None:
        before_flat, after_flat, changed = changed_paths(before, after, unknown)
        if kind == "no-op":
            if changed:
                self.fail("no-op change differs between before and after", address)
            return
        if kind == "delete":
            return
        allowed = entry.get("changed_paths", [])
        for path in sorted(changed, key=repr):
            text = pointer(path)
            if not path_allowed(text, allowed):
                label = (
                    "unknown after apply"
                    if after_flat.get(path) is UNKNOWN
                    else "changed"
                )
                self.fail(
                    f"attribute {label} outside the specification: {shown(text)}",
                    address,
                )
            elif entry.get("removals_only") and (
                path not in before_flat or path in after_flat
            ):
                self.fail(f"attribute change is not a removal: {shown(text)}", address)

    # -- per resource semantics ----

    def check_semantics(
        self, address: str, entry: dict, side: Any, unknown: Any
    ) -> None:
        iam = entry.get("iam")
        if iam:
            self.check_iam(address, iam, side, unknown)
        check = entry.get("check")
        if check is None:
            return
        if check == "provider":
            self.check_provider(address, side, unknown)
        elif check == "custom_role":
            self.check_custom_role(address, entry, side, unknown)
        elif check == "bucket_lifecycle":
            self.check_lifecycle(address, side, unknown)
        else:
            raise GuardError("unknown semantic check")

    def known(self, address: str, side: dict, unknown: Any, key: str) -> Any:
        if isinstance(unknown, dict) and has_true(unknown.get(key)):
            self.fail(f"attribute {key} is unknown after apply", address)
            return None
        return side.get(key)

    def check_iam(self, address: str, iam: dict, side: dict, unknown: Any) -> None:
        spec = self.spec
        role = self.known(address, side, unknown, "role")
        if role not in spec.roles or role != spec._expand(iam["role"]):
            self.fail("role is not the allowed role of this resource", address)
        member = self.known(address, side, unknown, "member")
        match = (
            iam["_member_regex"].fullmatch(member) if isinstance(member, str) else None
        )
        if match is None:
            self.fail("member is not on the allowlist for this resource", address)
        elif "project_number" in match.groupdict():
            self.project_numbers.add(match.group("project_number"))
        scope = iam["scope"]
        if self.known(address, side, unknown, scope["attribute"]) != spec._expand(
            scope["value"]
        ):
            self.fail("IAM target differs from the specification", address)
        condition = self.known(address, side, unknown, "condition")
        if condition not in (None, [], {}):
            self.fail("IAM condition on a managed resource", address)

    def check_provider(self, address: str, side: dict, unknown: Any) -> None:
        spec = self.spec
        condition = self.known(address, side, unknown, "attribute_condition")
        mapping = self.known(address, side, unknown, "attribute_mapping")
        if condition != spec.condition:
            self.fail(
                "provider attribute_condition differs from the run's IDs", address
            )
        if mapping != spec.mapping:
            self.fail(
                "provider attribute_mapping differs from the stage's exact map", address
            )
        oidc = self.known(address, side, unknown, "oidc")
        valid = (
            isinstance(oidc, list)
            and len(oidc) == 1
            and isinstance(oidc[0], dict)
            and oidc[0].get("issuer_uri") == spec.baseline["oidc_issuer"]
            and oidc[0].get("allowed_audiences") in EMPTY
            and oidc[0].get("jwks_json") in EMPTY
        )
        if not valid:
            self.fail("OIDC issuer or audiences changed", address)
        for other in ("aws", "saml", "x509"):
            if self.known(address, side, unknown, other) not in EMPTY:
                self.fail(f"provider configures {other}", address)

    def check_custom_role(
        self, address: str, entry: dict, side: dict, unknown: Any
    ) -> None:
        wanted = self.spec.baseline["planner_permissions"]
        permissions = self.known(address, side, unknown, "permissions")
        if (
            not isinstance(permissions, list)
            or len(set(permissions)) != len(permissions)
            or sorted(permissions) != sorted(wanted)
        ):
            self.fail(
                "custom role permission list differs from the committed list", address
            )

    def check_lifecycle(self, address: str, side: dict, unknown: Any) -> None:
        rules = side.get("lifecycle_rule")
        marker = unknown.get("lifecycle_rule") if isinstance(unknown, dict) else None
        if not isinstance(rules, list):
            self.fail("bucket lifecycle rules are missing or unknown", address)
            return
        markers = marker if isinstance(marker, list) else []
        found = []
        for index, rule in enumerate(rules):
            rule_marker = markers[index] if index < len(markers) else None
            parsed = self.parse_rule(rule, rule_marker)
            if parsed is None:
                self.fail("bucket lifecycle rule is outside the allowed shape", address)
                return
            found.append(parsed)
        wanted = [
            (
                r["age"],
                r["days_since_noncurrent_time"],
                tuple(r["matches_prefix"]),
                r["with_state"],
            )
            for r in self.spec.baseline["bucket_lifecycle_rules"]
        ]
        if sorted(found, key=repr) != sorted(wanted, key=repr):
            self.fail("bucket lifecycle rules differ from main.tf", address)
        self.report.lifecycle = (len(found), len(wanted))

    @staticmethod
    def parse_rule(rule: Any, marker: Any) -> tuple | None:
        if not isinstance(rule, dict) or set(rule) != {"action", "condition"}:
            return None
        action, condition = rule["action"], rule["condition"]
        if not (
            isinstance(action, list)
            and len(action) == 1
            and isinstance(action[0], dict)
            and isinstance(condition, list)
            and len(condition) == 1
            and isinstance(condition[0], dict)
        ):
            return None
        act, cond = action[0], condition[0]
        if act.get("type") != "Delete" or act.get("storage_class") not in EMPTY:
            return None
        if set(act) - {"type", "storage_class"} or set(cond) - KNOWN_CONDITION_ATTRS:
            return None
        cond = {
            k: None
            if k in ZERO_FLAGS
            and v == 0
            and v is not False
            and not cond.get(ZERO_FLAGS[k])
            else v
            for k, v in cond.items()
        }
        if any(cond.get(attr) not in EMPTY for attr in FORBIDDEN_CONDITION_ATTRS):
            return None
        if any(
            not isinstance(cond.get(attr), (bool, type(None)))
            for attr in FLAG_CONDITION_ATTRS
        ):
            return None
        marker_map = marker if isinstance(marker, dict) else {}
        if has_true(marker_map.get("action")):
            return None
        cond_marker = marker_map.get("condition")
        cond_unknown = (
            cond_marker[0] if isinstance(cond_marker, list) and cond_marker else {}
        )
        if isinstance(cond_unknown, dict):
            if any(has_true(v) for k, v in cond_unknown.items() if k != "with_state"):
                return None
            state_unknown = has_true(cond_unknown.get("with_state"))
        elif has_true(cond_unknown):
            return None
        else:
            state_unknown = False
        state = cond.get("with_state")
        if state_unknown or state in (None, ""):
            state = "ANY"
        age, days = cond.get("age"), cond.get("days_since_noncurrent_time")
        prefix = cond.get("matches_prefix") or []
        numbers_ok = all(
            v is None or (isinstance(v, (int, float)) and not isinstance(v, bool))
            for v in (age, days)
        )
        if not numbers_ok or not isinstance(prefix, list) or not isinstance(state, str):
            return None
        if not all(isinstance(item, str) for item in prefix):
            return None
        return (age, days, tuple(prefix), state)

    # -- drift and outputs ----

    def check_resource_drift(self) -> None:
        drift = self.plan.get("resource_drift", [])
        if not isinstance(drift, list):
            raise GuardError("resource_drift is not a list")
        previous_addresses = {
            e["previous_address"]
            for e in self.spec.table.values()
            if e.get("previous_address")
        }
        for item in drift:
            address = item.get("address") if isinstance(item, dict) else None
            entry = self.spec.table.get(address) if isinstance(address, str) else None
            if entry is None:
                self.fail("drift on an unexpected address", address)
                continue
            if item.get("type") != entry["type"]:
                self.fail("drift type differs from the specification", address)
            if item.get("previous_address") not in (None, *previous_addresses):
                self.fail("drift has an unexpected previous address", address)
            change = item.get("change")
            actions = change.get("actions") if isinstance(change, dict) else None
            if actions not in (["update"], ["no-op"], ["delete"]):
                self.fail("drift has an unexpected action set", address)
                continue
            if actions == ["delete"]:
                self.fail("a managed resource was removed outside Terraform", address)
            self.report.drift.append((address, actions[0]))

    def check_outputs(self) -> None:
        outputs = self.plan.get("output_changes", {})
        if not isinstance(outputs, dict) or set(outputs) - set(
            self.spec.baseline["output_names"]
        ):
            self.fail("unexpected output changes")


# ------------------------------------------------------------
# Summary
# ------------------------------------------------------------


def _provider_row(plan: Any, address: str) -> Any:
    for rc in plan.get("resource_changes", []):
        if isinstance(rc, dict) and rc.get("address") == address:
            return rc.get("change") if isinstance(rc.get("change"), dict) else None
    return None


def render(report: Report, spec: Spec, plan: Any) -> str:
    """The public summary. Built only from validated plan values and fixed text."""
    lines = [
        f"## Bootstrap stage guard: {'PASS' if report.ok else 'FAIL'}",
        "",
        f"- Stage: {code(spec.stage)}",
        f"- Terraform: {code(report.terraform_version or 'unknown')}",
        f"- Resource changes checked: {len(report.rows)}",
        "- This summary is information, not an approval: the apply job keys on the "
        "exit code only, and the environment approvals stay with the owner.",
        "",
    ]
    if not report.ok:
        lines.append("### Violations")
        lines.append("")
        lines.extend(f"- {violation}" for violation in report.violations)
        lines.append("")
        lines.append("Nothing may be stored or applied from this plan.")
        return _bound("\n".join(lines))
    lines += ["### Resource changes", "", "| Address | Actions |", "| --- | --- |"]
    for row in sorted(report.rows, key=lambda r: r["address"]):
        if row["actions"] != ["no-op"]:
            lines.append(
                f"| {code(row['address'])} | {code(','.join(row['actions']))} |"
            )
    unchanged = sum(1 for row in report.rows if row["actions"] == ["no-op"])
    lines += ["", f"Unchanged resources: {unchanged}", ""]
    if report.moved:
        lines += ["### Moved", ""]
        lines += [f"- {code(old)} to {code(new)}" for old, new in sorted(report.moved)]
        lines.append("")
    lines += ["### IAM members and roles", ""]
    if report.iam_changes:
        lines += ["| Change | Role | Member | Resource |", "| --- | --- | --- | --- |"]
        verbs = {"create": "added", "delete": "removed", "update": "updated"}
        for address, kind, role, member in sorted(report.iam_changes):
            lines.append(
                f"| {verbs[kind]} | {code(role)} | {code(member)} | {code(address)} |"
            )
    else:
        lines.append("None.")
    lines += ["", "### Workload identity provider", ""]
    lines += _provider_lines(plan, spec)
    lines += ["", "### Planner custom role permissions", ""]
    lines += _permission_lines(plan)
    if report.drift:
        lines += ["", "### Drift refreshed before planning", ""]
        lines += [f"- {code(a)}: {code(k)}" for a, k in sorted(report.drift)]
    return _bound("\n".join(lines))


def _provider_lines(plan: dict, spec: Spec) -> list[str]:
    change = (
        _provider_row(plan, "google_iam_workload_identity_pool_provider.github") or {}
    )
    before: Any = change.get("before") if isinstance(change.get("before"), dict) else {}
    after: Any = change.get("after") if isinstance(change.get("after"), dict) else {}
    if change.get("actions") != ["update"]:
        return [
            "Unchanged.",
            "",
            f"- Condition: {shown(after.get('attribute_condition'))}",
        ]
    out = [
        f"- Condition before: {shown(before.get('attribute_condition'))}",
        f"- Condition after: {shown(after.get('attribute_condition'))}",
    ]
    for label, mapping in (("before", before), ("after", after)):
        entries = mapping.get("attribute_mapping")
        if isinstance(entries, dict):
            for key in sorted(entries)[:20]:
                out.append(f"- Mapping {label}: {shown(key)} = {shown(entries[key])}")
    return out


def _permission_lines(plan: dict) -> list[str]:
    change: Any = (
        _provider_row(plan, "google_project_iam_custom_role.planner_extra") or {}
    )
    before: Any = change.get("before") if isinstance(change.get("before"), dict) else {}
    after: Any = change.get("after") if isinstance(change.get("after"), dict) else {}
    old = set(before.get("permissions") or [])
    new = set(after.get("permissions") or [])
    if change.get("actions") != ["update"]:
        return ["Unchanged."]
    return [f"- Added: {shown(p)}" for p in sorted(new - old)] + [
        f"- Removed: {shown(p)}" for p in sorted(old - new)
    ]


def _bound(text: str) -> str:
    if len(text) <= MAX_SUMMARY_CHARS:
        return text + "\n"
    return text[:MAX_SUMMARY_CHARS].rsplit("\n", 1)[0] + "\n\n[summary truncated]\n"


# ------------------------------------------------------------
# Entry points
# ------------------------------------------------------------


def evaluate(
    stage: str,
    plan_bytes: bytes,
    repository_id: str,
    owner_id: str,
    spec_dir: Path = GUARD_DIR,
) -> tuple[bool, str]:
    """Return (passed, summary). Any error fails closed with a fixed message."""
    try:
        spec = Spec(stage, repository_id, owner_id, spec_dir)
        plan = parse_json(plan_bytes, "plan", MAX_PLAN_BYTES)
        report = Checker(spec, plan).run()
        return report.ok, render(report, spec, plan)
    except GuardError as exc:
        text = f"## Bootstrap stage guard: FAIL\n\n- Guard error: {code(str(exc))}\n"
        return False, text + "\nNothing may be stored or applied from this plan.\n"
    except Exception:  # noqa: BLE001 - fail closed on anything unexpected, with no detail
        return False, "## Bootstrap stage guard: FAIL\n\n- Unexpected guard error.\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Bootstrap stage guard (deny by default)."
    )
    parser.add_argument("--stage", required=True, choices=STAGES)
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--repository-id", required=True)
    parser.add_argument("--owner-id", required=True)
    args = parser.parse_args(argv)
    try:
        plan_bytes = read_bounded(args.plan, "plan", MAX_PLAN_BYTES)
    except GuardError as exc:
        print(f"## Bootstrap stage guard: FAIL\n\n- Guard error: {code(str(exc))}")
        return 1
    passed, summary = evaluate(
        args.stage, plan_bytes, args.repository_id, args.owner_id
    )
    sys.stdout.write(summary)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
