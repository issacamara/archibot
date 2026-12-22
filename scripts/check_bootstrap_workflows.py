"""Keep the bootstrap-dev environment secrets reachable only from bootstrap-apply.yml.

Static check from docs/architecture/bootstrap-apply-design.md section 4.1 (threat BT2). Scans every
workflow, reusable workflow (workflow_call) and composite action. Requires PyYAML.

Usage: python scripts/check_bootstrap_workflows.py [repository-root]
"""

import re
import sys
from pathlib import Path

import yaml

APPLY_PATHS = {
    ".github/workflows/bootstrap-apply.yml",
    ".github/workflows/bootstrap-apply.yaml",
}
# Only the git metadata directory is skipped. A local `uses: ./path` may reach an action.yml in any other
# directory (a virtualenv, node_modules, .terraform, __pycache__), so those are scanned too.
SKIP_DIRS = {".git"}
ALLOWED_OPTIONS = {"dev", "prod"}

# The only dynamic environment expression allowed (whitespace inside the braces is tolerated).
INPUT_ENV = re.compile(r"\$\{\{\s*inputs\.environment\s*\}\}")
BOOTSTRAP_ENV = re.compile(r"bootstrap-dev", re.IGNORECASE)
BOOTSTRAP_SECRET = re.compile(
    r"secrets\s*(?:\.\s*BOOTSTRAP_|\[\s*['\"]\s*BOOTSTRAP_)", re.IGNORECASE
)
# Dynamic access to the whole secrets context could reach BOOTSTRAP_* without naming it.
DYNAMIC_SECRETS = re.compile(
    r"secrets\s*\[\s*(?!['\"])|tojson\s*\(\s*secrets\s*\)|\bsecrets\s*\.\s*\*",
    re.IGNORECASE,
)
# Whole-context use of `secrets` inside an expression: `${{ secrets }}`, `toJSON((secrets))`,
# `format('{0}', secrets)`. Only `secrets.NAME` and `secrets['literal']` name a single secret.
STRING_LITERAL = re.compile(r"'(?:[^']|'')*'")
WHOLE_SECRETS = re.compile(
    r"(?<![\w.\-])secrets\b(?!\s*\.\s*[A-Za-z_]\w*)(?!\s*\[\s*'')", re.IGNORECASE
)


class _Loader(yaml.SafeLoader):
    """Safe loader that rejects duplicate mapping keys (PyYAML keeps the last silently)."""


def _construct_mapping(loader, node, deep=False):
    seen = set()
    for key_node, _ in node.value:
        if key_node.tag == "tag:yaml.org,2002:merge":
            continue
        key = loader.construct_object(key_node, deep=True)
        if key in seen:
            raise yaml.constructor.ConstructorError(
                None, None, f"duplicate key: {key!r}", key_node.start_mark
            )
        seen.add(key)
    return yaml.SafeLoader.construct_mapping(loader, node, deep)


_Loader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping
)


def _is_apply(path):
    return Path(path).as_posix() in APPLY_PATHS


def triggers(doc):
    """Return the set of trigger names. YAML 1.1 reads the bare `on` key as boolean True."""
    raw = doc.get("on", doc.get(True)) if isinstance(doc, dict) else None
    if isinstance(raw, str):
        return {raw}
    if isinstance(raw, list):
        return {str(item) for item in raw}
    if isinstance(raw, dict):
        return {str(key) for key in raw}
    return set()


def _dispatch_environment_input_ok(doc):
    """True when `inputs.environment` is a workflow_dispatch choice limited to dev and prod."""
    if triggers(doc) & {"workflow_call"}:
        return False
    on = doc.get("on", doc.get(True))
    if not isinstance(on, dict) or "workflow_dispatch" not in on:
        return False
    dispatch = on["workflow_dispatch"]
    inputs = dispatch.get("inputs") if isinstance(dispatch, dict) else None
    spec = inputs.get("environment") if isinstance(inputs, dict) else None
    if not isinstance(spec, dict) or spec.get("type") != "choice":
        return False
    options = spec.get("options")
    if not isinstance(options, list) or not options:
        return False
    return all(isinstance(o, str) and o in ALLOWED_OPTIONS for o in options)


def _walk_strings(node):
    """Yield every mapping key and string value (comments are not part of the parsed tree)."""
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(key, str):
                yield key
            yield from _walk_strings(value)
    elif isinstance(node, list):
        for item in node:
            yield from _walk_strings(item)
    elif isinstance(node, str):
        yield node


def scan_expressions(text):
    """Return (bodies, terminated) for every `${{ ... }}` in text.

    A single-quoted string literal (with `''` as an escaped quote) is skipped, so a `}}` inside a literal does
    not end the expression. An expression that never closes sets terminated False (callers fail closed).
    """
    bodies, terminated, pos = [], True, 0
    while True:
        start = text.find("${{", pos)
        if start < 0:
            return bodies, terminated
        i = start + 3
        in_literal = False
        end = None
        while i < len(text):
            ch = text[i]
            if in_literal:
                if ch == "'":
                    if text[i + 1 : i + 2] == "'":
                        i += 1
                    else:
                        in_literal = False
            elif ch == "'":
                in_literal = True
            elif text.startswith("}}", i):
                end = i
                break
            i += 1
        if end is None:
            bodies.append(text[start + 3 :])
            return bodies, False
        bodies.append(text[start + 3 : end])
        pos = end + 2


def _walk_expressions(node, key=None):
    """Yield (body, terminated) for each expression: inside `${{ }}` of any string, or a whole `if:` value."""
    if isinstance(node, dict):
        for k, value in node.items():
            yield from _walk_expressions(value, k)
    elif isinstance(node, list):
        for item in node:
            yield from _walk_expressions(item, key)
    elif isinstance(node, str):
        bodies, terminated = scan_expressions(node)
        for body in bodies:
            yield body, terminated
        if key == "if" and not bodies:
            yield node, True


def expression_problems(doc):
    """Return messages for unparsable expressions and whole or dynamic access to the secrets context."""
    problems = []
    for body, terminated in _walk_expressions(doc):
        if not terminated:
            problems.append("unterminated ${{ expression (failing closed)")
            continue
        # Literals are blanked so `secrets` inside a string, and the name in secrets['NAME'], do not matter.
        blanked = STRING_LITERAL.sub("''", body)
        if WHOLE_SECRETS.search(blanked):
            problems.append(
                "whole-context access to secrets is not allowed (name each secret)"
            )
        elif DYNAMIC_SECRETS.search(blanked):
            problems.append("dynamic access to the secrets context is not allowed")
    return sorted(set(problems))


def _walk_secret_maps(node):
    """Yield keys declared or passed under a `secrets:` mapping."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "secrets" and isinstance(value, dict):
                yield from (str(k) for k in value)
            yield from _walk_secret_maps(value)
    elif isinstance(node, list):
        for item in node:
            yield from _walk_secret_maps(item)


def _environment_names(env):
    """Return (names, problem) for a job `environment:` value."""
    if isinstance(env, str):
        return [env], None
    if isinstance(env, dict):
        name = env.get("name")
        if isinstance(name, str):
            return [name], None
        return [], "environment mapping has no literal or expression name"
    return [], f"environment has unsupported type {type(env).__name__}"


def _check_environments(path, doc, problems):
    is_call = "workflow_call" in triggers(doc)
    jobs = doc.get("jobs")
    if not isinstance(jobs, dict):
        return
    for job_id, job in jobs.items():
        if not isinstance(job, dict) or "environment" not in job:
            continue
        where = f"{path}: job {job_id}"
        if is_call:
            problems.append(
                f"{where}: workflow_call workflow must not declare an environment"
            )
            continue
        names, problem = _environment_names(job["environment"])
        if problem:
            problems.append(f"{where}: {problem}")
            continue
        for name in names:
            if BOOTSTRAP_ENV.search(name) and not _is_apply(path):
                problems.append(
                    f"{where}: environment {name!r} is reserved for bootstrap-apply.yml"
                )
            elif "${{" in name or "}}" in name:
                if INPUT_ENV.fullmatch(name.strip()) and _dispatch_environment_input_ok(
                    doc
                ):
                    continue
                problems.append(
                    f"{where}: environment {name!r} must be a literal (only ${{{{ inputs.environment }}}} "
                    "on a workflow_dispatch choice input limited to dev and prod is allowed)"
                )


def _check_callers(path, doc, problems):
    jobs = doc.get("jobs")
    if not isinstance(jobs, dict):
        return
    for job_id, job in jobs.items():
        if isinstance(job, dict) and "uses" in job:
            secrets = job.get("secrets")
            if isinstance(secrets, str) and secrets.strip().lower() == "inherit":
                problems.append(
                    f"{path}: job {job_id}: secrets: inherit is not allowed in a caller"
                )


def check_document(path, doc, *, is_action=False):
    """Return violations for one parsed workflow or composite action."""
    problems = []
    is_apply = _is_apply(path) and not is_action
    if not isinstance(doc, dict):
        return [f"{path}: expected a YAML mapping"]
    if not is_action:
        _check_environments(path, doc, problems)
        _check_callers(path, doc, problems)
    problems.extend(f"{path}: {msg}" for msg in expression_problems(doc))
    if is_apply:
        if triggers(doc) != {"workflow_dispatch"}:
            found = ", ".join(sorted(triggers(doc))) or "none"
            problems.append(
                f"{path}: only workflow_dispatch may trigger it (found: {found})"
            )
    else:
        texts = list(_walk_strings(doc))
        if any(BOOTSTRAP_ENV.search(t) for t in texts):
            problems.append(
                f"{path}: references bootstrap-dev outside bootstrap-apply.yml"
            )
        if any(BOOTSTRAP_SECRET.search(t) for t in texts) or any(
            re.match(r"BOOTSTRAP_", key, re.IGNORECASE)
            for key in _walk_secret_maps(doc)
        ):
            problems.append(
                f"{path}: references secrets.BOOTSTRAP_* outside bootstrap-apply.yml"
            )
        if any(DYNAMIC_SECRETS.search(t) for t in texts):
            problems.append(
                f"{path}: dynamic access to the secrets context is not allowed"
            )
    return problems


def check_text(path, text):
    """Parse and check one file; a parse failure is a violation, never a silent pass."""
    name = Path(path).name
    is_action = name in {"action.yml", "action.yaml"}
    try:
        doc = yaml.load(text, Loader=_Loader)  # noqa: S506 - _Loader subclasses SafeLoader
    except yaml.YAMLError as exc:
        return [f"{path}: cannot parse YAML: {str(exc).splitlines()[0]}"]
    if doc is None:
        return [f"{path}: empty YAML document"]
    return check_document(path, doc, is_action=is_action)


def check_apply_preflight(path, text):
    """Require the run-identity assertion in the preflight job of bootstrap-apply.yml.

    Design section 12.6 and 12.11 (Q5): the step that runs preflight.py must pass --require-run-identity, take
    GITHUB_WORKFLOW_SHA, GITHUB_SHA and the expected_commit input through `env:`, and keep every expression
    out of `run`. Removing or weakening the step is a violation, never a silent pass.
    """
    try:
        doc = yaml.load(text, Loader=_Loader)  # noqa: S506 - _Loader subclasses SafeLoader
    except yaml.YAMLError:
        return []  # check_text already reports the parse failure
    jobs = doc.get("jobs") if isinstance(doc, dict) else None
    job = jobs.get("preflight") if isinstance(jobs, dict) else None
    steps = job.get("steps") if isinstance(job, dict) else None
    found = [
        s
        for s in (steps if isinstance(steps, list) else [])
        if isinstance(s, dict) and "preflight.py" in str(s.get("run", ""))
    ]
    where = f"{path}: job preflight"
    if len(found) != 1:
        return [f"{where}: must have exactly one step that runs preflight.py"]
    step = found[0]
    env = step.get("env") if isinstance(step.get("env"), dict) else {}
    problems = []
    if "--require-run-identity" not in str(step["run"]):
        problems.append(f"{where}: preflight.py is not run with --require-run-identity")
    for name, expr in (
        ("EXPECTED_COMMIT", "${{ inputs.expected_commit }}"),
        ("GITHUB_WORKFLOW_SHA", "${{ github.workflow_sha }}"),
        ("GITHUB_SHA", "${{ github.sha }}"),
    ):
        if env.get(name) != expr:
            problems.append(f"{where}: env {name} must be {expr}")
    if "${{" in str(step["run"]):
        problems.append(f"{where}: the preflight step must not use ${{{{ }}}} in run")
    return problems


def discover(root):
    """Return repository-relative paths of every workflow and composite action file."""
    found = []
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if SKIP_DIRS & set(rel.parts) or not path.is_file():
            continue
        posix = rel.as_posix()
        if path.suffix in {".yml", ".yaml"} and (
            posix.startswith(".github/workflows/")
            or path.name in {"action.yml", "action.yaml"}
        ):
            found.append(posix)
    return found


def check_repo(root):
    """Check every discovered file under root; return (files, problems)."""
    root = Path(root)
    files = discover(root)
    problems = []
    for rel in files:
        text = (root / rel).read_text(encoding="utf-8")
        problems.extend(check_text(rel, text))
        if _is_apply(rel):
            problems.extend(check_apply_preflight(rel, text))
    return files, problems


def main(argv):
    root = Path(argv[1]) if len(argv) > 1 else Path(__file__).resolve().parents[1]
    files, problems = check_repo(root)
    if problems:
        print("Bootstrap workflow check failed:")
        for problem in problems:
            print(f"- {problem}")
        return 1
    print(f"Bootstrap workflow check passed ({len(files)} files scanned).")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
